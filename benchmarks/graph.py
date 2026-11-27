"""Benchmark 5: CTE recursiva (MySQL) contra GQL (BigQuery) nas quatro perguntas do grafo.

Por célula (pergunta, profundidade, janela) roda as duas bases e compara o primeiro resultado
de cada uma. Uma célula cuja primeira execução falha (tempo, teto de bytes, outro erro) é
registrada como está e não é repetida. Antes de cada consulta BigQuery há um dry run; o
`CostGuard` recusa a consulta que estouraria o orçamento e a matriz para ali.

O BigQuery entra por `run_graph(ctx, gq, warehouse)`; `run(ctx)` só monta os clientes reais a
partir das configurações (o projeto vem apenas de `NEXUS_BQ_PROJECT`).
"""

import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, text

from benchmarks.core import BenchContext, markdown_table
from nexus.config import get_settings
from nexus.generator.config import config_for
from nexus.graph.bq import GraphBigQuery
from nexus.graph.compare import Comparison, compare
from nexus.graph.legibility import legibility
from nexus.graph.model import Engine as GraphEngine
from nexus.graph.model import QueryResult, Question
from nexus.graph.mysql import run_mysql
from nexus.graph.params import build_params
from nexus.graph.queries import QueryText, load_query, render
from nexus.risk.detect import data_period
from nexus.risk.model import Period
from nexus.sync.bigquery import MissingProjectError, make_bq_client, make_warehouse
from nexus.sync.catalog import TABLES, Kind
from nexus.sync.state import read_state
from nexus.sync.verify import verify_table
from nexus.sync.warehouse import Warehouse

__all__ = ["CostGuard", "preflight", "q2_seeds", "run", "run_graph", "windows"]

PROFILE = "medium"
BUDGET_BYTES = 50 * 1024**3
TIMEOUT_LABEL = "> 120 s"
DEPTHS = (2, 3, 4, 5, 6)
CHECKED_TABLES = (
    "customers",
    "accounts",
    "devices",
    "customer_identifiers",
    "account_devices",
    "transfers",
    "risk_alerts",
)
Q3_HOPS = (1, 2, 3)
Q4_DEPTH = 4
ALERT_ACCOUNTS = 5
_RANDOM_SEEDS = 10
_CYCLE_CASES = 10
_ERROR_WIDTH = 60


# ---------------------------------------------------------------- custo


class CostGuard:
    """Orçamento de bytes cobrados: `allow` olha a estimativa, `spend` registra o cobrado."""

    def __init__(self, budget_bytes: int = BUDGET_BYTES) -> None:
        self.budget_bytes = budget_bytes
        self.spent = 0

    def allow(self, estimate: int) -> bool:
        return self.spent + estimate <= self.budget_bytes

    def spend(self, billed: int) -> None:
        self.spent += billed


# ---------------------------------------------------------------- pré-requisitos


def preflight(ctx: BenchContext, warehouse: Warehouse, profile: str = PROFILE) -> list[str]:
    """Problemas que impedem medir (lista vazia = pode medir)."""
    problems: list[str] = []
    expected = config_for(profile, ctx.seed, ctx.pepper).customers
    with ctx.engine.connect() as conn:
        found = int(conn.scalar(text("SELECT COUNT(*) FROM customers")) or 0)
        if found != expected:
            # Perfil errado: recusa já, sem tocar o BigQuery.
            return [
                f"customers tem {found} clientes; o perfil {profile} tem {expected} "
                f"(carregue o perfil {profile})"
            ]
        if not _open_alerts(conn, ("circular_transfer",), 1):
            problems.append("não há alerta circular_transfer aberto (rode nexus detect)")
        if not _open_alerts(conn, ("shared_device", "shared_identifier"), 1):
            problems.append(
                "não há alerta shared_device/shared_identifier aberto (rode nexus detect)"
            )
        for name in CHECKED_TABLES:
            if not conn.scalar(text(f"SELECT EXISTS (SELECT 1 FROM `{name}`)")):
                problems.append(f"a tabela {name} está vazia no MySQL")
            mark = read_state(conn, name).watermark
            # Uma linha zerada (claim_state de uma primeira carga interrompida) não vale.
            progressed = mark.id > 0 if TABLES[name].kind is Kind.APPEND else mark.updated_at
            if not progressed:
                problems.append(f"a tabela {name} nunca foi sincronizada (rode nexus sync run)")
    if problems:
        return problems
    for name in CHECKED_TABLES:
        try:
            result = verify_table(ctx.engine, warehouse, TABLES[name])
        except Exception as exc:  # warehouse inalcançável conta como não verificado
            problems.append(f"não foi possível verificar {name}: {exc}")
            continue
        if not result.ok:
            problems.append(
                f"sync verify falhou em {name}: mysql {result.mysql} ≠ warehouse "
                f"{result.warehouse} (rode nexus sync run)"
            )
    return problems


