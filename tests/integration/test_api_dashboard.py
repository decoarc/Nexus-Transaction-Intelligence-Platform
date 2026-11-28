import base64
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select

from nexus.api.app import create_app
from nexus.db import schema
from nexus.risk.catalog import CATALOG
from tests.integration import risk_factories as f
from tests.integration.factories import all_pages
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


def test_alerts_paginate_newest_first_without_gaps(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        accs = [f.account(c) for _ in range(5)]
        for i, a in enumerate(accs):
            f.alerts(c, "high_frequency", [a], at=T + timedelta(days=i))
    pages = all_pages(client, "/alerts", limit=2)
    assert [len(p) for p in pages] == [2, 2, 1]
    starts = [x["window_start"] for p in pages for x in p]
    assert starts == sorted(starts, reverse=True)


def test_alerts_filters_and_label(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        f.ground_truth_case(c, "cycle", {a: "member"})
        f.alerts(c, "circular_transfer", [a])
        f.alerts(c, "shared_device", [b])
    items = client.get("/alerts", params={"rule": "circular_transfer"}).json()["items"]
    assert [i["rule"] for i in items] == ["circular_transfer"]
    assert items[0]["ground_truth"] == {"state": "hit", "case_type": "cycle", "role": "member"}
    assert client.get("/alerts", params={"status": "dismissed"}).json()["items"] == []
    later = (T + timedelta(days=1)).isoformat()
    assert client.get("/alerts", params={"window_from": later}).json()["items"] == []


def test_alerts_reject_bad_rule_and_foreign_cursor(client: TestClient) -> None:
    assert client.get("/alerts", params={"rule": "nope"}).status_code == 422
    foreign = base64.urlsafe_b64encode(b'{"k":"t","at":"2026-01-01T00:00:00","id":1}').decode()
    assert client.get("/alerts", params={"cursor": foreign}).status_code == 400


def test_alerts_expose_public_account_id(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = f.account(c)
        f.alerts(c, "shared_device", [a])
        public = UUID(
            bytes=c.scalar(select(schema.accounts.c.public_id).where(schema.accounts.c.id == a))
        )
    assert client.get("/alerts").json()["items"][0]["account_id"] == str(public)
