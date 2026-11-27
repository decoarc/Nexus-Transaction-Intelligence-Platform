"""Q2 em SQL (anel estrutural) sobre grafos montados à mão."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine

from nexus.graph.model import Engine as GraphEngine
from nexus.graph.model import Question
from nexus.graph.mysql import run_mysql
from nexus.graph.queries import load_query
from tests.integration import risk_factories as rf
from tests.integration.factories import SYSTEM_ACCOUNT_ID

pytestmark = pytest.mark.integration

W0 = datetime(2025, 3, 1)
W1 = datetime(2025, 4, 1)
MID = datetime(2025, 3, 10)


def _q2(
    engine: Engine, seeds: list[int], k: int, start: datetime = W0, end: datetime = W1
) -> set[str]:
    result = run_mysql(
        engine,
        load_query(Question.Q2, GraphEngine.MYSQL).text,
        {"seeds": seeds, "k": k, "start": start, "end": end, "sys": SYSTEM_ACCOUNT_ID},
    )
    assert result.ok, result.error
    return {str(r["accounts"]) for r in result.rows}


def _accounts(engine: Engine, n: int) -> list[int]:
    with engine.begin() as c:
        return [rf.account(c) for _ in range(n)]


def _ring(engine: Engine, ids: list[int], times: list[datetime] | None = None) -> None:
    with engine.begin() as c:
        for i, src in enumerate(ids):
            at = times[i] if times else MID + timedelta(hours=i)
            rf.transfer(c, src, ids[(i + 1) % len(ids)], at)


def test_ring_of_3_found_only_at_k3(clean_db: Engine) -> None:
    a, b, c = _accounts(clean_db, 3)
    _ring(clean_db, [a, b, c])
    assert _q2(clean_db, [a], 3) == {f",{a},{b},{c},"}
    assert _q2(clean_db, [a], 4) == set()
    assert _q2(clean_db, [a], 2) == set()


def test_ring_of_6_found(clean_db: Engine) -> None:
    ids = _accounts(clean_db, 6)
    _ring(clean_db, ids)
    assert _q2(clean_db, [ids[0]], 6) == {"," + ",".join(map(str, ids)) + ","}


def test_time_order_ignored(clean_db: Engine) -> None:
    a, b, c = _accounts(clean_db, 3)
    _ring(clean_db, [a, b, c], [MID + timedelta(hours=5), MID + timedelta(hours=2), MID])
    assert _q2(clean_db, [a], 3) == {f",{a},{b},{c},"}


def test_repeated_account_not_a_simple_ring(clean_db: Engine) -> None:
    a, b, c = _accounts(clean_db, 3)
    with clean_db.begin() as conn:
        for src, dst in ((a, b), (b, a), (a, c), (c, a)):
            rf.transfer(conn, src, dst, MID)
    assert _q2(clean_db, [a], 4) == set()
    assert _q2(clean_db, [a], 2) == {f",{a},{b},", f",{a},{c},"}


def test_rejected_edge_breaks_ring(clean_db: Engine) -> None:
    a, b, c = _accounts(clean_db, 3)
    with clean_db.begin() as conn:
        rf.transfer(conn, a, b, MID)
        rf.transfer(conn, b, c, MID)
        rf.transfer(conn, c, a, MID, status="rejected")
    assert _q2(clean_db, [a], 3) == set()


def test_system_account_breaks_ring(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2)
    with clean_db.begin() as conn:
        rf.transfer(conn, a, SYSTEM_ACCOUNT_ID, MID)
        rf.transfer(conn, SYSTEM_ACCOUNT_ID, b, MID)
        rf.transfer(conn, b, a, MID)
    assert _q2(clean_db, [a], 3) == set()


def test_window_edges(clean_db: Engine) -> None:
    a, b, c, d = _accounts(clean_db, 4)
    with clean_db.begin() as conn:  # a↔b só em `end`; c↔d só em `start`
        rf.transfer(conn, a, b, W1)
        rf.transfer(conn, b, a, W1)
        rf.transfer(conn, c, d, W0)
        rf.transfer(conn, d, c, W0)
    assert _q2(clean_db, [a], 2) == set()
    assert _q2(clean_db, [c], 2) == {f",{c},{d},"}


def test_pair_straddling_window_is_included(clean_db: Engine) -> None:
    """Aproximação declarada: o par vale se last_at >= start e first_at < end, com a
    agregação sobre TODAS as transferências do par, não só as da janela."""
    a, b = _accounts(clean_db, 2)
    with clean_db.begin() as conn:
        rf.transfer(conn, a, b, W0 - timedelta(days=5))  # antes da janela
        rf.transfer(conn, a, b, W1 + timedelta(days=5))  # depois da janela
        rf.transfer(conn, b, a, MID)
    assert _q2(clean_db, [a], 2) == {f",{a},{b},"}


def test_k2_back_and_forth(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2)
    with clean_db.begin() as conn:
        rf.transfer(conn, a, b, MID)
        rf.transfer(conn, b, a, MID)
    assert _q2(clean_db, [a], 2) == {f",{a},{b},"}


def test_ring_through_two_seeds_appears_once_per_seed(clean_db: Engine) -> None:
    a, b, c = _accounts(clean_db, 3)
    _ring(clean_db, [a, b, c])
    assert _q2(clean_db, [a, b], 3) == {f",{a},{b},{c},", f",{b},{c},{a},"}
