import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from nexus.api.app import create_app
from nexus.risk.catalog import CATALOG
from tests.integration import risk_factories as f
from tests.integration.risk_factories import T

pytestmark = pytest.mark.integration


@pytest.fixture
def client(clean_db: Engine) -> TestClient:
    return TestClient(create_app(clean_db))


def test_stats_counts(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        f.transfer(c, a, b, T)
        f.alerts(c, "circular_transfer", [a])
    # 3 transferências: dois depósitos da conta system e a de a para b
    assert client.get("/stats").json() == {"customer_accounts": 2, "transfers": 3, "alerts": 1}


def test_rules_list_alert_counts_unit_and_metrics(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        f.ground_truth_case(c, "cycle", {x: "member" for x in ring})
        f.alerts(c, "circular_transfer", ring[:2])
    rules = {r["code"]: r for r in client.get("/rules").json()}
    assert list(rules) == [s.code for s in CATALOG]
    cyc = rules["circular_transfer"]
    assert (cyc["alerts"], cyc["unit"], cyc["precision"]) == (2, "account", 1.0)
    assert cyc["recall"] == pytest.approx(2 / 3)
    assert rules["shared_identifier"]["unit"] == "customer"


def test_rules_without_ground_truth_have_null_metrics(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        f.alerts(c, "circular_transfer", [f.account(c)])
    cyc = next(r for r in client.get("/rules").json() if r["code"] == "circular_transfer")
    assert (cyc["alerts"], cyc["precision"], cyc["recall"]) == (1, None, None)
