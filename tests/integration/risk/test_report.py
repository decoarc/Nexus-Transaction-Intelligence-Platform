from datetime import datetime

import pytest
from sqlalchemy import Connection, Engine, insert, text

from nexus.config import get_settings
from nexus.db import schema
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.risk.catalog import sync_catalog
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Hit
from nexus.risk.persist import persist_hits
from nexus.risk.report import (
    Metrics,
    build_report,
    cross_hits,
    family_false_positives,
    rule_metrics,
)
from tests.integration import risk_factories as f

pytestmark = pytest.mark.integration

T = datetime(2026, 1, 3, 10)


def _case(conn: Connection, case_type: str, members: dict[int, str]) -> None:
    case_id = conn.execute(
        insert(schema.ground_truth_cases).values(
            case_type=case_type,
            seed=1,
            window_start=T,
            window_end=T,
            description="caso de teste",
        )
    ).lastrowid
    conn.execute(
        insert(schema.ground_truth_case_accounts),
        [{"case_id": case_id, "account_id": a, "role": r} for a, r in members.items()],
    )


def _alert(conn: Connection, code: str, accounts: list[int]) -> None:
    rule_id = sync_catalog(conn)[code]
    persist_hits(conn, rule_id, [Hit(a, T, "low") for a in accounts])


def test_report_metrics_on_handmade_ground_truth(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        collector, other_collector = f.account(c), f.account(c)
        sources = [f.account(c) for _ in range(3)]
        innocent = [f.account(c) for _ in range(2)]
        _case(c, "smurfing", {collector: "collector"} | dict.fromkeys(sources, "source"))
        _case(c, "smurfing", {other_collector: "collector"})
        # alertados: 1 coletor certo, 1 fonte (papel errado) e 2 inocentes
        _alert(c, "destination_concentration", [collector, sources[0], *innocent])
    with clean_db.connect() as c:
        m = rule_metrics(c, "destination_concentration")
    assert m == Metrics(alerted=4, true_positives=1, relevant=2, precision=0.25, recall=0.5)


def test_identifier_rule_measured_per_customer(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        owner, other = f.customer(c), f.customer(c)
        a1, a2 = f.account(c, owner), f.account(c, owner)
        b = f.account(c, other)
        _case(c, "shared_identifier", {a1: "member"})
        _alert(c, "shared_identifier", [a1, a2, b])
    with clean_db.connect() as c:
        m = rule_metrics(c, "shared_identifier")
    assert m == Metrics(alerted=2, true_positives=1, relevant=1, precision=0.5, recall=1.0)


def _load_and_detect(engine: Engine) -> None:
    cfg = config_for("tiny", seed=1, pepper=get_settings().pii_pepper.get_secret_value())
    load_dataset(engine, cfg, reset=True)
    with engine.connect() as c:
        period = data_period(c)
    run_detection(engine, period)


def test_report_on_tiny_profile(clean_db: Engine) -> None:
    _load_and_detect(clean_db)
    report = build_report(clean_db)
    assert report == build_report(clean_db)
    for code in (
        "high_frequency",
        "destination_concentration",
        "circular_transfer",
        "shared_device",
        "shared_identifier",
    ):
        assert f"`{code}`" in report
    for heading in (
        "## Dados",
        "## Resultado",
        "## Sensibilidade",
        "## Acertos em outros cenários",
        "## Por que as regras erram",
        "## Limites desta medição",
    ):
        assert heading in report
    assert "uv run poe report" in report
    assert "Maior número de envios de uma conta em 1 h fora dos cenários" in report
    assert "Maior número de origens distintas para uma conta em 24 h fora dos cenários" in report
    assert "sinais para investigação" in report
    assert "@" not in report and "+55" not in report  # nada de PII


def test_sweep_does_not_write_alerts(clean_db: Engine) -> None:
    _load_and_detect(clean_db)
    with clean_db.connect() as c:
        before = c.scalar(text("SELECT COUNT(*) FROM risk_alerts"))
    build_report(clean_db)
    with clean_db.connect() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM risk_alerts")) == before


def test_family_false_positives_use_the_rule_unit(clean_db: Engine) -> None:
    home = b"" * 32
    with clean_db.begin() as c:
        mom, kid = f.customer(c), f.customer(c)
        accounts = [f.account(c, mom), f.account(c, mom), f.account(c, kid)]
        f.identifier(c, mom, "address", home, T)
        f.identifier(c, kid, "address", home, T)
        _alert(c, "shared_identifier", accounts)
        _alert(c, "shared_device", accounts)
    with clean_db.connect() as c:
        assert family_false_positives(c, "shared_identifier") == 2  # clientes
        assert family_false_positives(c, "shared_device") == 3  # contas


def test_cross_hits_use_the_rule_unit(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        owner = f.customer(c)
        a1, a2 = f.account(c, owner), f.account(c, owner)
        _case(c, "cycle", {a1: "member", a2: "member"})
        _alert(c, "shared_identifier", [a1, a2])
    with clean_db.connect() as c:
        assert cross_hits(c, "shared_identifier") == {"cycle": 1}
