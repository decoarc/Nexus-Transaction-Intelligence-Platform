import pytest
from sqlalchemy import Engine, insert, text
from typer.testing import CliRunner

from nexus.cli import app
from nexus.config import get_settings
from nexus.db.schema import risk_rules
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.risk.catalog import sync_catalog
from nexus.risk.detect import RULES, STATE_RULES, data_period, run_detection
from nexus.risk.model import Period

pytestmark = pytest.mark.integration

CODES = {
    "high_frequency",
    "destination_concentration",
    "circular_transfer",
    "shared_device",
    "shared_identifier",
}


def _load_tiny(engine: Engine) -> Period:
    cfg = config_for("tiny", seed=1, pepper=get_settings().pii_pepper.get_secret_value())
    load_dataset(engine, cfg, reset=True)
    with engine.connect() as c:
        return data_period(c)


def _alert_keys(engine: Engine) -> set[tuple[str, int, object]]:
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT r.code, a.account_id, a.window_start FROM risk_alerts a"
                " JOIN risk_rules r ON r.id = a.rule_id"
            )
        ).all()
    return {(code, account_id, start) for code, account_id, start in rows}


def _alert_contents(engine: Engine) -> set[tuple[object, ...]]:
    """Chave, severidade e evidências de cada alerta (sem ids gerados pelo banco)."""
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT r.code, a.account_id, a.window_start, a.severity,"
                " e.evidence_type, e.ref_id, CAST(e.details AS CHAR)"
                " FROM risk_alerts a JOIN risk_rules r ON r.id = a.rule_id"
                " LEFT JOIN alert_evidence e ON e.alert_id = a.id"
            )
        ).all()
    return {tuple(r) for r in rows}


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.scalar(text(f"SELECT COUNT(*) FROM {table}")) or 0)


def test_rules_registry_matches_catalog() -> None:
    assert set(RULES) == CODES


def test_detect_on_tiny_profile_alerts_planted_cases(clean_db: Engine) -> None:
    period = _load_tiny(clean_db)
    report = run_detection(clean_db, period)
    assert set(report.new_alerts) == CODES
    assert all(n >= 1 for n in report.new_alerts.values()), report.new_alerts
    with clean_db.connect() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM risk_alerts WHERE account_id = 1")) == 0


def test_detect_twice_is_idempotent(clean_db: Engine) -> None:
    period = _load_tiny(clean_db)
    run_detection(clean_db, period)
    alerts, evidence = _count(clean_db, "risk_alerts"), _count(clean_db, "alert_evidence")
    again = run_detection(clean_db, period)
    assert set(again.new_alerts.values()) == {0}
    assert (_count(clean_db, "risk_alerts"), _count(clean_db, "alert_evidence")) == (
        alerts,
        evidence,
    )


def test_sliced_runs_equal_full_run(clean_db: Engine) -> None:
    period = _load_tiny(clean_db)
    run_detection(clean_db, period)
    full = _alert_contents(clean_db)
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM alert_evidence"))
        c.execute(text("DELETE FROM risk_alerts"))
    middle = period.start + (period.end - period.start) / 2
    run_detection(clean_db, Period(period.start, middle))
    run_detection(clean_db, Period(middle, period.end))
    assert _alert_contents(clean_db) == full


def test_detect_only_selected_rules(clean_db: Engine) -> None:
    period = _load_tiny(clean_db)
    report = run_detection(clean_db, period, codes=["shared_device"])
    assert set(report.new_alerts) == {"shared_device"}
    assert {code for code, _, _ in _alert_keys(clean_db)} == {"shared_device"}


def test_unknown_rule_is_rejected(clean_db: Engine) -> None:
    with pytest.raises(ValueError, match="nao_existe"):
        run_detection(clean_db, _load_tiny(clean_db), codes=["nao_existe"])


def test_empty_period_writes_nothing(clean_db: Engine) -> None:
    period = _load_tiny(clean_db)
    report = run_detection(clean_db, Period(period.start, period.start))
    assert set(report.new_alerts.values()) == {0}
    assert _count(clean_db, "risk_alerts") == 0


def test_data_period_on_empty_database(clean_db: Engine) -> None:
    with clean_db.connect() as c:
        assert data_period(c).is_empty


def _cli(mysql_url: str, monkeypatch: pytest.MonkeyPatch, *args: str):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    try:
        return CliRunner().invoke(app, ["detect", *args])
    finally:
        get_settings.cache_clear()


def test_cli_detect_prints_and_exits_zero(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_tiny(clean_db)
    result = _cli(mysql_url, monkeypatch)
    assert result.exit_code == 0, result.output
    for code in CODES:
        assert code in result.output


def test_cli_detect_inverted_period_and_unknown_rule(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    inverted = _cli(mysql_url, monkeypatch, "--from", "2026-01-05", "--to", "2026-01-01")
    unknown = _cli(mysql_url, monkeypatch, "--rule", "nao_existe")
    bad_date = _cli(mysql_url, monkeypatch, "--from", "ontem")
    for result in (inverted, unknown, bad_date):
        assert result.exit_code == 1, result.output
        assert "erro:" in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, ValueError)


def test_sync_catalog_does_not_lock_in_steady_state(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        sync_catalog(c)
    holder = clean_db.connect().execution_options(isolation_level="READ COMMITTED")
    tx = holder.begin()
    try:
        sync_catalog(holder)  # transação aberta, sem commit
        with clean_db.connect() as other:
            other = other.execution_options(isolation_level="READ COMMITTED")
            with other.begin():
                other.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
                assert set(sync_catalog(other)) == CODES  # sem 1205
            other.execute(text("SET SESSION innodb_lock_wait_timeout = 50"))
    finally:
        tx.rollback()
        holder.close()


def test_sync_catalog_still_deactivates_old_versions(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        c.execute(
            insert(risk_rules).values(
                code="high_frequency", version=0, description="antiga", params={}, is_active=1
            )
        )
        sync_catalog(c)
        active = c.execute(
            text(
                "SELECT code, version FROM risk_rules"
                " WHERE code = 'high_frequency' AND is_active = 1"
            )
        ).all()
    assert {tuple(r) for r in active} == {("high_frequency", 1)}


def test_state_rules_are_the_sharing_rules() -> None:
    assert {"shared_device", "shared_identifier"} == STATE_RULES
    assert set(RULES) >= STATE_RULES
