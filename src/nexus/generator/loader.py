"""Carrega um Dataset no MySQL em lotes, um COMMIT por lote.

A carga só aceita um banco vazio (ou `reset=True`): assim uma carga interrompida nunca
se mistura com outra. Os saldos materializados são calculados no fim, a partir do ledger.
"""

import csv
import tempfile
import time
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Connection, Engine, Table, text

from nexus.db import schema
from nexus.db.schema import metadata
from nexus.generator.config import GeneratorConfig
from nexus.generator.csvio import encode_value, iter_csv_batches, load_data_sql, write_csv
from nexus.generator.dataset import Dataset, build_dataset, iter_transfer_batches

UPDATE_BALANCES = """
UPDATE accounts a
JOIN (
    SELECT account_id, SUM(amount_cents) AS total FROM ledger_entries GROUP BY account_id
) l ON l.account_id = a.id
SET a.balance_cents = l.total
"""


class DatabaseNotEmptyError(RuntimeError):
    pass


LoadStrategy = Literal["executemany", "load-data"]


@dataclass
class LoadReport:
    counts: dict[str, int]
    seconds: float
    table_seconds: dict[str, float] = field(default_factory=dict)


def truncate_all(conn: Connection) -> None:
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


def _prepare(engine: Engine, reset: bool) -> None:
    """Esvazia (reset) ou recusa um banco que já tem dados."""
    with engine.begin() as conn:
        if reset:
            truncate_all(conn)
        elif non_empty := _non_empty_tables(conn):
            raise DatabaseNotEmptyError(
                f"banco já contém dados ({', '.join(non_empty)}); use --reset para recarregar"
            )


def dump_dataset_csv(
    cfg: GeneratorConfig, directory: Path, *, dataset: Dataset | None = None
) -> dict[str, int]:
    """Grava um CSV por tabela em `directory`; transfers e ledger_entries saem em fluxo.

    `dataset` evita gerar de novo quando quem chama já construiu o Dataset de `cfg`.
    """
    ds = dataset if dataset is not None else build_dataset(cfg)
    counts: dict[str, int] = {}
    for name, rows in ds.rows().items():
        columns = [f.name for f in fields(rows[0])] if rows else []
        counts[name] = write_csv(directory / f"{name}.csv", columns, rows) if rows else 0

    names = ("transfers", "ledger_entries")
    counts.update(dict.fromkeys(names, 0))
    columns_of: dict[str, list[str]] = {}
    with ExitStack() as stack:
        writers = {
            n: csv.writer(
                stack.enter_context(
                    (directory / f"{n}.csv").open("w", encoding="utf-8", newline="")
                ),
                lineterminator="\n",
            )
            for n in names
        }
        for transfers, entries in iter_transfer_batches(ds):
            for name, rows in (("transfers", transfers), ("ledger_entries", entries)):
                if not rows:
                    continue
                if name not in columns_of:
                    columns_of[name] = [f.name for f in fields(rows[0])]
                    writers[name].writerow(columns_of[name])
                for row in rows:
                    writers[name].writerow(
                        [encode_value(getattr(row, c)) for c in columns_of[name]]
                    )
                counts[name] += len(rows)
    return counts


def _csv_columns(path: Path) -> list[str]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return next(csv.reader(handle))


def _load_one(
    conn: Connection, table: Table, path: Path, strategy: LoadStrategy, batch_size: int
) -> int:
    if strategy == "load-data":
        n = conn.execute(text(load_data_sql(table, _csv_columns(path), path))).rowcount
        conn.commit()
        return n
    total = 0
    for chunk in iter_csv_batches(path, table, batch_size):
        conn.execute(table.insert(), chunk)
        conn.commit()
        total += len(chunk)
    return total


def load_csv_dir(
    engine: Engine,
    directory: Path,
    *,
    strategy: LoadStrategy,
    batch_size: int = 5_000,
    tables: Sequence[str] | None = None,
    session_sql: Sequence[str] = (),
) -> LoadReport:
    """Carrega os CSVs de `directory` numa única conexão, na ordem das FKs.

    Não verifica se o banco está vazio: isso cabe a quem chama.
    """
    started = time.perf_counter()
    selected = [
        t
        for t in metadata.sorted_tables
        if (directory / f"{t.name}.csv").exists() and (tables is None or t.name in tables)
    ]
    counts: dict[str, int] = {}
    table_seconds: dict[str, float] = {}
    with engine.connect() as conn:
        try:
            for statement in session_sql:
                conn.execute(text(statement))
            for table in selected:
                t0 = time.perf_counter()
                counts[table.name] = _load_one(
                    conn, table, directory / f"{table.name}.csv", strategy, batch_size
                )
                table_seconds[table.name] = time.perf_counter() - t0
            if "accounts" in counts and "ledger_entries" in counts:
                conn.execute(text(UPDATE_BALANCES))
                conn.commit()
        finally:
            conn.rollback()
            conn.execute(text("SET unique_checks = 1, foreign_key_checks = 1"))
            conn.commit()
    return LoadReport(counts, time.perf_counter() - started, table_seconds)


def load_dataset(
    engine: Engine,
    cfg: GeneratorConfig,
    *,
    reset: bool,
    batch_size: int = 5_000,
    strategy: LoadStrategy = "executemany",
) -> LoadReport:
    started = time.perf_counter()
    # Valida a config (build_dataset levanta ValueError) antes de qualquer TRUNCATE.
    ds = build_dataset(cfg)
    _prepare(engine, reset)

    if strategy == "load-data":
        with tempfile.TemporaryDirectory(prefix="nexus-seed-") as tmp:
            dump_dataset_csv(cfg, Path(tmp), dataset=ds)
            report = load_csv_dir(engine, Path(tmp), strategy=strategy, batch_size=batch_size)
        report.seconds = time.perf_counter() - started
        return report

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
