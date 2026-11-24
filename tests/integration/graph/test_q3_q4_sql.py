"""Q3 (vizinhança) e Q4 (componente por dispositivo/identificador) em SQL sobre grafos à mão."""

from datetime import datetime

import pytest
from sqlalchemy import Connection, Engine, select

from nexus.db import schema
from nexus.graph.model import Engine as GraphEngine
from nexus.graph.model import Question
from nexus.graph.mysql import run_mysql
from nexus.graph.queries import load_query
from tests.integration import risk_factories as rf
from tests.integration.factories import SYSTEM_ACCOUNT_ID

pytestmark = pytest.mark.integration

AT = datetime(2025, 3, 10)


def _q3(engine: Engine, account_id: int, hops: int) -> set[tuple[str, int, int]]:
    result = run_mysql(
        engine,
        load_query(Question.Q3, GraphEngine.MYSQL).text,
        {"account_id": account_id, "hops": hops, "sys": SYSTEM_ACCOUNT_ID},
    )
    assert result.ok, result.error
    rows = {(str(r["node_type"]), int(r["node_id"]), int(r["distance"])) for r in result.rows}
    assert len(rows) == len(result.rows), "um nó deve aparecer uma única vez"
    return rows


def _q4(engine: Engine, account_id: int, depth: int) -> list[int]:
    result = run_mysql(
        engine,
        load_query(Question.Q4, GraphEngine.MYSQL).text,
        {"account_id": account_id, "depth": depth, "sys": SYSTEM_ACCOUNT_ID},
    )
    assert result.ok, result.error
    return sorted(int(r["account_id"]) for r in result.rows)


def _owner(conn: Connection, account_id: int) -> int:
    return int(
        conn.execute(
            select(schema.accounts.c.customer_id).where(schema.accounts.c.id == account_id)
        ).scalar_one()
    )


