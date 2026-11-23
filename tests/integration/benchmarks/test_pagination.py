import pytest

from benchmarks import pagination
from benchmarks.core import BenchContext

pytestmark = pytest.mark.integration


def test_keyset_and_offset_return_same_pages(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as c:
        for d in (0, 1, 100):
            keyset = pagination.transfer_page(c, d, mode="keyset")
            assert len(keyset) == 50
            assert keyset == pagination.transfer_page(c, d, mode="offset")


def test_depths() -> None:
    assert pagination.depths("medium", False) == [0, 10_000, 100_000, 1_000_000]
    assert pagination.depths("large", False)[-1] == 5_000_000
    assert pagination.depths("medium", True) == [0, 100]


def test_pagination_benchmark_tiny(bench_ctx: BenchContext) -> None:
    md = pagination.run(bench_ctx)
    assert "keyset" in md and "OFFSET" in md and "actual time" in md
    assert "Sem linhas suficientes" in md
