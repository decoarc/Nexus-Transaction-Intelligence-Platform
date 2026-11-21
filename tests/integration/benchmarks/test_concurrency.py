from random import Random
from uuid import UUID

import pytest
from sqlalchemy import text

from benchmarks import concurrency
from benchmarks.core import BenchContext
from nexus.db.invariants import check_ledger

pytestmark = pytest.mark.integration


def test_concurrency_benchmark_tiny(bench_ctx: BenchContext) -> None:
    md = concurrency.run(bench_ctx)
    assert "espalhadas" in md and "quentes" in md
    with bench_ctx.engine.connect() as c:
        assert check_ledger(c) == []


def test_drive_hot_accounts_counts_every_attempt(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as c:
        hot = [
            UUID(bytes=b)
            for b in c.execute(
                text(
                    "SELECT public_id FROM accounts WHERE kind = 'customer' AND status = 'active' "
                    "ORDER BY balance_cents DESC, id LIMIT 10"
                )
            ).scalars()
        ]

    def pairs(rng: Random) -> tuple[UUID, UUID]:
        a, b = rng.sample(hot, 2)
        return a, b

    result = concurrency.drive(bench_ctx.engine, pairs, threads=4, seconds=1.0, seed=7)
    attempts = result.posted + result.rejected + result.exhausted
    assert attempts == len(result.latencies) > 0
    assert result.seconds > 0
    with bench_ctx.engine.connect() as c:
        assert check_ledger(c) == []