def _open_alerts(conn: Connection, codes: Sequence[str], limit: int) -> list[int]:
    marks = ", ".join(f":c{i}" for i in range(len(codes)))
    rows = conn.execute(
        text(
            "SELECT DISTINCT a.account_id FROM risk_alerts a "
            "JOIN risk_rules r ON r.id = a.rule_id "
            f"WHERE a.status = 'open' AND r.code IN ({marks}) "
            "ORDER BY a.account_id LIMIT :n"
        ),
        {**{f"c{i}": c for i, c in enumerate(codes)}, "n": limit},
    )
    return [int(r[0]) for r in rows]


# ---------------------------------------------------------------- insumos


def q2_seeds(conn: Connection) -> list[int]:
    """Uma conta-membro por caso `cycle` (10 primeiros por id) e 10 contas sorteadas (semente 42).

    Com menos de 10 casos (perfis pequenos) o sorteio completa até 20 sementes.
    """
    cycle = [
        int(r[0])
        for r in conn.execute(
            text(
                "SELECT MIN(ca.account_id) FROM ground_truth_cases c "
                "JOIN ground_truth_case_accounts ca ON ca.case_id = c.id "
                "WHERE c.case_type = 'cycle' GROUP BY c.id ORDER BY c.id LIMIT :n"
            ),
            {"n": _CYCLE_CASES},
        )
    ]
    pool = [
        int(r[0])
        for r in conn.execute(text("SELECT id FROM accounts WHERE kind = 'customer' ORDER BY id"))
    ]
    taken = set(cycle)
    candidates = [a for a in pool if a not in taken]
    wanted = _CYCLE_CASES + _RANDOM_SEEDS - len(cycle)
    drawn = random.Random(42).sample(candidates, min(wanted, len(candidates)))
    return cycle + drawn


def bench_period(conn: Connection, profile: str, seed: int, pepper: str) -> Period:
    """Período medido: o do perfil gerado recortado pelos dados (ignora transferências avulsas)."""
    cfg = config_for(profile, seed, pepper)
    data = data_period(conn)
    start = max(cfg.start_naive, data.start)
    end = min(cfg.start_naive + timedelta(days=cfg.days), data.end)
    if start >= end:
        raise ValueError(
            f"não há transferências no período do perfil {profile} "
            f"({cfg.start_naive:%Y-%m-%d} + {cfg.days} dias)"
        )
    return Period(start, end)


def windows(period: Period) -> list[tuple[str, Period]]:
    """1, 7 e 30 dias e o período inteiro, todos terminando em `period.end`."""

    def last(days: int) -> Period:
        return Period(max(period.start, period.end - timedelta(days=days)), period.end)

    return [
        ("1 dia", last(1)),
        ("7 dias", last(7)),
        ("30 dias", last(30)),
        ("período inteiro", period),
    ]


# ---------------------------------------------------------------- células


@dataclass
class Cell:
    labels: list[str]
    mysql: str = "—"
    bq_job: str = "—"
    bq_wall: str = "—"
    processed: str = "—"
    billed: str = "—"
    comparison: str = "—"
    status: str = "sem comparação"


@dataclass
class Matrix:
    guard: CostGuard
    cells: list[Cell] = field(default_factory=list)
    stopped: str | None = None


class _Bq(Protocol):
    def run(self, text: str, params: Mapping[str, Any]) -> QueryResult: ...

    def estimate(self, text: str, params: Mapping[str, Any]) -> int: ...


