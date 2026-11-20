from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine, text

from nexus.risk.catalog import CATALOG, sync_catalog
from nexus.risk.model import Evidence, Hit, RuleSpec
from nexus.risk.persist import persist_hits
from tests.integration import risk_factories as f

pytestmark = pytest.mark.integration

T = datetime(2026, 1, 3, 10, 0)


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.scalar(text(f"SELECT COUNT(*) FROM {table}")) or 0)


def test_catalog_has_the_five_rules_with_default_params() -> None:
    by_code = {r.code: r for r in CATALOG}
    assert set(by_code) == {
        "high_frequency",
        "destination_concentration",
        "circular_transfer",
        "shared_device",
        "shared_identifier",
    }
    assert by_code["high_frequency"].params == {"min_count": 20, "window_minutes": 60}
    assert by_code["destination_concentration"].params == {"min_sources": 8, "window_hours": 24}
    assert by_code["circular_transfer"].params == {
        "min_length": 3,
        "max_length": 6,
        "max_hours": 72,
    }
    assert by_code["shared_device"].params == {"min_customers": 3}
    assert by_code["shared_identifier"].params == {"min_customers": 3}
    assert {r.version for r in CATALOG} == {1}


def test_sync_catalog_inserts_once(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        first = sync_catalog(c)
    with clean_db.begin() as c:
        second = sync_catalog(c)
    assert first == second
    assert set(first) == {r.code for r in CATALOG}
    assert _count(clean_db, "risk_rules") == 5


def test_new_version_deactivates_previous(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        v1 = sync_catalog(c)
    v2_spec = RuleSpec("high_frequency", 2, "v2", {"min_count": 25, "window_minutes": 60})
    catalog = (*(r for r in CATALOG if r.code != "high_frequency"), v2_spec)
    with clean_db.begin() as c:
        v2 = sync_catalog(c, catalog)
    assert v2["high_frequency"] != v1["high_frequency"]
    assert v2["shared_device"] == v1["shared_device"]
    with clean_db.connect() as c:
        rows: dict[int, int] = dict(
            c.execute(
                text("SELECT version, is_active FROM risk_rules WHERE code = 'high_frequency'")
            ).all()
        )
    assert rows == {1: 0, 2: 1}


def _rule_id(engine: Engine) -> int:
    with engine.begin() as c:
        return sync_catalog(c)["high_frequency"]


def _hit(account_id: int, at: datetime, transfer_id: int | None = None) -> Hit:
    return Hit(
        account_id=account_id,
        trigger_at=at,
        severity="medium",
        evidence=(Evidence("transfer", transfer_id),) if transfer_id else (),
        details={"count": 21},
    )


def test_persist_is_idempotent(clean_db: Engine) -> None:
    rule_id = _rule_id(clean_db)
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        t1 = f.transfer(c, a, b, T)
    hits = [_hit(a, T, t1), _hit(b, T, t1)]
    with clean_db.begin() as c:
        assert persist_hits(c, rule_id, hits) == 2
    evidence = _count(clean_db, "alert_evidence")
    with clean_db.begin() as c:
        assert persist_hits(c, rule_id, hits) == 0
    assert _count(clean_db, "risk_alerts") == 2
    assert _count(clean_db, "alert_evidence") == evidence == 4  # resumo + transferência, por alerta


def test_same_account_same_day_collapses(clean_db: Engine) -> None:
    rule_id = _rule_id(clean_db)
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        early = f.transfer(c, a, b, T)
        late = f.transfer(c, a, b, T + timedelta(hours=5))
    with clean_db.begin() as c:
        new = persist_hits(c, rule_id, [_hit(a, T + timedelta(hours=5), late), _hit(a, T, early)])
    assert new == 1
    with clean_db.connect() as c:
        start, end = c.execute(text("SELECT window_start, window_end FROM risk_alerts")).one()
        ref = c.scalar(text("SELECT ref_id FROM alert_evidence WHERE evidence_type = 'transfer'"))
    assert (start, end) == (datetime(2026, 1, 3), datetime(2026, 1, 4))
    assert ref == early


def test_different_days_are_different_alerts(clean_db: Engine) -> None:
    rule_id = _rule_id(clean_db)
    with clean_db.begin() as c:
        a = f.account(c)
    with clean_db.begin() as c:
        assert persist_hits(c, rule_id, [_hit(a, T), _hit(a, T + timedelta(days=1))]) == 2


def test_alert_severity_and_details_are_stored(clean_db: Engine) -> None:
    rule_id = _rule_id(clean_db)
    with clean_db.begin() as c:
        a = f.account(c)
    with clean_db.begin() as c:
        persist_hits(c, rule_id, [_hit(a, T)])
    with clean_db.connect() as c:
        severity, status = c.execute(text("SELECT severity, status FROM risk_alerts")).one()
        kinds = c.scalars(text("SELECT evidence_type FROM alert_evidence")).all()
    assert (severity, status) == ("medium", "open")
    assert kinds == ["account"]  # o resumo do hit vira uma evidência 'account' com details


def test_persist_empty_hits_returns_zero(clean_db: Engine) -> None:
    rule_id = _rule_id(clean_db)
    with clean_db.begin() as c:
        assert persist_hits(c, rule_id, []) == 0
    assert _count(clean_db, "risk_alerts") == 0
