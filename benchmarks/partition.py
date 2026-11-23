"""Benchmark 3: particionamento por mês contra foreign keys, em cópias de `transfers`.

`bench_transfers_flat` (`LIKE transfers`: sem FK, sem partição) é o controle;
`bench_transfers_part` tem PK `(id, created_at)`, `public_id` único só com `created_at` e
`PARTITION BY RANGE COLUMNS(created_at)`, uma partição por mês. O InnoDB não aceita FK em tabela
particionada, e toda chave única precisa conter a coluna de partição: é esse o custo medido.
As cópias são apagadas no início (sobras) e no `finally`.
"""

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from functools import partial
from itertools import pairwise
from random import Random
from typing import Any

from sqlalchemy import Connection

from benchmarks.core import BenchContext, explain_analyze, markdown_table, measure, timing_cells

__all__ = ["TABLES", "build_copies", "drop_copies", "month_bounds", "restore_oldest", "run"]

TABLES = ("bench_transfers_part", "bench_transfers_flat")
PART, FLAT = TABLES
BATCH = 5_000
DELETE_CHUNK = 10_000
TIMING = ["mediana (ms)", "p95 (ms)", "mín (ms)", "máx (ms)", "execuções"]


def _months(conn: Connection) -> list[tuple[date, int]]:
    rows = conn.exec_driver_sql(
        "SELECT YEAR(created_at), MONTH(created_at), COUNT(*) FROM transfers "
        "GROUP BY YEAR(created_at), MONTH(created_at) ORDER BY 1, 2"
    ).all()
    return [(date(int(y), int(m), 1), int(n)) for y, m, n in rows]


def _next_month(d: date) -> date:
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


def month_bounds(conn: Connection) -> list[date]:
    """O primeiro dia de cada mês com transferências, mais o mês seguinte ao último."""
    months = [m for m, _ in _months(conn)]
    if not months:
        raise RuntimeError("o benchmark de particionamento precisa de transferências carregadas")
    return [*months, _next_month(months[-1])]


def _pname(d: date) -> str:
    return f"p{d:%Y%m}"


def _build(conn: Connection, table: str, months: Sequence[date]) -> None:
    # O LIKE copia índices e CHECKs (com nomes novos), não as FKs. No MySQL 8.4 o ALTER abaixo
    # foi aceito com os CHECKs copiados; nada precisou ser adaptado.
    conn.exec_driver_sql(f"CREATE TABLE `{table}` LIKE transfers")
    if table == PART:
        parts = [
            f"PARTITION {_pname(m)} VALUES LESS THAN ('{end:%Y-%m-%d}')"
            for m, end in pairwise(months)
        ]
        conn.exec_driver_sql(
            f"ALTER TABLE `{PART}` DROP PRIMARY KEY, ADD PRIMARY KEY (id, created_at), "
            "DROP INDEX uq_transfers_public_id, "
            "ADD UNIQUE KEY uq_bench_part_public_id (public_id, created_at)"
        )
        conn.exec_driver_sql(
            f"ALTER TABLE `{PART}` PARTITION BY RANGE COLUMNS(created_at) ("
            + ", ".join([*parts, "PARTITION pmax VALUES LESS THAN (MAXVALUE)"])
            + ")"
        )
    conn.exec_driver_sql(f"INSERT INTO `{table}` SELECT * FROM transfers")
    conn.commit()


def build_copies(conn: Connection, months: Sequence[date]) -> None:
    for table in TABLES:
        _build(conn, table, months)


def drop_copies(conn: Connection) -> None:
    for table in TABLES:
        conn.exec_driver_sql(f"DROP TABLE IF EXISTS `{table}`")
    conn.commit()


def _count(conn: Connection, sql: str, params: Any = None) -> int:
    return int(conn.exec_driver_sql(sql, params).scalar() or 0)


def restore_oldest(conn: Connection, months: Sequence[date]) -> None:
    """Recompõe o mês mais antigo nas duas cópias; RuntimeError se a contagem não bater."""
    oldest, end = months[0], months[1]
    p = {"end": end}
    where = "WHERE created_at < %(end)s"
    expected = _count(conn, f"SELECT COUNT(*) FROM transfers {where}", p)
    has_partition = _count(
        conn,
        "SELECT COUNT(*) FROM information_schema.partitions WHERE table_schema = DATABASE() "
        "AND table_name = %(t)s AND partition_name = %(p)s",
        {"t": PART, "p": _pname(oldest)},
    )
    if not has_partition:
        # Sem o mês, a partição seguinte (ou pmax) cobre a faixa: divide-se em duas.
        nxt, bound = (
            (_pname(end), f"'{months[2]:%Y-%m-%d}'") if len(months) > 2 else ("pmax", "MAXVALUE")
        )
        conn.exec_driver_sql(
            f"ALTER TABLE `{PART}` REORGANIZE PARTITION {nxt} INTO ("
            f"PARTITION {_pname(oldest)} VALUES LESS THAN ('{end:%Y-%m-%d}'), "
            f"PARTITION {nxt} VALUES LESS THAN ({bound}))"
        )
    for table in TABLES:
        if _count(conn, f"SELECT COUNT(*) FROM `{table}` {where}", p) != expected:
            conn.exec_driver_sql(f"DELETE FROM `{table}` {where}", p)
            conn.exec_driver_sql(f"INSERT INTO `{table}` SELECT * FROM transfers {where}", p)
            conn.commit()
        got = _count(conn, f"SELECT COUNT(*) FROM `{table}` {where}", p)
        if got != expected:
            raise RuntimeError(f"{table}: {got} linhas no mês {oldest}, esperado {expected}")