def _failure(result: QueryResult) -> str:
    if result.error == "timeout":
        return TIMEOUT_LABEL
    return f"erro: {str(result.error)[:_ERROR_WIDTH]}"


def _seconds(values: Sequence[float], expected: int) -> str:
    """Mediana; com menos amostras que o pedido, mostra quantas valeram (ex.: "1.230 (3 de 5)")."""
    if not values:
        return "—"
    text_ = f"{statistics.median(values):.3f}"
    return text_ if len(values) >= expected else f"{text_} ({len(values)} de {expected})"


def _measure_mysql(
    sql_engine: Engine, sql: str, params: Mapping[str, Any], repeat: int
) -> tuple[QueryResult, str]:
    """A primeira execução aquece e fornece o resultado; a mediana vem das `repeat` seguintes."""
    first = run_mysql(sql_engine, sql, params)
    if not first.ok:
        return first, _failure(first)
    samples = []
    for _ in range(repeat):
        again = run_mysql(sql_engine, sql, params)
        if again.ok:
            samples.append(again.seconds)
    if not samples and repeat > 0:
        return first, f"{first.seconds:.3f} (só o aquecimento; 0 de {repeat})"
    return first, _seconds(samples, repeat)


def _measure_bq(
    gq: _Bq, guard: CostGuard, gql: str, params: Mapping[str, Any], repeat: int
) -> tuple[QueryResult | None, list[float], list[float], bool]:
    """Roda `repeat` vezes sem aquecimento. Devolve (primeiro, job, parede, recusado).

    `None` como primeiro resultado: o guarda recusou antes da primeira execução.
    """
    first: QueryResult | None = None
    jobs: list[float] = []
    walls: list[float] = []
    for _ in range(repeat):
        try:
            estimate = gq.estimate(gql, params)
        except Exception as exc:  # dry run recusado (sintaxe, permissão): fica registrado
            failed = QueryResult([], 0.0, None, 0, 0, str(exc))
            return (first or failed), jobs, walls, False
        if not guard.allow(estimate):
            return first, jobs, walls, True
        result = gq.run(gql, params)
        if not result.ok:
            # Job estourado ou cancelado pode ser cobrado sem o cliente saber quanto: nunca menos
            # que a estimativa.
            result = replace(result, bytes_billed=max(result.bytes_billed, estimate))
        guard.spend(result.bytes_billed)
        if first is None:
            first = result
        if not result.ok:
            break
        walls.append(result.seconds)
        if result.job_seconds is not None:
            jobs.append(result.job_seconds)
    return first, jobs, walls, False


def _comparison_text(cmp: Comparison) -> str:
    if cmp.status == "diferente":
        return f"diferente (só mysql {cmp.only_mysql}, só bigquery {cmp.only_bigquery})"
    if cmp.status == "igual":
        return f"igual ({cmp.size})"
    return cmp.status


def _run_cell(
    ctx: BenchContext,
    gq: _Bq,
    matrix: Matrix,
    question: Question,
    params: Mapping[str, Any],
    labels: list[str],
) -> bool:
    """Mede a célula e a acrescenta à matriz. Falso se o guarda parou a matriz."""
    sql = render(load_query(question, GraphEngine.MYSQL), params)
    gql = render(load_query(question, GraphEngine.BIGQUERY), params)
    cell = Cell(labels)
    mysql_first, cell.mysql = _measure_mysql(ctx.engine, sql, params, ctx.repeat)
    bq_first, jobs, walls, refused = _measure_bq(gq, matrix.guard, gql, params, ctx.repeat)
    if refused and bq_first is None:
        matrix.stopped = " / ".join(labels)
        return False
    if bq_first is not None:
        cell.processed = str(bq_first.bytes_processed)
        cell.billed = str(bq_first.bytes_billed)
        if bq_first.ok:
            cell.bq_job = _seconds(jobs, ctx.repeat)
            cell.bq_wall = _seconds(walls, ctx.repeat)
        else:
            cell.bq_job = cell.bq_wall = _failure(bq_first)
        cmp = compare(question, mysql_first, bq_first)
        cell.status = cmp.status
        cell.comparison = _comparison_text(cmp)
    matrix.cells.append(cell)
    if refused:
        matrix.stopped = f"{' / '.join(labels)} (durante as repetições)"
        return False
    return True


