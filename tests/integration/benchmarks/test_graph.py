"""Benchmark 5 (grafo): MySQL real do Testcontainers e BigQuery falso (sem chamadas ao GCP)."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import Engine

from benchmarks.core import BenchContext
from benchmarks.graph import (
    CHECKED_TABLES,
    CostGuard,
    _measure_bq,
    _measure_mysql,
    bench_period,
    preflight,
    q2_seeds,
    run_graph,
    windows,
)
from benchmarks.runner import ORDER, REGISTRY
from nexus.generator.config import config_for
from nexus.graph.model import QueryResult
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
from nexus.sync.catalog import TABLES, SyncTable
from nexus.sync.memory import InMemoryWarehouse
from nexus.sync.pipeline import sync_table
from nexus.sync.state import Watermark, claim_state
from nexus.sync.verify import mysql_checksum
from nexus.sync.warehouse import Checksum, Warehouse
from tests.integration import risk_factories as rf

pytestmark = pytest.mark.integration


class MirrorWarehouse:
    """Espelho perfeito: o checksum é o do próprio MySQL."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        assert upto is not None
        with self.engine.connect() as conn:
            return mysql_checksum(conn, spec, upto)


def as_warehouse(fake: object) -> Warehouse:
    return cast(Warehouse, fake)


class StaleWarehouse:
    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        return Checksum(-1, -1, -1, -1)


