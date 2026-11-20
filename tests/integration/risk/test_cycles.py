import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine, text

from nexus.risk.catalog import CATALOG, sync_catalog
from nexus.risk.model import Hit, Period
from nexus.risk.persist import persist_hits
from nexus.risk.rules.cycles import circular_transfer
from tests.integration import risk_factories as f

pytestmark = pytest.mark.integration

DAY = datetime(2026, 1, 3)
PERIOD = Period(DAY, DAY + timedelta(days=1))
T0 = DAY + timedelta(hours=1)
PARAMS = next(r.params for r in CATALOG if r.code == "circular_transfer")


def _detect(engine: Engine, period: Period = PERIOD) -> list[Hit]:
    with engine.connect() as c:
        return circular_transfer(c, PARAMS, period)


def _ring(
    engine: Engine, n: int, times: list[datetime] | None = None
) -> tuple[list[int], list[int]]:
    """Anel a0 → a1 → ... → a(n-1) → a0, uma transferência por hora a partir de T0."""
    times = times or [T0 + timedelta(hours=i) for i in range(n)]
    with engine.begin() as c:
        accounts = [f.account(c) for _ in range(n)]
        transfers = [
            f.transfer(c, accounts[i], accounts[(i + 1) % n], times[i], amount=1_000_00 - i)
            for i in range(n)
        ]
    return accounts, transfers


@pytest.mark.parametrize("n", [3, 6])
def test_ring_of_3_and_of_6_detected(clean_db: Engine, n: int) -> None:
    accounts, transfers = _ring(clean_db, n)
    hits = _detect(clean_db)
    assert {h.account_id for h in hits} == set(accounts)
    closing_at = T0 + timedelta(hours=n - 1)
    assert {h.trigger_at for h in hits} == {closing_at}
    [path] = {
        tuple(e.details["accounts"])
        for h in hits
        for e in h.evidence
        if e.type == "path" and e.details
    }
    assert set(path) == set(accounts) and len(path) == n
    # o caminho é uma rotação do anel e as transferências seguem a mesma ordem
    hit = next(h for h in hits if h.account_id == accounts[0])
    [ev] = [e for e in hit.evidence if e.type == "path"]
    assert ev.details is not None
    assert ev.details["accounts"] == accounts
    assert ev.details["transfers"] == transfers
    assert {h.severity for h in hits} == ({"low"} if n == 3 else {"high"})


def test_ring_of_7_not_detected(clean_db: Engine) -> None:
    _ring(clean_db, 7)
    assert _detect(clean_db) == []


def test_out_of_order_ring_not_detected(clean_db: Engine) -> None:
    _ring(clean_db, 3, [T0 + timedelta(hours=1), T0, T0 + timedelta(hours=2)])
    assert _detect(clean_db) == []


def test_ring_longer_than_72h_not_detected(clean_db: Engine) -> None:
    start = DAY + timedelta(hours=20) - timedelta(hours=73)
    _ring(clean_db, 3, [start, start + timedelta(hours=1), start + timedelta(hours=73)])
    assert _detect(clean_db) == []


def test_two_account_ping_pong_not_a_ring(clean_db: Engine) -> None:
    _ring(clean_db, 2)
    assert _detect(clean_db) == []


def test_ring_closing_inside_period_with_start_before(clean_db: Engine) -> None:
    start = DAY - timedelta(hours=30)
    accounts, _ = _ring(clean_db, 3, [start, start + timedelta(hours=10), DAY + timedelta(hours=2)])
    assert {h.account_id for h in _detect(clean_db)} == set(accounts)


def test_ring_closing_after_period_is_ignored(clean_db: Engine) -> None:
    _ring(clean_db, 3, [T0, T0 + timedelta(hours=1), DAY + timedelta(days=1, hours=1)])
    assert _detect(clean_db) == []


def test_rejected_transfer_breaks_the_ring(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b, d = f.account(c), f.account(c), f.account(c)
        f.transfer(c, a, b, T0)
        f.transfer(c, b, d, T0 + timedelta(hours=1), status="rejected")
        f.transfer(c, d, a, T0 + timedelta(hours=2))
    assert _detect(clean_db) == []


def test_dense_graph_terminates_and_dedupes(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        accounts = [f.account(c) for _ in range(8)]
        minute = 0
        for _ in range(2):
            for src in accounts:
                for dst in accounts:
                    if src != dst:
                        f.transfer(c, src, dst, T0 + timedelta(minutes=minute), amount=1_00)
                        minute += 1
    started = time.perf_counter()
    hits = _detect(clean_db)
    assert time.perf_counter() - started < 30
    assert {h.account_id for h in hits} == set(accounts)
    with clean_db.begin() as c:
        rule_id = sync_catalog(c)["circular_transfer"]
        persist_hits(c, rule_id, hits)
    with clean_db.connect() as c:
        per_account = c.execute(
            text("SELECT account_id, COUNT(*) FROM risk_alerts GROUP BY account_id")
        ).all()
    assert len(per_account) == 8
    assert {n for _, n in per_account} == {1}
