"""Q1-Q4: o GQL no BigQuery devolve exatamente o mesmo conjunto que o SQL no MySQL.

Um único arquivo (uma única carga do `tiny` no BigQuery, ~2 min). Cada igualdade também exige
resultado não vazio onde o `tiny` garante dados, para que "igual" não seja dois vazios.
"""

import random
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, bindparam, text

from nexus.config import Settings
from nexus.graph.bq import GraphBigQuery
from nexus.graph.compare import Comparison, compare, normalize
from nexus.graph.model import Engine, QueryResult, Question
from nexus.graph.mysql import run_mysql
from nexus.graph.queries import load_query, render
from nexus.risk.detect import data_period
from nexus.sync.bigquery import BigQueryWarehouse
from nexus.sync.catalog import TABLES
from nexus.sync.pipeline import sync_table
from tests.integration import risk_factories as rf
from tests.integration.graph.conftest import BqGraphDataset

pytestmark = [
    pytest.mark.integration,
    pytest.mark.bigquery,
    pytest.mark.skipif(not Settings().bq_project, reason="sem NEXUS_BQ_PROJECT"),
]

SYS = 1
MAX_HOURS = 72  # parâmetro de catálogo da regra circular_transfer


def _run_both(
    d: BqGraphDataset, question: Question, params: dict[str, Any]
) -> tuple[QueryResult, QueryResult, Comparison]:
    sql = load_query(question, Engine.MYSQL)
    gql = load_query(question, Engine.BIGQUERY)
    mysql = run_mysql(d.engine, render(sql, params), params)
    bq = d.gq.run(render(gql, params), params)
    assert mysql.ok, mysql.error
    assert bq.ok, bq.error
    return mysql, bq, compare(question, mysql, bq)


def _assert_equal(question: Question, mysql: QueryResult, bq: QueryResult, c: Comparison) -> None:
    left, right = normalize(question, mysql.rows), normalize(question, bq.rows)
    detail = (
        f"só MySQL: {sorted(left - right, key=repr)}; só BigQuery: {sorted(right - left, key=repr)}"
    )
    assert c.status == "igual", detail


def _q1_params(start: datetime, end: datetime, lo: int, hi: int) -> dict[str, Any]:
    return {
        "start": start,
        "end": end,
        "lookback": start - timedelta(hours=MAX_HOURS),
        "hours": MAX_HOURS,
        "min_length": lo,
        "max_length": hi,
        "sys": SYS,
    }


def _period(d: BqGraphDataset) -> tuple[datetime, datetime]:
    with d.engine.connect() as c:
        p = data_period(c)
    return p.start, p.end


def _case_members(c: Connection, case_type: str) -> list[list[int]]:
    rows = c.execute(
        text(
            "SELECT ca.case_id, ca.account_id FROM ground_truth_case_accounts ca"
            " JOIN ground_truth_cases g ON g.id = ca.case_id"
            " WHERE g.case_type = :t ORDER BY ca.case_id, ca.account_id"
        ),
        {"t": case_type},
    ).all()
    cases: dict[int, list[int]] = {}
    for case_id, account_id in rows:
        cases.setdefault(int(case_id), []).append(int(account_id))
    return list(cases.values())


def _planted_ring_length(d: BqGraphDataset) -> int:
    with d.engine.connect() as c:
        (ring,) = _case_members(c, "cycle")  # o `tiny` planta exatamente um anel
    return len(ring)


def _alerted_account(c: Connection, *codes: str) -> int | None:
    value = c.execute(
        text(
            "SELECT MIN(a.account_id) FROM risk_alerts a JOIN risk_rules r ON r.id = a.rule_id"
            " WHERE r.code IN :codes"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": list(codes)},
    ).scalar()
    return None if value is None else int(value)


@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_q1_equal(bq_graph_dataset: BqGraphDataset, k: int) -> None:
    d = bq_graph_dataset
    start, end = _period(d)
    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(start, end, k, k))
    _assert_equal(Question.Q1, mysql, bq, c)
    # Só o comprimento do anel plantado (6 no seed 7) tem anel garantido; nos outros k o
    # `tiny` pode ter ou não anel ao acaso (no seed 7: um de 4, nenhum de 3 ou 5), então ali a
    # igualdade vale sem exigir tamanho. Os anéis não vazios provam a consulta; os vazios
    # provam que o GQL não inventa anel onde o SQL não acha.
    if k == _planted_ring_length(d):
        assert c.size >= 1


def test_q1_nonempty_on_tiny(bq_graph_dataset: BqGraphDataset) -> None:
    d = bq_graph_dataset
    start, end = _period(d)
    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(start, end, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, c)
    assert c.size >= 1