def _measure_matrix(
    ctx: BenchContext, gq: _Bq, guard: CostGuard, period: Period, seeds: list[int]
) -> tuple[Matrix, Matrix]:
    grid = Matrix(guard)
    for question in (Question.Q1, Question.Q2):
        for depth in DEPTHS:
            for name, window in windows(period):
                params = build_params(
                    question,
                    start=window.start,
                    end=window.end,
                    depth=depth,
                    seeds=seeds if question is Question.Q2 else None,
                    account_id=None,
                    period=period,
                )
                labels = [question.value.upper(), str(depth), name]
                if not _run_cell(ctx, gq, grid, question, params, labels):
                    return grid, Matrix(guard, stopped=grid.stopped)
    local = Matrix(guard)
    with ctx.engine.connect() as conn:
        circular = _open_alerts(conn, ("circular_transfer",), ALERT_ACCOUNTS)
        sharing = _open_alerts(conn, ("shared_device", "shared_identifier"), ALERT_ACCOUNTS)
    plan = [(Question.Q3, h, a) for a in circular for h in Q3_HOPS]
    plan += [(Question.Q4, Q4_DEPTH, a) for a in sharing]
    for question, depth, account in plan:
        params = build_params(
            question,
            start=None,
            end=None,
            depth=depth,
            seeds=None,
            account_id=account,
            period=period,
        )
        labels = [question.value.upper(), str(depth), f"conta {account}"]
        if not _run_cell(ctx, gq, local, question, params, labels):
            break
    return grid, local


# ---------------------------------------------------------------- relatório

_HEADERS = [
    "Pergunta",
    "Prof.",
    "Janela / conta",
    "MySQL (s)",
    "BigQuery job (s)",
    "BigQuery parede (s)",
    "Bytes processados",
    "Bytes cobrados",
    "Comparação",
]
_QUESTIONS = (Question.Q1, Question.Q2, Question.Q3, Question.Q4)


def _rendered(question: Question, engine: GraphEngine) -> QueryText:
    """O texto como vai ao executor (Q4 em GQL com `depth = 4`), para contar e mostrar."""
    query = load_query(question, engine)
    return replace(query, text=render(query, {"depth": Q4_DEPTH}))


def _legibility_section() -> str:
    rows: list[list[str]] = []
    for question in _QUESTIONS:
        for engine in (GraphEngine.MYSQL, GraphEngine.BIGQUERY):
            m = legibility(_rendered(question, engine).text)
            rows.append(
                [
                    question.value.upper(),
                    "SQL (CTE recursiva)" if engine is GraphEngine.MYSQL else "GQL",
                    str(m.lines),
                    str(m.joins),
                    "sim" if m.recursive else "não",
                    "sim" if m.manual_path_state else "não",
                ]
            )
    return markdown_table(
        ["Pergunta", "Texto", "Linhas", "JOINs / arestas", "Recursiva", "Estado de caminho à mão"],
        rows,
    )


def _cells_table(matrix: Matrix) -> str:
    rows = [
        [
            *c.labels,
            c.mysql,
            c.bq_job,
            c.bq_wall,
            c.processed,
            c.billed,
            c.comparison,
        ]
        for c in matrix.cells
    ]
    return markdown_table(_HEADERS, rows)


def _texts_section() -> str:
    blocks: list[str] = []
    for question in _QUESTIONS:
        for engine, lang in ((GraphEngine.BIGQUERY, "sql"), (GraphEngine.MYSQL, "sql")):
            q = _rendered(question, engine)
            label = "GQL" if engine is GraphEngine.BIGQUERY else "SQL"
            if question is Question.Q4 and engine is GraphEngine.BIGQUERY:
                label += f" (depth = {Q4_DEPTH})"
            blocks.append(
                f"#### {question.value.upper()} — {label}\n\n```{lang}\n{q.text.rstrip()}\n```"
            )
    return "\n\n".join(blocks)


