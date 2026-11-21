"""Benchmark 2: paginação keyset contra OFFSET, na lista global de transferências e no extrato.

O cursor do keyset é obtido fora da medição (com o mesmo builder, via OFFSET); a medição cobre
só a consulta da página. Antes de medir cada profundidade, as duas páginas precisam coincidir.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Connection, Select, text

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
from nexus.transfers.queries import build_transfers_query

__all__ = ["depths", "run", "transfer_page"]

PAGE = 50
Mode = Literal["keyset", "offset"]
MODES: tuple[Mode, ...] = ("keyset", "offset")
ENTRY_DEPTHS = (0, 100, 1000)
HEADERS = [
    "Profundidade",
    "Estratégia",
    "mediana (ms)",
    "p95 (ms)",
    "mín (ms)",
    "máx (ms)",
    "execuções",
    "OFFSET/keyset (mediana)",
]


def depths(profile: str, quick: bool) -> list[int]:
    if quick:
        return [0, 100]
    return [0, 10_000, 100_000, 1_000_000] + ([5_000_000] if profile == "large" else [])


# ---------------------------------------------------------------- consultas


def _transfers_stmt(offset: int = 0, cursor: tuple[Any, int] | None = None) -> Select[Any]:
    stmt = build_transfers_query(
        account_pk=None,
        status=None,
        created_from=None,
        created_to=None,
        limit=PAGE,
        cursor=cursor,
    )
    return stmt.offset(offset) if offset else stmt


def _transfer_stmt(conn: Connection, depth: int, mode: Mode) -> Select[Any]:
    """A consulta da página; o cursor do keyset é resolvido aqui, fora de qualquer medição."""
    if mode == "offset" or depth == 0:
        return _transfers_stmt(depth)
    row = conn.execute(_transfers_stmt(depth - 1)).first()
    if row is None:
        raise RuntimeError(f"não há linha na posição {depth - 1}")
    return _transfers_stmt(cursor=(row.created_at, row.id))


def transfer_page(conn: Connection, depth: int, *, mode: Mode) -> list[int]:
    """Ids da página de 50 (o builder devolve limit + 1 linhas; a última é descartada)."""
    rows = conn.execute(_transfer_stmt(conn, depth, mode)).all()
    return [int(r.id) for r in rows[:PAGE]]


def _entries_sql(
    conn: Connection, depth: int, mode: Mode, account: int
) -> tuple[str, dict[str, Any]]:
    base = "SELECT id FROM ledger_entries WHERE account_id = :a"
    if mode == "offset" or depth == 0:
        if depth == 0:
            return f"{base} ORDER BY id DESC LIMIT {PAGE + 1}", {"a": account}
        return f"{base} ORDER BY id DESC LIMIT {PAGE + 1} OFFSET :n", {"a": account, "n": depth}
    cursor = conn.scalar(
        text(f"{base} ORDER BY id DESC LIMIT 1 OFFSET :n"), {"a": account, "n": depth - 1}
    )
    return f"{base} AND id < :c ORDER BY id DESC LIMIT {PAGE + 1}", {"a": account, "c": cursor}


# ---------------------------------------------------------------- relatório


@dataclass(frozen=True)
class Prepared:
    """Uma página pronta: `fetch` devolve os ids (conferência) e `timed` é o que se mede."""

    fetch: Callable[[], list[int]]
    timed: Callable[[], object]
    explain: Callable[[Connection], tuple[str, Any]]  # statement do driver e parâmetros


def _row(depth: int, label: str, t: Timing, ratio: str) -> list[str]:
    return [f"{depth:,}".replace(",", "."), label, *timing_cells(t), ratio]


def _compare(
    depth_list: list[int],
    total: int,
    prepare: Callable[[int, Mode], Prepared],
    repeat: int,
) -> tuple[str, list[int], list[int]]:
    """Mede as duas estratégias por profundidade. Devolve (tabela, medidas, puladas)."""
    rows: list[list[str]] = []
    measured = [d for d in depth_list if d + PAGE <= total]
    for depth in measured:
        keyset, offset = prepare(depth, "keyset"), prepare(depth, "offset")
        if keyset.fetch() != offset.fetch():
            raise AssertionError(f"keyset e OFFSET divergem na profundidade {depth}")
        t_key = measure(keyset.timed, repeat=repeat)
        t_off = measure(offset.timed, repeat=repeat)
        ratio = f"{t_off.median / t_key.median:.1f}x" if t_key.median > 0 else "—"
        rows += [_row(depth, "keyset", t_key, ""), _row(depth, "OFFSET", t_off, ratio)]
    skipped = [d for d in depth_list if d not in measured]
    return markdown_table(HEADERS, rows), measured, skipped


def _skip_note(skipped: list[int]) -> str:
    if not skipped:
        return ""
    return "\n\nSem linhas suficientes (profundidade + 50 > total), puladas: " + ", ".join(
        f"{d:,}".replace(",", ".") for d in skipped
    )


def _plans(conn: Connection, depth: int, prepare: Callable[[int, Mode], Prepared]) -> str:
    out = []
    for mode in MODES:
        sql, params = prepare(depth, mode).explain(conn)
        out.append(f"EXPLAIN ANALYZE {mode}:\n\n```text\n{explain_analyze(conn, sql, params)}\n```")
    return f"Planos na maior profundidade medida ({depth:,}):\n\n" + "\n\n".join(out) + "\n"


def _transfers_section(ctx: BenchContext) -> str:
    with ctx.engine.connect() as conn:
        total = int(conn.scalar(text("SELECT COUNT(*) FROM transfers")) or 0)

        def prepare(depth: int, mode: Mode) -> Prepared:
            stmt = _transfer_stmt(conn, depth, mode)
            return Prepared(
                fetch=lambda: [int(r.id) for r in conn.execute(stmt).all()[:PAGE]],
                timed=lambda: conn.execute(stmt).all(),
                explain=lambda c: main_statement(
                    capture_statements(c, lambda x: x.execute(stmt).all())
                ),
            )

        table, measured, skipped = _compare(
            depths(ctx.profile, ctx.quick), total, prepare, ctx.repeat
        )
        plans = _plans(conn, measured[-1], prepare) if measured else ""
    return (
        f"#### Lista global de transferências ({total} transferências)\n\n"
        "`build_transfers_query` sem filtros, ordem `(created_at DESC, id DESC)`, página de 50."
        f"{_skip_note(skipped)}\n\n{table}\n\n{plans}"
    )


def _entries_section(ctx: BenchContext) -> str:
    with ctx.engine.connect() as conn:
        top = conn.execute(
            text(
                "SELECT account_id, COUNT(*) AS n FROM ledger_entries "
                "GROUP BY account_id ORDER BY n DESC, account_id LIMIT 1"
            )
        ).first()
        if top is None:
            return "#### Extrato\n\nSem partidas no ledger.\n"
        account, total = int(top[0]), int(top[1])

        def prepare(depth: int, mode: Mode) -> Prepared:
            sql, params = _entries_sql(conn, depth, mode, account)
            return Prepared(
                fetch=lambda: [int(r[0]) for r in conn.execute(text(sql), params).all()[:PAGE]],
                timed=lambda: conn.execute(text(sql), params).all(),
                explain=lambda c: main_statement(
                    capture_statements(c, lambda x: x.execute(text(sql), params).all())
                ),
            )

        table, measured, skipped = _compare(list(ENTRY_DEPTHS), total, prepare, ctx.repeat)
        plans = _plans(conn, measured[-1], prepare) if measured else ""
    return (
        f"#### Extrato (conta com mais partidas: {total} partidas)\n\n"
        "Esta é a forma da consulta do extrato sem os joins: "
        "`SELECT id FROM ledger_entries WHERE account_id = :a ORDER BY id DESC LIMIT 51`, "
        f"com `OFFSET :n` ou com `AND id < :c`.{_skip_note(skipped)}\n\n{table}\n\n{plans}"
    )


def run(ctx: BenchContext) -> str:
    return (
        "### Paginação: keyset × OFFSET\n\n"  # noqa: RUF001
        "Cada profundidade mede a página de 50 linhas pelas duas estratégias; o cursor do keyset "
        "(a linha `profundidade - 1`) é obtido fora da medição, e as duas páginas são comparadas "
        "antes de medir (divergência falha o benchmark). OFFSET lê e descarta as linhas "
        "anteriores; o keyset salta direto pelo índice.\n\n"
        f"{_transfers_section(ctx)}\n{_entries_section(ctx)}"
    )
