import pytest
from sqlalchemy import Connection, Engine, text

from benchmarks import index
from benchmarks.core import BenchContext, explain_analyze

pytestmark = pytest.mark.integration


def _invisible_indexes(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT DISTINCT table_name, index_name FROM information_schema.statistics "
                "WHERE table_schema = DATABASE() AND is_visible = 'NO'"
            )
        ).all()
    return [(str(r[0]), str(r[1])) for r in rows]


def test_index_benchmark_tiny_restores_schema(bench_ctx: BenchContext) -> None:
    md = index.run(bench_ctx)
    for case in index.CASES:
        assert case.name in md
    assert "actual time" in md
    assert "INVISIBLE" in md or "IGNORE INDEX" in md
    assert _invisible_indexes(bench_ctx.engine) == []


def test_without_index_plan_does_not_use_it(bench_ctx: BenchContext) -> None:
    engine = bench_ctx.engine
    with engine.connect() as c:
        heavy = index.choose_picks(c, bench_ctx.seed)[0]
    for case in index.CASES:
        with engine.connect() as c:
            statement, params = index.case_statement(c, case, heavy.picks)
        with engine.connect() as ddl, index.hide_indexes(ddl, case.table, case.indexes) as hidden:
            with engine.connect() as c:
                plan = explain_analyze(c, hidden.rewrite(statement), params, max_lines=10_000)
            assert "actual time" in plan
            for name in case.indexes:
                assert name not in plan, (case.name, hidden.mechanism, plan)
    assert _invisible_indexes(engine) == []


def test_restores_visibility_when_measurement_fails(
    bench_ctx: BenchContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    def failing(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        # Deixa passar as medições com índice; falha já com o índice escondido.
        if calls["n"] > 3:
            raise RuntimeError("falha simulada")
        return index.Timing(0.001, 0.001, 0.001, 0.001, 1)

    monkeypatch.setattr(index, "measure", failing)
    with pytest.raises(RuntimeError, match="falha simulada"):
        index.run(bench_ctx)
    assert _invisible_indexes(bench_ctx.engine) == []


def test_stale_invisible_index_is_fixed_at_start(
    bench_ctx: BenchContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    with bench_ctx.engine.begin() as c:
        c.execute(text("ALTER TABLE transfers ALTER INDEX ix_transfers_created_at INVISIBLE"))
    assert _invisible_indexes(bench_ctx.engine) == [("transfers", "ix_transfers_created_at")]
    seen_before_cases: list[list[tuple[str, str]]] = []
    choose = index.choose_picks

    def spy(conn: Connection, seed: int) -> tuple[index.Bucket, index.Bucket, index.Bucket]:
        # choose_picks roda antes do primeiro caso: a sobra já deve ter sido limpa.
        seen_before_cases.append(_invisible_indexes(bench_ctx.engine))
        return choose(conn, seed)

    monkeypatch.setattr(index, "choose_picks", spy)
    md = index.run(bench_ctx)
    assert seen_before_cases == [[]]
    assert "transferencias_periodo" in md
    assert _invisible_indexes(bench_ctx.engine) == []