# 2-4 são os do plano; 5 e 6 entram porque o anel plantado do `tiny` (seed 7) tem 6 contas,
# o único k com anel garantido (no seed 7 há também dois anéis de 4 ao acaso).
@pytest.mark.parametrize("k", [2, 3, 4, 5, 6])
def test_q2_equal(bq_graph_dataset: BqGraphDataset, k: int) -> None:
    d = bq_graph_dataset
    start, end = _period(d)
    with d.engine.connect() as conn:
        members = [ring[0] for ring in _case_members(conn, "cycle")]
        accounts = [
            int(a)
            for a in conn.execute(
                text("SELECT id FROM accounts WHERE id <> :sys ORDER BY id"), {"sys": SYS}
            ).scalars()
        ]
    seeds = sorted(set(members) | set(random.Random(42).sample(accounts, 5)))
    params = {"start": start, "end": end, "k": k, "seeds": seeds, "sys": SYS}
    mysql, bq, c = _run_both(d, Question.Q2, params)
    _assert_equal(Question.Q2, mysql, bq, c)
    if k == _planted_ring_length(d):
        assert c.size >= 1  # a semente do caso `cycle` está no anel plantado


# 3 além dos 1-2 do plano: no `tiny` (quase bipartido) só com 3 saltos um caminho que não é o
# mais curto chega a um nó já visto (a -> x -> a -> x), o que prova o MIN da distância.
@pytest.mark.parametrize("hops", [1, 2, 3])
def test_q3_equal(bq_graph_dataset: BqGraphDataset, hops: int) -> None:
    d = bq_graph_dataset
    with d.engine.connect() as conn:
        account = _alerted_account(conn, "circular_transfer")
    assert account is not None, "o tiny deveria ter alerta circular_transfer"
    params = {"account_id": account, "hops": hops, "sys": SYS}
    mysql, bq, c = _run_both(d, Question.Q3, params)
    _assert_equal(Question.Q3, mysql, bq, c)
    distances = {r["distance"] for r in mysql.rows}
    assert distances == set(range(hops + 1))  # a própria conta e vizinhos em cada salto


def test_q4_equal(bq_graph_dataset: BqGraphDataset) -> None:
    d = bq_graph_dataset
    with d.engine.connect() as conn:
        account = _alerted_account(conn, "shared_device", "shared_identifier")
    assert account is not None, "o tiny deveria ter alerta de compartilhamento"
    params = {"account_id": account, "depth": 4, "sys": SYS}
    mysql, bq, c = _run_both(d, Question.Q4, params)
    _assert_equal(Question.Q4, mysql, bq, c)
    assert c.size >= 3  # a conta e pelo menos 2 que compartilham com ela (SHARED_SIZE >= 3)


def test_window_boundary_equal(bq_graph_dataset: BqGraphDataset) -> None:
    """Fechamento exatamente em `start` entra; exatamente em `end` não entra, nas duas bases."""
    d = bq_graph_dataset
    start, end = _period(d)
    full, _, _ = _run_both(d, Question.Q1, _q1_params(start, end, 3, 6))
    closed_at = min(r["closed_at"] for r in full.rows)
    ring = normalize(Question.Q1, [r for r in full.rows if r["closed_at"] == closed_at])

    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(closed_at, end, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, c)
    assert ring <= normalize(Question.Q1, bq.rows)

    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(start, closed_at, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, c)
    assert not ring & normalize(Question.Q1, bq.rows)


def test_gql_refused_by_byte_cap(bq_graph_dataset: BqGraphDataset) -> None:
    d = bq_graph_dataset
    start, end = _period(d)
    capped = GraphBigQuery(d.client, d.dataset, max_bytes_billed=1)
    params = {"start": start, "end": end, "k": 3, "seeds": [2, 3], "sys": SYS}
    gql = load_query(Question.Q2, Engine.BIGQUERY)
    result = capped.run(render(gql, params), params)
    assert result.error == "bytes_limit"