class FakeGq:
    def __init__(
        self,
        *,
        error: str | None = None,
        estimate: int = 10,
        billed: int = 10,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self.error = error
        self.estimate_bytes = estimate
        self.billed = billed
        self.rows = rows or []
        self.runs = 0

    def estimate(self, text: str, params: Mapping[str, Any]) -> int:
        return self.estimate_bytes

    def run(self, text: str, params: Mapping[str, Any]) -> QueryResult:
        self.runs += 1
        if self.error is not None:
            return QueryResult([], 1.0, None, 0, 0, self.error)
        return QueryResult(self.rows, 0.5, 0.25, self.billed, self.billed, None)


@pytest.fixture
def detected_ctx(bench_ctx: BenchContext) -> BenchContext:
    with bench_ctx.engine.connect() as conn:
        period = data_period(conn)
    run_detection(bench_ctx.engine, period)
    return replace(bench_ctx, repeat=1)


@pytest.fixture
def synced(detected_ctx: BenchContext) -> Warehouse:
    """Alertas detectados e as sete tabelas sincronizadas num warehouse em memória."""
    warehouse = InMemoryWarehouse()
    specs = [TABLES[n] for n in CHECKED_TABLES]
    warehouse.ensure_tables(specs)
    for spec in specs:
        sync_table(detected_ctx.engine, warehouse, spec, lag=timedelta(0), quiet_db=True)
    return as_warehouse(warehouse)


def test_preflight_refuses_wrong_profile(detected_ctx: BenchContext, synced: Warehouse) -> None:
    problems = preflight(detected_ctx, synced)  # perfil medium
    assert any("medium" in p for p in problems)


def test_preflight_accepts_loaded_synced_profile(
    detected_ctx: BenchContext, synced: Warehouse
) -> None:
    assert preflight(detected_ctx, synced, "tiny") == []


def test_preflight_refuses_never_synced_tables(detected_ctx: BenchContext) -> None:
    # Warehouse espelho perfeito, mas sem nenhuma marca em sync_state: verify_table passaria.
    problems = preflight(detected_ctx, as_warehouse(MirrorWarehouse(detected_ctx.engine)), "tiny")
    assert any("transfers" in p and "nunca foi sincronizada" in p for p in problems)


def test_preflight_refuses_zeroed_sync_state(detected_ctx: BenchContext) -> None:
    with detected_ctx.engine.begin() as conn:
        for name in CHECKED_TABLES:
            claim_state(conn, name)  # primeira carga interrompida: marca zerada
    problems = preflight(detected_ctx, as_warehouse(MirrorWarehouse(detected_ctx.engine)), "tiny")
    for name in CHECKED_TABLES:
        assert any(name in p and "nunca foi sincronizada" in p for p in problems)


def test_wrong_profile_does_not_touch_warehouse(detected_ctx: BenchContext) -> None:
    class Boom:
        def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
            raise AssertionError("o warehouse não deveria ser consultado")

    assert preflight(detected_ctx, as_warehouse(Boom()))


def test_preflight_refuses_unsynced(detected_ctx: BenchContext, synced: Warehouse) -> None:
    problems = preflight(detected_ctx, as_warehouse(StaleWarehouse()), "tiny")
    assert any("transfers" in p and "sync verify" in p for p in problems)


def test_preflight_refuses_without_alerts(bench_ctx: BenchContext) -> None:
    problems = preflight(bench_ctx, as_warehouse(MirrorWarehouse(bench_ctx.engine)), "tiny")
    assert any("circular_transfer" in p for p in problems)
    assert any("shared_device" in p for p in problems)


def test_q2_seeds_stable_and_twenty(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as conn:
        first, second = q2_seeds(conn), q2_seeds(conn)
    assert first == second
    assert len(first) == 20
    assert len(set(first)) == 20


def test_windows_end_at_period_end() -> None:
    period = Period(datetime(2026, 1, 1), datetime(2026, 4, 1))
    result = windows(period)
    assert [name for name, _ in result] == ["1 dia", "7 dias", "30 dias", "período inteiro"]
    assert all(w.end == period.end for _, w in result)
    assert result[-1][1] == period
    assert result[0][1].start == datetime(2026, 3, 31)


def test_cost_guard_stops_before_budget() -> None:
    g = CostGuard(100)
    g.spend(90)
    assert g.allow(5)
    assert not g.allow(20)


def test_error_cell_recorded_not_raised(detected_ctx: BenchContext, synced: Warehouse) -> None:
    gq = FakeGq(error="timeout")
    body = run_graph(detected_ctx, gq, synced, profile="tiny")
    assert "> 120 s" in body
    assert "max(bytes cobrados reportados, estimativa do dry run)" in body
    assert "sem comparação" in body
    assert gq.runs >= 40  # uma execução por célula (repeat=1), sem repetir após erro
    assert 'Células "sem comparação"' in body


def test_other_error_is_recorded_with_message(
    detected_ctx: BenchContext, synced: Warehouse
) -> None:
    body = run_graph(detected_ctx, FakeGq(error="bytes_limit"), synced, profile="tiny")
    assert "erro: bytes_limit" in body


def test_cost_guard_stops_matrix_and_reports_where(
    detected_ctx: BenchContext, synced: Warehouse
) -> None:
    gq = FakeGq(estimate=60, billed=60)
    body = run_graph(
        detected_ctx,
        gq,
        synced,
        profile="tiny",
        budget_bytes=100,
    )
    assert gq.runs == 1  # 60 cabe; a segunda estimativa (60 + 60 > 100) para a matriz
    assert "interrompida pelo teto de custo" in body
    assert "Q1 / 2 / 7 dias" in body


def test_report_sections_and_totals(detected_ctx: BenchContext, synced: Warehouse) -> None:
    gq = FakeGq(billed=7)
    body = run_graph(detected_ctx, gq, synced, profile="tiny")
    for heading in ("Legibilidade", "Q1 e Q2", "Q3", "Totais", "Texto das consultas"):
        assert heading in body
    assert f"| Bytes cobrados (BigQuery) | {gq.runs * 7} " in body
    assert "```sql" in body
    assert "WITH RECURSIVE" in body


def test_failed_bq_run_spends_at_least_the_estimate() -> None:
    guard = CostGuard(1000)
    gq = FakeGq(error="timeout", estimate=300)
    first, _, _, refused = _measure_bq(gq, guard, "q", {}, 3)
    assert first is not None and first.bytes_billed == 300
    assert guard.spent == 300 and not refused and gq.runs == 1


def test_partial_repeats_show_sample_count() -> None:
    from benchmarks.graph import _seconds

    assert _seconds([1.0, 2.0, 3.0], 5) == "2.000 (3 de 5)"
    assert _seconds([1.0], 1) == "1.000"


def test_q4_gql_text_is_rendered(detected_ctx: BenchContext, synced: Warehouse) -> None:
    body = run_graph(detected_ctx, FakeGq(), synced, profile="tiny")
    assert "GQL (depth = 4)" in body
    assert "{max_edges}" not in body
    assert "{1, 12}" in body  # 3 arestas por ligação x profundidade 4


def test_graph_not_in_all() -> None:
    assert "graph" in REGISTRY
    assert "graph" not in ORDER
    assert REGISTRY["graph"].needs_profile is False


def test_bench_period_clips_to_profile(bench_ctx: BenchContext) -> None:
    cfg = config_for("tiny", bench_ctx.seed, bench_ctx.pepper)
    with bench_ctx.engine.begin() as conn:
        first = data_period(conn).start
        src, dst = rf.account(conn), rf.account(conn)
        # Transferência avulsa bem depois do fim do perfil (o banco é limpo a cada teste).
        rf.transfer(conn, src, dst, cfg.start_naive + timedelta(days=200))
        assert data_period(conn).end > cfg.start_naive + timedelta(days=100)
        period = bench_period(conn, "tiny", bench_ctx.seed, bench_ctx.pepper)
    assert period.end == cfg.start_naive + timedelta(days=7)
    assert period.start == first


def test_bench_period_empty_raises(
    bench_ctx: BenchContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    import benchmarks.graph as graph

    future = datetime(2030, 1, 1)
    monkeypatch.setattr(graph, "data_period", lambda conn: Period(future, future))
    with bench_ctx.engine.connect() as conn, pytest.raises(ValueError, match="período do perfil"):
        bench_period(conn, "tiny", bench_ctx.seed, bench_ctx.pepper)


def test_measure_mysql_only_warmup_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    import benchmarks.graph as graph

    calls = 0

    def fake(engine: object, sql: str, params: Mapping[str, Any]) -> QueryResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            return QueryResult([], 1.5, None, 0, 0, None)
        return QueryResult([], 120.0, None, 0, 0, "timeout")

    monkeypatch.setattr(graph, "run_mysql", fake)
    _, cell = _measure_mysql(cast(Engine, None), "q", {}, 3)
    assert cell.startswith("1.500")
    assert "só o aquecimento; 0 de 3" in cell


def test_report_states_measured_period(detected_ctx: BenchContext, synced: Warehouse) -> None:
    body = run_graph(detected_ctx, FakeGq(), synced, profile="tiny")
    assert "Período medido: " in body
    assert "(perfil tiny, 7 dias)" in body
