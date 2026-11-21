"""Benchmark 1: índices. A SQL real da API e das regras de risco, com e sem o índice que a serve.

A SQL medida é o statement principal capturado da chamada real (`main_statement`), executado
por `exec_driver_sql`. O índice é escondido com `ALTER INDEX ... INVISIBLE` (só o otimizador
deixa de vê-lo; nada é reconstruído) e volta a `VISIBLE` no `finally`. Se o MySQL recusar, o
fallback reescreve o statement com `IGNORE INDEX (...)` depois de cada referência à tabela.
No MySQL 8.4 o INVISIBLE foi aceito para todos os índices de CASES, inclusive os que servem
chaves estrangeiras; o fallback fica para versões/esquemas que recusem.
"""

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from random import Random
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from benchmarks.core import (
    BenchContext,
    Timing,
    capture_statements,
    explain_analyze,
    main_statement,
    markdown_table,
    measure,
    timing_cells,
)
from nexus.risk.catalog import CATALOG
from nexus.risk.detect import data_period
from nexus.risk.model import Period, day_window
from nexus.risk.rules.sharing import shared_device
from nexus.risk.rules.velocity import high_frequency
from nexus.transfers.queries import list_entries, list_transfers

__all__ = ["CASES", "Hidden", "IndexCase", "Picks", "Timing", "hide_indexes", "run"]


@dataclass(frozen=True)
class Picks:
    account: UUID
    week: Period  # 7 dias a partir do meio do período dos dados
    day: Period  # o dia do meio
    data: Period  # o período inteiro dos dados


@dataclass(frozen=True)
class Bucket:
    label: str
    transfers: int
    picks: Picks


@dataclass(frozen=True)
class IndexCase:
    name: str
    table: str
    indexes: tuple[str, ...]
    call: Callable[[Connection, Picks], object]
    by_account: bool = True  # False: a SQL não depende da conta, mede-se uma vez


def _params(code: str) -> dict[str, Any]:
    return next(spec.params for spec in CATALOG if spec.code == code)


CASES: tuple[IndexCase, ...] = (
    IndexCase(
        "extrato",
        "ledger_entries",
        ("ix_ledger_entries_account_id_id",),
        lambda c, p: list_entries(c, p.account, limit=50, cursor=None),
    ),
    IndexCase(
        "transferencias_conta_periodo",
        "transfers",
        (
            "ix_transfers_source_account_id_created_at",
            "ix_transfers_destination_account_id_created_at",
        ),
        lambda c, p: list_transfers(
            c,
            account_id=p.account,
            status=None,
            created_from=p.week.start,
            created_to=p.week.end,
            limit=50,
            cursor=None,
        ),
    ),
    IndexCase(
        "transferencias_periodo",
        "transfers",
        ("ix_transfers_created_at",),
        lambda c, p: list_transfers(
            c,
            account_id=None,
            status=None,
            created_from=p.week.start,
            created_to=p.week.end,
            limit=50,
            cursor=None,
        ),
        by_account=False,
    ),
    IndexCase(
        "janela_envios",
        "transfers",
        ("ix_transfers_source_account_id_created_at",),
        lambda c, p: high_frequency(c, _params("high_frequency"), p.day),
        by_account=False,
    ),
    IndexCase(
        "contas_por_dispositivo",
        "account_devices",
        ("ix_account_devices_device_id_account_id",),
        lambda c, p: shared_device(c, _params("shared_device"), p.data),
        by_account=False,
    ),
)

# ---------------------------------------------------------------- esconder índices

_NOT_ALIAS = (
    "JOIN|INNER|LEFT|RIGHT|CROSS|STRAIGHT_JOIN|NATURAL|ON|USING|WHERE|GROUP|ORDER|LIMIT|"
    "HAVING|WINDOW|UNION|FOR|IGNORE|USE|FORCE"
)


