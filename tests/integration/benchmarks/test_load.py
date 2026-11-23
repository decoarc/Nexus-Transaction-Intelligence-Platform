from sqlalchemy import Connection, text

from benchmarks import load
from benchmarks.core import BenchContext, BenchMark, read_bench_state
from nexus.db.invariants import check_ledger


def _count_transfers(conn: Connection) -> int:
    return int(conn.scalar(text("SELECT COUNT(*) FROM transfers")) or 0)


def test_load_benchmark_tiny(bench_ctx: BenchContext) -> None:
    md = load.run(bench_ctx)
    for label in (
        "executemany",
        "LOAD DATA",
        "unique_checks",
        "extrapolado de",
        "gerado em",
        "medido na amostra",
    ):
        assert label in md
    with bench_ctx.engine.connect() as c:
        assert check_ledger(c) == []
        assert read_bench_state(c) == BenchMark("tiny", 7, _count_transfers(c), False)
    assert load.run(bench_ctx).count("reaproveitado do cache") == 1  # segunda vez usa o cache