def test_system_account_and_rejected_never_form_ring(bq_graph_dataset: BqGraphDataset) -> None:
    """Anel com transferência rejected e anel pela conta de sistema não contam (Q1 e Q2),
    nas duas bases; um anel posted ao lado, na mesma janela, prova que a janela não é vazia.

    Grava nas duas bases (MySQL e re-sync de `transfers`), 30 dias antes do período: os outros
    testes continuam comparando bases iguais em qualquer ordem."""
    d = bq_graph_dataset
    start, _ = _period(d)
    at = start - timedelta(days=30)
    with d.engine.begin() as conn:
        a, b, c, x, y, f, g, h, u, v = (
            int(v)
            for v in conn.execute(
                text(
                    "SELECT id FROM accounts WHERE kind = 'customer' AND balance_cents >= 100000"
                    " ORDER BY id DESC LIMIT 10"
                )
            ).scalars()
        )
        hop = timedelta(hours=1)
        rf.transfer(conn, u, v, at)  # u <-> v: anel de 2, e não um anel simples de 4
        rf.transfer(conn, v, u, at + hop)
        rf.transfer(conn, a, b, at)  # a -> b -> c -> a, com a volta rejected
        rf.transfer(conn, b, c, at + hop)
        rf.transfer(conn, c, a, at + 2 * hop, status="rejected")
        rf.transfer(conn, x, SYS, at + 3 * hop)  # x -> sistema -> y -> x
        rf.transfer(conn, SYS, y, at + 4 * hop)
        rf.transfer(conn, y, x, at + 5 * hop)
        ring = [
            rf.transfer(conn, f, g, at + 6 * hop),  # controle: f -> g -> h -> f, posted
            rf.transfer(conn, g, h, at + 7 * hop),
            rf.transfer(conn, h, f, at + 8 * hop),
        ]
    settings = Settings()
    warehouse = BigQueryWarehouse(
        d.client, d.dataset, settings.bq_location, settings.bq_max_bytes_billed
    )
    sync_table(d.engine, warehouse, TABLES["transfers"], lag=timedelta(0), quiet_db=True)

    w0, w1 = at - hop, at + timedelta(days=1)
    mysql, bq, cmp = _run_both(d, Question.Q1, _q1_params(w0, w1, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, cmp)
    assert normalize(Question.Q1, bq.rows) == {tuple(ring)}

    params = {"start": w0, "end": w1, "k": 3, "seeds": [a, b, c, x, y, f], "sys": SYS}
    mysql, bq, cmp = _run_both(d, Question.Q2, params)
    _assert_equal(Question.Q2, mysql, bq, cmp)
    # ids em ordem decrescente: h é a menor conta, então o anel normalizado começa por ela
    assert normalize(Question.Q2, bq.rows) == {(h, f, g)}

    for k, expected in ((2, {(v, u)}), (4, set())):  # u -> v -> u -> v -> u não é simples
        params = {"start": w0, "end": w1, "k": k, "seeds": [u], "sys": SYS}
        mysql, bq, cmp = _run_both(d, Question.Q2, params)
        _assert_equal(Question.Q2, mysql, bq, cmp)
        assert normalize(Question.Q2, bq.rows) == expected


def test_q4_link_rules_equal(bq_graph_dataset: BqGraphDataset) -> None:
    """Componente montado à mão, gravado nas duas bases: duas contas do mesmo cliente não se
    ligam; a cadeia dispositivo/identificador conta ligações, não arestas (a6 está a 5
    ligações e 11 arestas, dentro do limite de 12 arestas, e fica de fora com depth=4)."""
    d = bq_graph_dataset
    start, _ = _period(d)
    at = start - timedelta(days=30)
    with d.engine.begin() as conn:
        c1, c2, c3 = rf.customer(conn), rf.customer(conn), rf.customer(conn)
        a1, a1b = rf.account(conn, c1, balance=0), rf.account(conn, c1, balance=0)
        a2, a3 = rf.account(conn, c2, balance=0), rf.account(conn, c3, balance=0)
        a4, a5, a6 = (rf.account(conn, balance=0) for _ in range(3))
        phone = uuid4().bytes * 2
        rf.identifier(conn, c2, "phone", phone, at)
        rf.identifier(conn, c3, "phone", phone, at)
        for left, right in ((a1, a2), (a3, a4), (a4, a5), (a5, a6)):
            dev = rf.device(conn)
            rf.link_device(conn, left, dev, at)
            rf.link_device(conn, right, dev, at)
    settings = Settings()
    warehouse = BigQueryWarehouse(
        d.client, d.dataset, settings.bq_location, settings.bq_max_bytes_billed
    )
    for name in ("customers", "accounts", "devices", "account_devices", "customer_identifiers"):
        sync_table(d.engine, warehouse, TABLES[name], lag=timedelta(0), quiet_db=True)

    params = {"account_id": a1, "depth": 4, "sys": SYS}
    mysql, bq, cmp = _run_both(d, Question.Q4, params)
    _assert_equal(Question.Q4, mysql, bq, cmp)
    reached = normalize(Question.Q4, bq.rows)
    assert reached == {a1, a2, a3, a4, a5}
    assert a1b not in reached and a6 not in reached
