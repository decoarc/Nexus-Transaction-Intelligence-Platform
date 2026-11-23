import pytest
from sqlalchemy import Engine, text

from benchmarks import partition
from benchmarks.core import BenchContext, measure

pytestmark = pytest.mark.integration


def _bench_tables(engine: Engine) -> list[str]:
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name LIKE 'bench\\_transfers\\_%'"
            )
        ).scalars()
        return sorted(str(r) for r in rows)


def _totals(engine: Engine, table: str) -> tuple[int, int]:
    with engine.connect() as c:
        row = c.execute(text(f"SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM `{table}`"))
        count, total = row.one()
    return int(count), int(total)


def test_partition_benchmark_tiny_cleans_up(bench_ctx: BenchContext) -> None:
    before = _totals(bench_ctx.engine, "transfers")
    md = partition.run(bench_ctx)
    assert "DROP PARTITION" in md and "DELETE" in md and "partitions" in md
    assert "actual time" in md
    assert "busca_public_id" in md
    assert "public_id" in md and "(id, created_at)" in md
    assert _bench_tables(bench_ctx.engine) == []
    assert _totals(bench_ctx.engine, "transfers") == before


def test_copies_match_transfers(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as c:
        months = partition.month_bounds(c)
        partition.build_copies(c, months)
    try:
        assert len(months) >= 2
        expected = _totals(bench_ctx.engine, "transfers")
        for table in partition.TABLES:
            assert _totals(bench_ctx.engine, table) == expected
    finally:
        with bench_ctx.engine.connect() as c:
            partition.drop_copies(c)
    assert _bench_tables(bench_ctx.engine) == []


def test_restore_oldest_month_after_disposal(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as c:
        months = partition.month_bounds(c)
        partition.build_copies(c, months)
        try:
            expected = _totals(bench_ctx.engine, "transfers")
            c.exec_driver_sql(f"ALTER TABLE bench_transfers_part DROP PARTITION p{months[0]:%Y%m}")
            c.exec_driver_sql(
                "DELETE FROM bench_transfers_flat WHERE created_at < %(end)s", {"end": months[1]}
            )
            c.commit()
            assert _totals(bench_ctx.engine, "bench_transfers_part")[0] < expected[0]
            partition.restore_oldest(c, months)
            for table in partition.TABLES:
                assert _totals(bench_ctx.engine, table) == expected
        finally:
            partition.drop_copies(c)


def test_drops_stale_copy_at_start(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.begin() as c:
        c.execute(text("CREATE TABLE bench_transfers_part (id INT PRIMARY KEY)"))
    partition.run(bench_ctx)
    assert _bench_tables(bench_ctx.engine) == []


def test_cleans_up_when_measurement_fails(
    bench_ctx: BenchContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    def failing(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        # Deixa as duas montagens passarem: a falha acontece com as cópias já criadas.
        if calls["n"] > 2:
            raise RuntimeError("falha simulada")
        return measure(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(partition, "measure", failing)
    with pytest.raises(RuntimeError, match="falha simulada"):
        partition.run(bench_ctx)
    assert calls["n"] == 3
    assert _bench_tables(bench_ctx.engine) == []
