"""Carrega um Dataset no MySQL em lotes, um COMMIT por lote.

A carga só aceita um banco vazio (ou `reset=True`): assim uma carga interrompida nunca
se mistura com outra. Os saldos materializados são calculados no fim, a partir do ledger.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Any

from sqlalchemy import Connection, Engine, Table, text

from nexus.db import schema
from nexus.db.schema import metadata
from nexus.generator.config import GeneratorConfig
from nexus.generator.dataset import build_dataset, iter_transfer_batches

UPDATE_BALANCES = """
UPDATE accounts a
JOIN (
    SELECT account_id, SUM(amount_cents) AS total FROM ledger_entries GROUP BY account_id
) l ON l.account_id = a.id
SET a.balance_cents = l.total
"""


class DatabaseNotEmptyError(RuntimeError):
    pass


@dataclass
class LoadReport:
    counts: dict[str, int]
    seconds: float


def _truncate_all(conn: Connection) -> None:
    conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for table in reversed(metadata.sorted_tables):
            conn.execute(text(f"TRUNCATE TABLE `{table.name}`"))
    finally:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


def _non_empty_tables(conn: Connection) -> list[str]:
    return [
        t.name
        for t in metadata.sorted_tables
        if conn.scalar(text(f"SELECT EXISTS (SELECT 1 FROM `{t.name}`)"))
    ]


def _insert(engine: Engine, table: Table, rows: Sequence[Any], batch_size: int) -> int:
    if not rows:
        return 0
    names = [f.name for f in fields(rows[0])]
    for i in range(0, len(rows), batch_size):
        chunk = [{n: getattr(r, n) for n in names} for r in rows[i : i + batch_size]]
        with engine.begin() as conn:
            conn.execute(table.insert(), chunk)
    return len(rows)


def load_dataset(
    engine: Engine, cfg: GeneratorConfig, *, reset: bool, batch_size: int = 5_000
) -> LoadReport:
    started = time.perf_counter()
    # Valida a config (build_dataset levanta ValueError) antes de qualquer TRUNCATE.
    ds = build_dataset(cfg)
    with engine.begin() as conn:
        if reset:
            _truncate_all(conn)
        elif non_empty := _non_empty_tables(conn):
            raise DatabaseNotEmptyError(
                f"banco já contém dados ({', '.join(non_empty)}); use --reset para recarregar"
            )

    counts: dict[str, int] = {}
    for name, rows in ds.rows().items():
        counts[name] = _insert(engine, metadata.tables[name], rows, batch_size)

    counts["transfers"] = counts["ledger_entries"] = 0
    for transfers, entries in iter_transfer_batches(ds):
        counts["transfers"] += _insert(engine, schema.transfers, transfers, batch_size)
        counts["ledger_entries"] += _insert(engine, schema.ledger_entries, entries, batch_size)

    with engine.begin() as conn:
        conn.execute(text(UPDATE_BALANCES))
    return LoadReport(counts, time.perf_counter() - started)
