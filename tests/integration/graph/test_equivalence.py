"""Q1-Q4: o GQL no BigQuery devolve exatamente o mesmo conjunto que o SQL no MySQL.

Um único arquivo (uma única carga do `tiny` no BigQuery, ~2 min). Cada igualdade também exige
resultado não vazio onde o `tiny` garante dados, para que "igual" não seja dois vazios.

Isolamento: os fatos do `tiny` (período, anel plantado, sementes, contas alertadas) são lidos
uma vez pela fixture `tiny`, antes de qualquer gravação. Os casos montados à mão (fixture
`handmade`) usam só clientes e contas novos, sem ligação com o `tiny` (o financiamento vem da
conta de sistema, fora de todas as perguntas), e datas 30 dias antes do período do `tiny`: os
volumes dos testes sobre o `tiny` não dependem da ordem dos testes.
"""

import random
from dataclasses import dataclass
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


def _alerted_account(c: Connection, *codes: str) -> int | None:
    value = c.execute(
        text(
            "SELECT MIN(a.account_id) FROM risk_alerts a JOIN risk_rules r ON r.id = a.rule_id"
            " WHERE r.code IN :codes"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": list(codes)},
    ).scalar()
    return None if value is None else int(value)


@dataclass(frozen=True)
class Tiny:
    start: datetime
    end: datetime
    ring_length: int  # o `tiny` planta exatamente um anel
    q2_seeds: list[int]  # um membro de cada caso `cycle` + 5 contas fixas (semente 42)
    q3_account: int  # menor conta com alerta circular_transfer
    q4_account: int  # menor conta com alerta shared_device/shared_identifier


@pytest.fixture(scope="module")
def tiny(bq_graph_dataset: BqGraphDataset) -> Tiny:
    with bq_graph_dataset.engine.connect() as conn:
        period = data_period(conn)
        rings = _case_members(conn, "cycle")
        accounts = [
            int(a)
            for a in conn.execute(
                text("SELECT id FROM accounts WHERE id <> :sys ORDER BY id"), {"sys": SYS}
            ).scalars()
        ]
        q3 = _alerted_account(conn, "circular_transfer")
        q4 = _alerted_account(conn, "shared_device", "shared_identifier")
    (ring,) = rings
    assert q3 is not None, "o tiny deveria ter alerta circular_transfer"
    assert q4 is not None, "o tiny deveria ter alerta de compartilhamento"
    seeds = sorted({r[0] for r in rings} | set(random.Random(42).sample(accounts, 5)))
    return Tiny(period.start, period.end, len(ring), seeds, q3, q4)


@pytest.mark.parametrize("k", [2, 3, 4, 5, 6])
def test_q1_equal(bq_graph_dataset: BqGraphDataset, tiny: Tiny, k: int) -> None:
    d = bq_graph_dataset
    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(tiny.start, tiny.end, k, k))
    _assert_equal(Question.Q1, mysql, bq, c)
    # Só o comprimento do anel plantado (6 no seed 7) tem anel garantido; nos outros k o
    # `tiny` pode ter ou não anel ao acaso (no seed 7: um de 4, nenhum de 3 ou 5), então
    # ali a igualdade vale sem exigir tamanho. Os anéis não vazios provam a consulta; os
    # vazios provam que o GQL não inventa anel onde o SQL não acha. k = 2 fica abaixo do
    # mínimo da regra, mas o benchmark mede de 2 a 6.
    if k == tiny.ring_length:
        assert c.size >= 1


def test_q1_nonempty_on_tiny(bq_graph_dataset: BqGraphDataset, tiny: Tiny) -> None:
    params = _q1_params(tiny.start, tiny.end, 3, 6)
    mysql, bq, c = _run_both(bq_graph_dataset, Question.Q1, params)
    _assert_equal(Question.Q1, mysql, bq, c)
    assert c.size >= 1


# 2-4 são os do plano; 5 e 6 entram porque o anel plantado do `tiny` (seed 7) tem 6 contas,
# o único k com anel garantido (no seed 7 há também dois anéis de 4 ao acaso).
@pytest.mark.parametrize("k", [2, 3, 4, 5, 6])
def test_q2_equal(bq_graph_dataset: BqGraphDataset, tiny: Tiny, k: int) -> None:
    params = {"start": tiny.start, "end": tiny.end, "k": k, "seeds": tiny.q2_seeds, "sys": SYS}
    mysql, bq, c = _run_both(bq_graph_dataset, Question.Q2, params)
    _assert_equal(Question.Q2, mysql, bq, c)
    if k == tiny.ring_length:
        assert c.size >= 1  # a semente do caso `cycle` está no anel plantado