def _report(grid: Matrix, local: Matrix, guard: CostGuard, seeds: list[int]) -> str:
    cells = [*grid.cells, *local.cells]
    unmatched = sum(1 for c in cells if c.status == "sem comparação")
    different = sum(1 for c in cells if c.status == "diferente")
    parts = [
        "### 1. Legibilidade\n\n" + _legibility_section(),
        "### 2. Q1 e Q2 por profundidade e janela\n\n"
        f"Sementes de Q2 ({len(seeds)}): {', '.join(map(str, seeds))}.\n\n" + _cells_table(grid),
        "### 3. Q3 (saltos 1 a 3) e Q4 (profundidade 4)\n\n" + _cells_table(local),
    ]
    stopped = grid.stopped or local.stopped
    if stopped:
        parts.append(
            f"**Matriz interrompida pelo teto de custo** em: {stopped}. "
            "As células seguintes não foram medidas."
        )
    parts.append(
        "### 4. Totais\n\n"
        + markdown_table(
            ["Item", "Valor"],
            [
                ["Bytes cobrados (BigQuery)", f"{guard.spent} ({guard.spent / 1024**3:.3f} GiB)"],
                ["Teto de custo", f"{guard.budget_bytes} ({guard.budget_bytes / 1024**3:.0f} GiB)"],
                ['Células "sem comparação"', str(unmatched)],
                ['Células "diferente"', str(different)],
                ["Células medidas", str(len(cells))],
            ],
        )
        + "\n\nCélulas BigQuery que falharam (timeout, teto de bytes ou erro) entram no total "
        "como max(bytes cobrados reportados, estimativa do dry run)."
    )
    parts.append("### 5. Texto das consultas\n\n" + _texts_section())
    return "\n\n".join(parts)


# ---------------------------------------------------------------- entrada


def run_graph(
    ctx: BenchContext,
    gq: _Bq,
    warehouse: Warehouse,
    *,
    profile: str = PROFILE,
    budget_bytes: int = BUDGET_BYTES,
) -> str:
    """Corpo do relatório com os clientes dados (os testes passam falsos)."""
    problems = preflight(ctx, warehouse, profile)
    if problems:
        raise ValueError("benchmark graph recusado:\n- " + "\n- ".join(problems))
    guard = CostGuard(budget_bytes)
    with ctx.engine.connect() as conn:
        period = bench_period(conn, profile, ctx.seed, ctx.pepper)
        seeds = q2_seeds(conn)
    grid, local = _measure_matrix(ctx, gq, guard, period, seeds)
    body = _report(grid, local, guard, seeds)
    fmt = "%Y-%m-%d %H:%M:%S"
    days = config_for(profile, ctx.seed, ctx.pepper).days
    legend = (
        f"Período medido: {period.start:{fmt}} a {period.end:{fmt}} (perfil {profile}, "
        f"{days} dias); transferências fora dele não entram em Q1 e Q2. "
        "Q1 usa `min_length = max_length = profundidade`, `hours = 72` e "
        "`lookback = início − 72 h`. Tempos são medianas de `--repeat` execuções "  # noqa: RUF001
        "(MySQL: 1 aquecimento antes; BigQuery: sem aquecimento e sem cache). "
        'Célula com erro não é repetida e fica "sem comparação".'
    )
    return f"{legend}\n\n{body}"


def run(ctx: BenchContext) -> str:
    # A matriz e o preflight são do medium; outro perfil gravaria números do medium na seção
    # errada do relatório. Recusa antes de criar o cliente do BigQuery.
    if ctx.profile != PROFILE:
        raise ValueError(
            f"o benchmark graph só roda no perfil {PROFILE} (pedido: {ctx.profile}); "
            f"use --profile {PROFILE}"
        )
    settings = get_settings()
    try:
        client = make_bq_client(settings)
        warehouse = make_warehouse(settings)
    except MissingProjectError as exc:
        raise ValueError(str(exc)) from exc
    gq = GraphBigQuery(client, settings.bq_dataset, settings.bq_max_bytes_billed)
    return run_graph(ctx, gq, warehouse)