# ---------------------------------------------------------------- medições

QUERIES: tuple[tuple[str, str], ...] = (
    (
        "soma_mes_posted",
        "SELECT COALESCE(SUM(amount_cents), 0) FROM {t} WHERE created_at >= %(start)s "
        "AND created_at < %(end)s AND status = 'posted'",
    ),
    (
        "ultimas_50_conta",
        "SELECT * FROM {t} WHERE source_account_id = %(acc)s "
        "ORDER BY created_at DESC, id DESC LIMIT 50",
    ),
    (
        "conta_7_dias",
        "SELECT * FROM {t} WHERE source_account_id = %(acc)s AND created_at > %(from)s "
        "AND created_at <= %(to)s ORDER BY created_at DESC, id DESC LIMIT 50",
    ),
    # O acesso real da API. Na particionada a única é (public_id, created_at): sonda cada partição.
    ("busca_public_id", "SELECT * FROM {t} WHERE public_id = %(pub)s"),
)


def _partitions(conn: Connection, sql: str, params: Any) -> str:
    rows = conn.exec_driver_sql("EXPLAIN " + sql, params).mappings().all()
    return "; ".join(str(r["partitions"]) for r in rows)


def _query_section(conn: Connection, ctx: BenchContext, params: dict[str, Any]) -> str:
    rows, plans = [], []
    for name, template in QUERIES:
        for table in ("transfers", FLAT, PART):
            sql = template.format(t=table)

            def fn(sql: str = sql) -> object:
                return conn.exec_driver_sql(sql, params).all()

            parts = _partitions(conn, sql, params) if table == PART else "—"
            rows.append([name, table, *timing_cells(measure(fn, repeat=ctx.repeat)), parts])
        sql = template.format(t=PART)
        plans.append(f"`{name}` em `{PART}`:\n\n```text\n{explain_analyze(conn, sql, params)}\n```")
    headers = ["Consulta", "Tabela", *TIMING, "partitions (EXPLAIN)"]
    return markdown_table(headers, rows) + "\n\n" + "\n\n".join(plans)


def _insert_rows(conn: Connection, n: int, max_id: int, seed: int) -> tuple[list[str], list[Any]]:
    result = conn.exec_driver_sql(f"SELECT * FROM transfers ORDER BY id LIMIT {n}")
    cols = list(result.keys())
    rng = Random(f"{seed}:bench-partition")
    i_id, i_pub = cols.index("id"), cols.index("public_id")
    rows = []
    for r in result.all():
        row = list(r)
        row[i_id], row[i_pub] = row[i_id] + max_id, rng.randbytes(16)
        rows.append(tuple(row))
    return cols, rows


def _insert_section(conn: Connection, ctx: BenchContext, max_id: int) -> str:
    cols, rows = _insert_rows(conn, 500 if ctx.quick else 100_000, max_id, ctx.seed)
    marks = ", ".join(["%s"] * len(cols))
    table_rows = []
    for table in ("transfers", FLAT, PART):
        sql = f"INSERT INTO `{table}` ({', '.join(cols)}) VALUES ({marks})"

        def setup(table: str = table) -> None:
            conn.exec_driver_sql(f"DELETE FROM `{table}` WHERE id > {max_id}")
            conn.commit()

        def fn(sql: str = sql) -> None:
            for i in range(0, len(rows), BATCH):
                conn.exec_driver_sql(sql, rows[i : i + BATCH])
            conn.commit()

        t = measure(fn, repeat=1 if ctx.quick else 3, warmup=0, setup=setup)
        setup()
        rate = f"{len(rows) / t.median:,.0f}".replace(",", ".") if t.median > 0 else "—"
        table_rows.append([table, *timing_cells(t), rate])
    headers = ["Tabela", *TIMING, "linhas/s (mediana)"]
    return f"{len(rows)} linhas por execução.\n\n" + markdown_table(headers, table_rows)