# 3 além dos 1-2 do plano: no `tiny` (quase bipartido) só com 3 saltos um caminho que não é o
# mais curto chega a um nó já visto (a -> x -> a -> x), o que prova o MIN da distância.
@pytest.mark.parametrize("hops", [1, 2, 3])
def test_q3_equal(bq_graph_dataset: BqGraphDataset, tiny: Tiny, hops: int) -> None:
    params = {"account_id": tiny.q3_account, "hops": hops, "sys": SYS}
    mysql, bq, c = _run_both(bq_graph_dataset, Question.Q3, params)
    _assert_equal(Question.Q3, mysql, bq, c)
    distances = {r["distance"] for r in mysql.rows}
    assert distances == set(range(hops + 1))  # a própria conta e vizinhos em cada salto


def test_q4_equal(bq_graph_dataset: BqGraphDataset, tiny: Tiny) -> None:
    params = {"account_id": tiny.q4_account, "depth": 4, "sys": SYS}
    mysql, bq, c = _run_both(bq_graph_dataset, Question.Q4, params)
    _assert_equal(Question.Q4, mysql, bq, c)
    assert c.size >= 3  # a conta e pelo menos 2 que compartilham com ela (SHARED_SIZE >= 3)


def test_nonexistent_account_equal(bq_graph_dataset: BqGraphDataset) -> None:
    """Conta que não existe: as duas bases devolvem nada (nem a distância 0)."""
    cases: list[tuple[Question, dict[str, Any]]] = [
        (Question.Q3, {"account_id": 999_999_999, "hops": 2, "sys": SYS}),
        (Question.Q4, {"account_id": 999_999_999, "depth": 4, "sys": SYS}),
    ]
    for question, params in cases:
        mysql, bq, c = _run_both(bq_graph_dataset, question, params)
        _assert_equal(question, mysql, bq, c)
        assert mysql.rows == [] and bq.rows == []