def ignore_index_hint(table: str, indexes: tuple[str, ...]) -> Callable[[str], str]:
    """Reescrita que põe `IGNORE INDEX (...)` após cada `FROM`/`JOIN` da tabela (e do alias)."""
    hint = "IGNORE INDEX (" + ", ".join(f"`{i}`" for i in indexes) + ")"
    pattern = re.compile(
        rf"\b(?:FROM|JOIN)\s+`?{re.escape(table)}`?(?![\w`])"
        rf"(?:\s+AS\s+\w+|\s+(?!(?:{_NOT_ALIAS})\b)\w+)?",
        re.IGNORECASE,
    )
    return lambda statement: pattern.sub(lambda m: f"{m.group(0)} {hint}", statement)


@dataclass(frozen=True)
class Hidden:
    """Como os índices foram escondidos; `rewrite` adapta o statement medido ao mecanismo."""

    mechanism: str  # "INVISIBLE", "IGNORE INDEX" ou "INVISIBLE + IGNORE INDEX"
    rewrite: Callable[[str], str]
    refusals: tuple[str, ...] = ()  # o texto do erro do MySQL para cada INVISIBLE recusado


@contextmanager
def hide_indexes(conn: Connection, table: str, indexes: tuple[str, ...]) -> Iterator[Hidden]:
    """Esconde os índices durante o bloco. `conn` só serve para o DDL: ALTER faz commit
    implícito, e as consultas medidas não podem ter transação aberta na tabela (metadata lock)."""
    invisible: list[str] = []
    refused: list[str] = []
    refusals: list[str] = []
    try:
        for name in indexes:
            try:
                conn.execute(text(f"ALTER TABLE `{table}` ALTER INDEX `{name}` INVISIBLE"))
                invisible.append(name)
            except DBAPIError as exc:
                conn.rollback()
                refused.append(name)
                refusals.append(f"{name}: {exc.orig}")
        conn.commit()
        mechanism = " + ".join(
            m for m, used in (("INVISIBLE", invisible), ("IGNORE INDEX", refused)) if used
        )
        rewrite = ignore_index_hint(table, tuple(refused)) if refused else (lambda s: s)
        yield Hidden(mechanism, rewrite, tuple(refusals))
    finally:
        for name in invisible:
            conn.execute(text(f"ALTER TABLE `{table}` ALTER INDEX `{name}` VISIBLE"))
        conn.commit()


def restore_visibility(engine: Engine) -> None:
    """Devolve a `VISIBLE` os índices de CASES que uma execução interrompida deixou escondidos."""
    wanted = {(case.table, name) for case in CASES for name in case.indexes}
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT DISTINCT table_name, index_name FROM information_schema.statistics "
                "WHERE table_schema = DATABASE() AND is_visible = 'NO'"
            )
        ).all()
        for table, name in sorted({(str(r[0]), str(r[1])) for r in rows} & wanted):
            conn.execute(text(f"ALTER TABLE `{table}` ALTER INDEX `{name}` VISIBLE"))


# ---------------------------------------------------------------- contas e períodos

_TRANSFERS_PER_ACCOUNT = """
SELECT a.public_id, COUNT(x.acc) AS n
FROM accounts a
LEFT JOIN (SELECT source_account_id AS acc FROM transfers
           UNION ALL SELECT destination_account_id FROM transfers) x ON x.acc = a.id
WHERE a.kind = 'customer'
GROUP BY a.id, a.public_id
ORDER BY n, a.id
"""