def _disposal_section(conn: Connection, ctx: BenchContext, months: Sequence[date]) -> str:
    oldest, end = months[0], months[1]
    removed = {"n": 0}

    def drop() -> None:
        conn.exec_driver_sql(f"ALTER TABLE `{PART}` DROP PARTITION {_pname(oldest)}")

    def delete() -> None:
        while True:
            hit = conn.exec_driver_sql(
                f"DELETE FROM `{FLAT}` WHERE created_at < %(end)s LIMIT {DELETE_CHUNK}",
                {"end": end},
            ).rowcount
            conn.commit()
            removed["n"] += hit
            if hit == 0:
                return

    repeat = 1 if ctx.quick else 3
    cases: list[tuple[str, str, Callable[[], None]]] = [
        (PART, f"ALTER TABLE ... DROP PARTITION {_pname(oldest)}", drop),
        (FLAT, f"DELETE ... WHERE created_at < :fim LIMIT {DELETE_CHUNK} em laço", delete),
    ]
    rows = []
    for table, op, fn in cases:
        t = measure(fn, repeat=repeat, warmup=0, setup=lambda: restore_oldest(conn, months))
        rows.append([table, op, *timing_cells(t)])
    rows_month = removed["n"] // repeat
    return (
        f"Mês descartado: {oldest:%Y-%m} ({rows_month} linhas). O `setup` recompõe o mês nas "
        "duas cópias (REORGANIZE PARTITION + INSERT ... SELECT) e confere a contagem.\n\n"
        + markdown_table(["Tabela", "Operação", *TIMING], rows)
    )


def _timed(fn: Callable[[], object]) -> str:
    return timing_cells(measure(fn, repeat=1, warmup=0))[0]


def run(ctx: BenchContext) -> str:
    with ctx.engine.connect() as conn:
        drop_copies(conn)
        max_id = _count(conn, "SELECT COALESCE(MAX(id), 0) FROM transfers")
        try:
            months = month_bounds(conn)
            build = [[t, _timed(partial(_build, conn, t, months))] for t in TABLES]
            ref, _ = max(_months(conn), key=lambda mc: (mc[1], -mc[0].toordinal()))
            acc = _count(
                conn,
                "SELECT source_account_id FROM transfers GROUP BY source_account_id "
                "ORDER BY COUNT(*) DESC, source_account_id LIMIT 1",
            )
            last = conn.exec_driver_sql(
                "SELECT MAX(created_at) FROM transfers WHERE source_account_id = %(acc)s",
                {"acc": acc},
            ).scalar()
            if not isinstance(last, datetime):
                raise RuntimeError("conta de referência sem transferências")
            params = {
                "start": ref,
                "end": _next_month(ref),
                "acc": acc,
                "from": last - timedelta(days=7),
                "to": last,
                # Determinística: a primeira transferência a partir da metade dos ids.
                "pub": conn.exec_driver_sql(
                    f"SELECT public_id FROM transfers WHERE id >= {max_id // 2} ORDER BY id LIMIT 1"
                ).scalar(),
            }
            queries = _query_section(conn, ctx, params)
            inserts = _insert_section(conn, ctx, max_id)
            disposal = _disposal_section(conn, ctx, months)
        finally:
            conn.rollback()
            conn.exec_driver_sql(f"DELETE FROM transfers WHERE id > {max_id}")
            conn.commit()
            drop_copies(conn)
    return (
        "### Particionamento × foreign keys\n\n"  # noqa: RUF001
        f"Cópias de `transfers`: `{FLAT}` (`LIKE`, sem FK e sem partição) e `{PART}` "
        f"(`PARTITION BY RANGE COLUMNS(created_at)`, {len(months) - 1} "
        f"{'partição mensal' if len(months) == 2 else 'partições mensais'} + `pmax`). "
        "`transfers` mantém as FKs para `accounts`.\n\n"
        "**O que a partição custou:** a PK virou `(id, created_at)` (composta; `id` segue "
        "AUTO_INCREMENT e na frente) e `public_id` deixou de ser único globalmente — a chave "
        "única passou a `(public_id, created_at)`, então o mesmo `public_id` pode repetir em "
        "instantes diferentes. Tabela particionada no InnoDB não tem FK nem pode ser alvo de "
        "uma (`ledger_entries.transfer_id`, `idempotency_keys.transfer_id`).\n\n"
        "#### Montagem (INSERT ... SELECT, uma vez)\n\n"
        + markdown_table(["Tabela", "tempo (ms)"], build)
        + f"\n\n#### Consultas\n\nMês de referência {ref:%Y-%m}; conta com mais envios "
        f"(id {acc}); janela de 7 dias até {last:%Y-%m-%d %H:%M}. A coluna `partitions` do "
        f"EXPLAIN tradicional mostra a poda em `{PART}`. `busca_public_id` procura uma "
        "transferência fixa (a primeira a partir da metade dos ids). Consultas sem filtro de "
        "data (`ultimas_50_conta`, `busca_public_id`) leem todas as partições, e a partição não "
        "ajuda nelas; o ganho aparece nas consultas limitadas ao mês e no descarte de um mês."
        f"\n\n{queries}\n\n"
        "#### Inserção (executemany em lotes de 5.000, sem aquecimento)\n\n"
        f"{inserts}\n\n#### Descarte do mês mais antigo (sem aquecimento)\n\n{disposal}\n"
    )