def test_q3_one_hop(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        cust = rf.customer(c)
        a = rf.account(c, cust)
        b = rf.account(c)
        d = rf.device(c)
        rf.link_device(c, a, d, AT)
        rf.transfer(c, a, b, AT)
        b_owner = _owner(c, b)
    assert _q3(clean_db, a, 1) == {
        ("Account", a, 0),
        ("Customer", cust, 1),
        ("Device", d, 1),
        ("Account", b, 1),
    }
    # o dono de b está a 2 saltos (a -> b -> dono)
    assert ("Customer", b_owner, 2) in _q3(clean_db, a, 2)


def test_q3_transfer_walked_in_both_directions(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = rf.account(c)
        b = rf.account(c)
        rf.transfer(c, b, a, AT)  # b -> a; partindo de a alcança b
    assert ("Account", b, 1) in _q3(clean_db, a, 1)


def test_q3_two_hops_through_device(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = rf.account(c)
        e = rf.account(c)
        d = rf.device(c)
        rf.link_device(c, a, d, AT)
        rf.link_device(c, e, d, AT)
    result = _q3(clean_db, a, 2)
    assert ("Account", e, 2) in result
    assert ("Device", d, 1) in result
    assert ("Account", e, 2) not in _q3(clean_db, a, 1)


def test_q3_min_distance(clean_db: Engine) -> None:
    # b é alcançável a 1 salto (transferência) e a 2 (via dispositivo): fica só o 1
    with clean_db.begin() as c:
        a = rf.account(c)
        b = rf.account(c)
        d = rf.device(c)
        rf.link_device(c, a, d, AT)
        rf.link_device(c, b, d, AT)
        rf.transfer(c, a, b, AT)
    result = _q3(clean_db, a, 3)
    assert [r for r in result if r[:2] == ("Account", b)] == [("Account", b, 1)]


def test_q3_start_account_only_at_distance_zero(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = rf.account(c)
        b = rf.account(c)
        rf.transfer(c, a, b, AT)
        rf.transfer(c, b, a, AT)  # volta à partida
    result = _q3(clean_db, a, 3)
    assert [r for r in result if r[:2] == ("Account", a)] == [("Account", a, 0)]


def test_q3_ignores_rejected_and_system(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = rf.account(c)  # financiada pela conta de sistema (posted)
        b = rf.account(c)
        rf.transfer(c, a, b, AT, status="rejected")
    result = _q3(clean_db, a, 3)
    assert ("Account", b, 1) not in result
    assert not any(r[0] == "Account" and r[1] == SYSTEM_ACCOUNT_ID for r in result)


def test_q3_shared_identifier(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        c1 = rf.customer(c)
        c2 = rf.customer(c)
        a = rf.account(c, c1)
        b = rf.account(c, c2)
        rf.identifier(c, c1, "phone", b"\x01" * 32, AT)
        rf.identifier(c, c2, "phone", b"\x01" * 32, AT)
    result = _q3(clean_db, a, 3)
    assert ("Customer", c1, 1) in result
    assert ("Customer", c2, 2) in result
    assert ("Account", b, 3) in result
    assert ("Account", b, 3) not in _q3(clean_db, a, 2)


def test_q3_same_value_different_type_does_not_share(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        c1 = rf.customer(c)
        c2 = rf.customer(c)
        a = rf.account(c, c1)
        rf.identifier(c, c1, "phone", b"\x02" * 32, AT)
        rf.identifier(c, c2, "email", b"\x02" * 32, AT)
    assert not any(r[:2] == ("Customer", c2) for r in _q3(clean_db, a, 3))


def test_q4_device_chain(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b, e = rf.account(c), rf.account(c), rf.account(c)
        d1, d2 = rf.device(c), rf.device(c)
        rf.link_device(c, a, d1, AT)
        rf.link_device(c, b, d1, AT)
        rf.link_device(c, b, d2, AT)
        rf.link_device(c, e, d2, AT)
    assert _q4(clean_db, a, 1) == sorted([a, b])
    assert _q4(clean_db, a, 2) == sorted([a, b, e])


def test_q4_identifier_link_counts_once(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        c1, c2 = rf.customer(c), rf.customer(c)
        a, b = rf.account(c, c1), rf.account(c, c2)
        rf.identifier(c, c1, "email", b"\x03" * 32, AT)
        rf.identifier(c, c2, "email", b"\x03" * 32, AT)
    assert _q4(clean_db, a, 1) == sorted([a, b])
    assert _q4(clean_db, b, 1) == sorted([a, b])


def test_q4_transfers_do_not_link(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = rf.account(c), rf.account(c)
        rf.transfer(c, a, b, AT)
    assert _q4(clean_db, a, 4) == [a]


def test_q4_same_customer_accounts_not_linked(clean_db: Engine) -> None:
    # decisão do desenho: ligação só por dispositivo ou identificador compartilhado
    with clean_db.begin() as c:
        cust = rf.customer(c)
        a, _b = rf.account(c, cust), rf.account(c, cust)
    assert _q4(clean_db, a, 4) == [a]


def test_q4_same_customer_linked_when_sharing_device(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        cust = rf.customer(c)
        a, b = rf.account(c, cust), rf.account(c, cust)
        d = rf.device(c)
        rf.link_device(c, a, d, AT)
        rf.link_device(c, b, d, AT)
    assert _q4(clean_db, a, 1) == sorted([a, b])


def test_q4_depth_counts_links_not_edges(clean_db: Engine) -> None:
    # a -dispositivo- b (1 ligação), b -identificador- e (2a ligação)
    with clean_db.begin() as c:
        c2, c3 = rf.customer(c), rf.customer(c)
        a = rf.account(c)
        b = rf.account(c, c2)
        e = rf.account(c, c3)
        d = rf.device(c)
        rf.link_device(c, a, d, AT)
        rf.link_device(c, b, d, AT)
        rf.identifier(c, c2, "phone", b"\x04" * 32, AT)
        rf.identifier(c, c3, "phone", b"\x04" * 32, AT)
    assert _q4(clean_db, a, 1) == sorted([a, b])
    assert _q4(clean_db, a, 2) == sorted([a, b, e])


def test_q4_result_has_no_duplicates(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = rf.account(c), rf.account(c)
        d1, d2 = rf.device(c), rf.device(c)
        for d in (d1, d2):
            rf.link_device(c, a, d, AT)
            rf.link_device(c, b, d, AT)
    assert _q4(clean_db, a, 4) == sorted([a, b])


def test_nonexistent_account_returns_nothing(clean_db: Engine) -> None:
    """Como o MATCH do GQL: conta que não existe não aparece nem na distância 0."""
    assert _q3(clean_db, 999_999, 2) == set()
    assert _q4(clean_db, 999_999, 4) == []


def test_q4_two_identifier_links_in_a_row(clean_db: Engine) -> None:
    """C~X por telefone e X~C' por e-mail (C e C' não compartilham): A2 só com 2 ligações; a
    outra conta de C volta por X também com 2."""
    with clean_db.begin() as c:
        cc, cx, cc2 = rf.customer(c), rf.customer(c), rf.customer(c)
        a0, a0b = rf.account(c, cc), rf.account(c, cc)
        a1, a2 = rf.account(c, cx), rf.account(c, cc2)
        rf.identifier(c, cc, "phone", b"\x05" * 32, AT)
        rf.identifier(c, cx, "phone", b"\x05" * 32, AT)
        rf.identifier(c, cx, "email", b"\x06" * 32, AT)
        rf.identifier(c, cc2, "email", b"\x06" * 32, AT)
    assert _q4(clean_db, a0, 1) == [a0, a1]
    assert _q4(clean_db, a0, 2) == sorted([a0, a0b, a1, a2])