def test_window_boundary_equal(bq_graph_dataset: BqGraphDataset, tiny: Tiny) -> None:
    """Fechamento exatamente em `start` entra; exatamente em `end` não entra, nas duas bases."""
    d = bq_graph_dataset
    full, _, _ = _run_both(d, Question.Q1, _q1_params(tiny.start, tiny.end, 3, 6))
    closed_at = min(r["closed_at"] for r in full.rows)
    ring = normalize(Question.Q1, [r for r in full.rows if r["closed_at"] == closed_at])

    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(closed_at, tiny.end, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, c)
    assert ring <= normalize(Question.Q1, bq.rows)

    mysql, bq, c = _run_both(d, Question.Q1, _q1_params(tiny.start, closed_at, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, c)
    assert not ring & normalize(Question.Q1, bq.rows)


def test_gql_refused_by_byte_cap(bq_graph_dataset: BqGraphDataset, tiny: Tiny) -> None:
    d = bq_graph_dataset
    capped = GraphBigQuery(d.client, d.dataset, max_bytes_billed=1)
    params = {"start": tiny.start, "end": tiny.end, "k": 3, "seeds": [2, 3], "sys": SYS}
    gql = load_query(Question.Q2, Engine.BIGQUERY)
    result = capped.run(render(gql, params), params)
    assert result.error == "bytes_limit"


@dataclass(frozen=True)
class Handmade:
    """Casos montados à mão, gravados nas duas bases (MySQL e re-sync), isolados do `tiny`."""

    w0: datetime  # janela que contém só as transferências montadas à mão
    w1: datetime
    rejected_ring: tuple[int, int, int]  # a -> b -> c -> a, a volta rejected
    system_ring: tuple[int, int]  # x -> sistema -> y -> x
    control_ring: tuple[int, int, int]  # f -> g -> h -> f, posted
    control_transfers: tuple[int, int, int]
    back_and_forth: tuple[int, int]  # u <-> v
    chain: dict[str, int]  # Q4: dispositivo/identificador; ver test_q4_link_rules_equal
    double_id: dict[str, int]  # Q4: C~X~C'; ver test_q4_two_identifier_links_in_a_row


@pytest.fixture(scope="module")
def handmade(bq_graph_dataset: BqGraphDataset, tiny: Tiny) -> Handmade:
    d = bq_graph_dataset
    at = tiny.start - timedelta(days=30)
    hop = timedelta(hours=1)
    with d.engine.begin() as conn:
        a, b, c, x, y, f, g, h, u, v = (rf.account(conn) for _ in range(10))
        rf.transfer(conn, u, v, at)
        rf.transfer(conn, v, u, at + hop)
        rf.transfer(conn, a, b, at)
        rf.transfer(conn, b, c, at + hop)
        rf.transfer(conn, c, a, at + 2 * hop, status="rejected")
        rf.transfer(conn, x, SYS, at + 3 * hop)
        rf.transfer(conn, SYS, y, at + 4 * hop)
        rf.transfer(conn, y, x, at + 5 * hop)
        control = (
            rf.transfer(conn, f, g, at + 6 * hop),
            rf.transfer(conn, g, h, at + 7 * hop),
            rf.transfer(conn, h, f, at + 8 * hop),
        )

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

        cc, cx, cc2 = rf.customer(conn), rf.customer(conn), rf.customer(conn)
        d0, d0b = rf.account(conn, cc, balance=0), rf.account(conn, cc, balance=0)
        d1, d2 = rf.account(conn, cx, balance=0), rf.account(conn, cc2, balance=0)
        phone2, email = uuid4().bytes * 2, uuid4().bytes * 2
        rf.identifier(conn, cc, "phone", phone2, at)
        rf.identifier(conn, cx, "phone", phone2, at)
        rf.identifier(conn, cx, "email", email, at)
        rf.identifier(conn, cc2, "email", email, at)
    settings = Settings()
    warehouse = BigQueryWarehouse(
        d.client, d.dataset, settings.bq_location, settings.bq_max_bytes_billed
    )
    synced = ("customers", "accounts", "devices", "account_devices", "customer_identifiers")
    for name in (*synced, "transfers"):
        sync_table(d.engine, warehouse, TABLES[name], lag=timedelta(0), quiet_db=True)
    return Handmade(
        w0=at - hop,
        w1=at + timedelta(days=1),
        rejected_ring=(a, b, c),
        system_ring=(x, y),
        control_ring=(f, g, h),
        control_transfers=control,
        back_and_forth=(u, v),
        chain={"a1": a1, "a1b": a1b, "a2": a2, "a3": a3, "a4": a4, "a5": a5, "a6": a6},
        double_id={"a0": d0, "a0b": d0b, "a1": d1, "a2": d2},
    )


def test_system_account_and_rejected_never_form_ring(
    bq_graph_dataset: BqGraphDataset, handmade: Handmade
) -> None:
    """Anel com transferência rejected e anel pela conta de sistema não contam (Q1 e Q2),
    nas duas bases; um anel posted ao lado, na mesma janela, prova que a janela não é vazia."""
    d, m = bq_graph_dataset, handmade
    mysql, bq, cmp = _run_both(d, Question.Q1, _q1_params(m.w0, m.w1, 3, 6))
    _assert_equal(Question.Q1, mysql, bq, cmp)
    assert normalize(Question.Q1, bq.rows) == {m.control_transfers}

    f, g, h = m.control_ring
    seeds = [*m.rejected_ring, *m.system_ring, f]
    params = {"start": m.w0, "end": m.w1, "k": 3, "seeds": seeds, "sys": SYS}
    mysql, bq, cmp = _run_both(d, Question.Q2, params)
    _assert_equal(Question.Q2, mysql, bq, cmp)
    # contas novas em ordem crescente: f é a menor, então o anel normalizado começa por ela
    assert normalize(Question.Q2, bq.rows) == {(f, g, h)}

    u, v = m.back_and_forth
    for k, expected in ((2, {(u, v)}), (4, set())):  # u -> v -> u -> v -> u não é simples
        params = {"start": m.w0, "end": m.w1, "k": k, "seeds": [u], "sys": SYS}
        mysql, bq, cmp = _run_both(d, Question.Q2, params)
        _assert_equal(Question.Q2, mysql, bq, cmp)
        assert normalize(Question.Q2, bq.rows) == expected


def test_q4_link_rules_equal(bq_graph_dataset: BqGraphDataset, handmade: Handmade) -> None:
    """Duas contas do mesmo cliente não se ligam sem parceiro; a cadeia conta ligações, não
    arestas (a6 está a 5 ligações e 11 arestas, dentro do limite de 12, e fica de fora)."""
    n = handmade.chain
    params = {"account_id": n["a1"], "depth": 4, "sys": SYS}
    mysql, bq, cmp = _run_both(bq_graph_dataset, Question.Q4, params)
    _assert_equal(Question.Q4, mysql, bq, cmp)
    assert normalize(Question.Q4, bq.rows) == {n["a1"], n["a2"], n["a3"], n["a4"], n["a5"]}


def test_q4_two_identifier_links_in_a_row(
    bq_graph_dataset: BqGraphDataset, handmade: Handmade
) -> None:
    """C~X por telefone, X~C' por e-mail, C e C' não compartilham. O único caminho no grafo
    repete X e a aresta Owns X-A1 (A0 C X A1 X C' A2): A2 só com depth 2. A outra conta de C
    (A0b) volta por X também com 2 ligações (A0 C X A1 X C A0b)."""
    n = handmade.double_id
    expected = {1: {n["a0"], n["a1"]}, 2: {n["a0"], n["a0b"], n["a1"], n["a2"]}}
    for depth, reached in expected.items():
        params = {"account_id": n["a0"], "depth": depth, "sys": SYS}
        mysql, bq, cmp = _run_both(bq_graph_dataset, Question.Q4, params)
        _assert_equal(Question.Q4, mysql, bq, cmp)
        assert normalize(Question.Q4, bq.rows) == reached