def choose_picks(conn: Connection, seed: int) -> tuple[Bucket, Bucket, Bucket]:
    """Uma conta `customer` por tercil de número de transferências: (pesada, média, leve).
    Com poucas contas, um tercil vazio sorteia entre todas (pode repetir conta)."""
    rows = [(UUID(bytes=r[0]), int(r[1])) for r in conn.execute(text(_TRANSFERS_PER_ACCOUNT))]
    if not rows:
        raise RuntimeError("o benchmark de índices precisa de contas de cliente carregadas")
    data = data_period(conn)
    mid = data.start + (data.end - data.start) / 2
    week, day = Period(mid, mid + timedelta(days=7)), Period(*day_window(mid))
    rng = Random(f"{seed}:bench-index")
    n = len(rows)
    terciles = (
        ("pesada", rows[2 * n // 3 :]),
        ("média", rows[n // 3 : 2 * n // 3]),
        ("leve", rows[: n // 3]),
    )
    buckets = []
    for label, tercile in terciles:
        account, count = rng.choice(tercile or rows)
        buckets.append(Bucket(label, count, Picks(account, week, day, data)))
    return buckets[0], buckets[1], buckets[2]


def case_statement(conn: Connection, case: IndexCase, picks: Picks) -> tuple[str, Any]:
    return main_statement(capture_statements(conn, lambda c: case.call(c, picks)))


# ---------------------------------------------------------------- relatório

HEADERS = [
    "Conta (tercil)",
    "transferências da conta",
    "Índice",
    "mediana (ms)",
    "p95 (ms)",
    "mín (ms)",
    "máx (ms)",
    "execuções",
    "sem/com (mediana)",
]


def _timings(
    conn: Connection, statements: list[tuple[str, Any]], repeat: int, rewrite: Callable[[str], str]
) -> list[Timing]:
    def runner(sql: str, params: Any) -> Callable[[], object]:
        return lambda: conn.exec_driver_sql(sql, params).all()

    return [measure(runner(rewrite(s), p), repeat=repeat) for s, p in statements]


def _case_section(ctx: BenchContext, case: IndexCase, buckets: tuple[Bucket, ...]) -> str:
    targets = buckets if case.by_account else buckets[:1]
    with ctx.engine.connect() as conn:
        statements = [case_statement(conn, case, b.picks) for b in targets]
        with_index = _timings(conn, statements, ctx.repeat, lambda s: s)
        plan_with = explain_analyze(conn, *statements[0])
    # A conexão medida abre depois de esconder e fecha antes de restaurar (metadata lock).
    with (
        ctx.engine.connect() as ddl,
        hide_indexes(ddl, case.table, case.indexes) as hidden,
        ctx.engine.connect() as conn,
    ):
        without = _timings(conn, statements, ctx.repeat, hidden.rewrite)
        plan_without = explain_analyze(conn, hidden.rewrite(statements[0][0]), statements[0][1])
    rows = []
    for bucket, t_with, t_without in zip(targets, with_index, without, strict=True):
        label = bucket.label if case.by_account else "— (não depende da conta)"
        count = str(bucket.transfers) if case.by_account else "—"
        ratio = f"{t_without.median / t_with.median:.1f}x" if t_with.median > 0 else "—"
        rows.append([label, count, "com", *timing_cells(t_with), ""])
        rows.append([label, count, "sem", *timing_cells(t_without), ratio])
    who = "da conta pesada" if case.by_account else ""
    refused = "".join(f"\n\nMySQL recusou INVISIBLE — {r}" for r in hidden.refusals)
    return (
        f"#### {case.name}\n\n"
        f"Tabela `{case.table}`; índices escondidos: "
        + ", ".join(f"`{i}`" for i in case.indexes)
        + f"; mecanismo: **{hidden.mechanism}**.{refused}\n\n"
        f"{markdown_table(HEADERS, rows)}\n\n"
        f"EXPLAIN ANALYZE com índice {who}:\n\n```text\n{plan_with}\n```\n\n"
        f"EXPLAIN ANALYZE sem índice {who}:\n\n```text\n{plan_without}\n```\n"
    )


def run(ctx: BenchContext) -> str:
    restore_visibility(ctx.engine)
    with ctx.engine.connect() as conn:
        buckets = choose_picks(conn, ctx.seed)
    sections = [_case_section(ctx, case, buckets) for case in CASES]
    week = buckets[0].picks.week
    return (
        "### Índices\n\n"
        "Cada caso mede o statement principal capturado da chamada real (API ou regra de risco), "
        "com o índice e sem ele. Sem índice = `ALTER INDEX ... INVISIBLE` (o otimizador deixa "
        "de vê-lo, sem reconstruir nada), revertido no fim; se o MySQL recusar, o statement "
        "medido leva `IGNORE INDEX (...)` em cada referência à tabela. Contas sorteadas "
        f"(seed {ctx.seed}) por tercil de número de transferências; período curto: "
        f"{week.start:%Y-%m-%d %H:%M} a {week.end:%Y-%m-%d %H:%M}.\n\n" + "\n".join(sections)
    )
