"""Benchmark 3: carga em massa (inserts individuais, executemany e LOAD DATA)."""

import json
import statistics
import time
from pathlib import Path

from sqlalchemy import Engine

from benchmarks.core import (
    BenchContext,
    markdown_table,
    measure,
    timing_cells,
    write_bench_state,
)
from nexus.db.invariants import check_ledger
from nexus.db.schema import ledger_entries, metadata, transfers
from nexus.generator.csvio import iter_csv_batches
from nexus.generator.loader import (
    LoadReport,
    LoadStrategy,
    dump_dataset_csv,
    load_csv_dir,
    truncate_all,
)

NO_CHECKS = "SET unique_checks = 0, foreign_key_checks = 0"
HEADERS = [
    "Estratégia",
    "transfers (linhas/s)",
    "ledger_entries (linhas/s)",
    "total mediana (ms)",
    "p95 (ms)",
    "mín (ms)",
    "máx (ms)",
    "execuções",
]


def _cached_dataset(ctx: BenchContext) -> tuple[Path, dict[str, int], str]:
    directory = ctx.cache_dir / f"{ctx.profile}-{ctx.seed}"
    done = directory / "_done"
    if done.exists():
        counts: dict[str, int] = json.loads(done.read_text(encoding="utf-8"))
        return directory, counts, "reaproveitado do cache"
    directory.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    counts = dump_dataset_csv(ctx.cfg, directory)
    seconds = time.perf_counter() - started
    done.write_text(json.dumps(counts), encoding="utf-8")
    return directory, counts, f"gerado em {seconds:.1f} s"


def _truncate(engine: Engine) -> None:
    with engine.begin() as conn:
        truncate_all(conn)


def _full_load_row(
    ctx: BenchContext,
    directory: Path,
    label: str,
    strategy: LoadStrategy,
    reps: int,
    session_sql: tuple[str, ...] = (),
) -> list[str]:
    reports: list[LoadReport] = []

    def run_once() -> None:
        reports.append(
            load_csv_dir(ctx.engine, directory, strategy=strategy, session_sql=session_sql)
        )

    timing = measure(run_once, repeat=reps, warmup=0, setup=lambda: _truncate(ctx.engine))

    def rate(table: str) -> str:
        seconds = statistics.median(r.table_seconds[table] for r in reports)
        return f"{reports[0].counts[table] / seconds:,.0f}"

    return [label, rate("transfers"), rate("ledger_entries"), *timing_cells(timing)]


def _individual_inserts(ctx: BenchContext, directory: Path, counts: dict[str, int]) -> list[str]:
    n = 200 if ctx.quick else 100_000
    _truncate(ctx.engine)
    rest = [t.name for t in metadata.sorted_tables if t.name not in ("transfers", "ledger_entries")]
    load_csv_dir(ctx.engine, directory, strategy="load-data", tables=rest)

    n_transfers = n_entries = 0
    with ctx.engine.connect() as conn:
        t0 = time.perf_counter()
        for batch in iter_csv_batches(directory / "transfers.csv", transfers, 5_000):
            for row in batch[: n - n_transfers]:
                conn.execute(transfers.insert(), row)
                conn.commit()
                n_transfers += 1
            if n_transfers >= n:
                break
        t_transfers = time.perf_counter() - t0
        t1 = time.perf_counter()
        for batch in iter_csv_batches(directory / "ledger_entries.csv", ledger_entries, 5_000):
            wanted = [r for r in batch if r["transfer_id"] <= n]
            for row in wanted:
                conn.execute(ledger_entries.insert(), row)
                conn.commit()
                n_entries += 1
            if len(wanted) < len(batch):
                break
        t_entries = time.perf_counter() - t1
    sample = n_transfers + n_entries
    total = counts["transfers"] + counts["ledger_entries"]
    estimate_ms = (t_transfers + t_entries) * total / sample * 1000
    return [
        f"inserts individuais (extrapolado de {sample} linhas)",
        f"{n_transfers / t_transfers:,.0f} (medido na amostra)",
        f"{n_entries / t_entries:,.0f} (medido na amostra)",
        f"{estimate_ms:.1f} (extrapolado)",
        "—",
        "—",
        "—",
        "1",
    ]


def run(ctx: BenchContext) -> str:
    directory, counts, origin = _cached_dataset(ctx)
    reps = 1 if ctx.quick or ctx.profile == "large" else 3
    rows = [
        _full_load_row(ctx, directory, "executemany (lotes de 5 000)", "executemany", reps),
        _full_load_row(ctx, directory, "LOAD DATA", "load-data", reps),
        _full_load_row(
            ctx,
            directory,
            "LOAD DATA com unique_checks=0, foreign_key_checks=0 (só para carga inicial confiável)",
            "load-data",
            reps,
            (NO_CHECKS,),
        ),
    ]
    rows.append(_individual_inserts(ctx, directory, counts))

    # Estado final: banco carregado por LOAD DATA, validado e marcado para os demais benchmarks.
    _truncate(ctx.engine)
    load_csv_dir(ctx.engine, directory, strategy="load-data")
    with ctx.engine.begin() as conn:
        problems = check_ledger(conn)
        if problems:
            raise RuntimeError(f"ledger inconsistente após a carga: {problems}")
        write_bench_state(conn, ctx.profile, ctx.seed)

    table = markdown_table(HEADERS, rows)
    return (
        f"### Carga em massa\n\nCSVs do perfil: {origin}.\n\n{table}\n\n"
        f"Os inserts individuais usam uma linha por INSERT com commit; o tempo é extrapolado "
        f"linearmente da amostra para as {counts['transfers']} transferências e "
        f"{counts['ledger_entries']} partidas do perfil.\n"
    )
