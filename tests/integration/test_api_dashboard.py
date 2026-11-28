import base64
import json
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update

from nexus.api.app import create_app
from nexus.db import schema
from nexus.risk.catalog import CATALOG
from nexus.risk.model import Evidence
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


def test_stats_alerts_count_only_active_rule_versions(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        f.alerts(c, "circular_transfer", [f.account(c)])
        f.alerts(c, "high_frequency", [f.account(c)])
        c.execute(
            update(schema.risk_rules)
            .where(schema.risk_rules.c.code == "circular_transfer")
            .values(is_active=0)
        )
    assert client.get("/stats").json()["alerts"] == 1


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


def test_alerts_keyset_with_tied_window_start(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        f.alerts(c, "high_frequency", [f.account(c) for _ in range(7)], at=T)
        f.alerts(c, "high_frequency", [f.account(c)], at=T + timedelta(days=1))
        inserted = {int(i) for i in c.scalars(select(schema.risk_alerts.c.id))}
    pages = all_pages(client, "/alerts", limit=3)
    assert [len(p) for p in pages] == [3, 3, 2]
    ids = [x["id"] for p in pages for x in p]
    assert len(ids) == len(set(ids)) and set(ids) == inserted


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


def test_alert_detail_ring_path_in_order(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        ts = [f.transfer(c, ring[i], ring[(i + 1) % 3], T + timedelta(hours=i)) for i in range(3)]
        alert_id = f.alert_with_evidence(
            c,
            "circular_transfer",
            ring[0],
            [Evidence("path", None, {"accounts": ring, "transfers": ts})],
            {"ring_length": 3},
        )
        uuids = [f.public_id(c, "accounts", a) for a in ring]
    body = client.get(f"/alerts/{alert_id}").json()
    path = next(e for e in body["evidence"] if e["type"] == "path")
    assert path["accounts"] == [str(u) for u in uuids]
    assert [t["source_account_id"] for t in path["transfers"]] == [str(u) for u in uuids]
    assert next(e for e in body["evidence"] if e["type"] == "account")["summary"] == {
        "ring_length": 3
    }
    assert body["rule_description"].startswith("Dinheiro que volta")


def test_alert_detail_device_and_identifier_have_no_hash_or_internal_id(
    client: TestClient, clean_db: Engine
) -> None:
    value_hash = b"\xab\xcd" * 16
    with clean_db.begin() as c:
        owner = f.customer(c)
        a, b = f.account(c, owner), f.account(c)
        device_id = f.device(c)
        fingerprint = c.scalar(
            select(schema.devices.c.fingerprint_hash).where(schema.devices.c.id == device_id)
        )
        assert fingerprint is not None
        ident_id = f.identifier(c, owner, "phone", value_hash, T)
        dev_alert = f.alert_with_evidence(
            c,
            "shared_device",
            a,
            [Evidence("device", device_id, {"other_accounts": [b], "group_customers": 2})],
            {"group_customers": 2},
        )
        ident_alert = f.alert_with_evidence(
            c,
            "shared_identifier",
            a,
            [
                Evidence(
                    "identifier",
                    ident_id,
                    {"other_accounts": [b], "group_customers": 2, "type": "phone"},
                )
            ],
            {"group_customers": 2},
        )
        other = f.public_id(c, "accounts", b)
    dev = client.get(f"/alerts/{dev_alert}")
    ident = client.get(f"/alerts/{ident_alert}")
    device = next(e for e in dev.json()["evidence"] if e["type"] == "device")
    assert device["device"] == f"device #{device_id} (android)"
    assert device["accounts"] == [str(other)]
    assert device["group_customers"] == 2
    identifier = next(e for e in ident.json()["evidence"] if e["type"] == "identifier")
    assert identifier["identifier_type"] == "phone"
    assert identifier["accounts"] == [str(other)]
    for r in (dev, ident):
        for secret in (fingerprint.hex(), value_hash.hex(), f'"{a}"', f'"{b}"'):
            assert secret not in r.text
        assert "value_hash" not in r.text
        assert "fingerprint" not in r.text


def test_alert_detail_skips_dangling_reference(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        real = f.transfer(c, a, b, T)
        alert_id = f.alert_with_evidence(
            c,
            "high_frequency",
            a,
            [Evidence("transfer", 999_999_999), Evidence("transfer", real)],
            {"count": 1},
        )
        real_public = f.public_id(c, "transfers", real)
    r = client.get(f"/alerts/{alert_id}")
    assert r.status_code == 200
    transfers = next(e for e in r.json()["evidence"] if e["type"] == "transfer")["transfers"]
    assert [t["id"] for t in transfers] == [str(real_public)]


def test_alert_detail_summary_only_known_keys_and_malformed_details(
    client: TestClient, clean_db: Engine
) -> None:
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        alert_id = f.alert_with_evidence(
            c,
            "high_frequency",
            a,
            [Evidence("path", None, {"accounts": [a, "x", None, [1], b], "transfers": "oops"})],
            {"count": 4, "sum_cents": 5_00, "account_id": 123, "other_id": 7},
        )
    r = client.get(f"/alerts/{alert_id}")
    assert r.status_code == 200
    summary = next(e for e in r.json()["evidence"] if e["type"] == "account")["summary"]
    assert summary == {"count": 4, "sum_cents": 5_00}
    assert len(next(e for e in r.json()["evidence"] if e["type"] == "path")["accounts"]) == 2
    assert client.get(f"/alerts/{alert_id}/graph").status_code == 200


def test_alert_detail_404(client: TestClient) -> None:
    assert client.get("/alerts/999999").status_code == 404


def test_ring_graph_highlights_ring_and_excludes_system(
    client: TestClient, clean_db: Engine
) -> None:
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        neighbor = f.account(c)
        hops = [
            f.transfer(c, ring[i], ring[(i + 1) % 3], T + timedelta(minutes=i)) for i in range(3)
        ]
        f.transfer(c, ring[0], neighbor, T + timedelta(minutes=5), amount=7_00)
        f.transfer(c, ring[0], neighbor, T + timedelta(minutes=6), amount=3_00)
        alert_id = f.alert_with_evidence(
            c,
            "circular_transfer",
            ring[0],
            [Evidence("path", None, {"accounts": ring, "transfers": hops})],
            {"length": 3},
        )
        ring_uuids = [f.public_id(c, "accounts", a) for a in ring]
        neighbor_uuid = f.public_id(c, "accounts", neighbor)
    g = client.get(f"/alerts/{alert_id}/graph").json()
    accounts = {n["id"] for n in g["nodes"] if n["type"] == "Account"}
    assert accounts == {f"a:{u}" for u in [*ring_uuids, neighbor_uuid]}
    hot = {
        (e["source"], e["target"])
        for e in g["edges"]
        if e["type"] == "Transfers" and e["highlight"]
    }
    assert hot == {(f"a:{ring_uuids[i]}", f"a:{ring_uuids[(i + 1) % 3]}") for i in range(3)}
    assert not next(n for n in g["nodes"] if n["id"] == f"a:{neighbor_uuid}")["highlight"]
    to_neighbor = next(e for e in g["edges"] if e["target"] == f"a:{neighbor_uuid}")
    assert (to_neighbor["count"], to_neighbor["sum_cents"], to_neighbor["highlight"]) == (
        2,
        10_00,
        False,
    )
    owners = [n for n in g["nodes"] if n["type"] == "Customer"]
    assert len(owners) == 3 and not any(n["highlight"] for n in owners)
    assert len([e for e in g["edges"] if e["type"] == "Owns"]) == 3
    assert g["truncated"] is False


def test_identifier_node_has_type_label_and_no_hash(client: TestClient, clean_db: Engine) -> None:
    value_hash = b"\xab\xcd" * 16
    with clean_db.begin() as c:
        owner_a, owner_b = f.customer(c), f.customer(c)
        a, b = f.account(c, owner_a), f.account(c, owner_b)
        ident = f.identifier(c, owner_a, "phone", value_hash, T)
        f.identifier(c, owner_b, "phone", value_hash, T)
        f.identifier(c, f.customer(c), "phone", value_hash, T)  # no grupo, mas fora da evidência
        alert_id = f.alert_with_evidence(
            c,
            "shared_identifier",
            a,
            [
                Evidence(
                    "identifier",
                    ident,
                    {"other_accounts": [b], "group_customers": 2, "type": "phone"},
                )
            ],
            {"group_customers": 2},
        )
    g = client.get(f"/alerts/{alert_id}/graph").json()
    nodes = [n for n in g["nodes"] if n["type"] == "Identifier"]
    assert [(n["label"], n["highlight"]) for n in nodes] == [("phone", True)]
    has = [e for e in g["edges"] if e["type"] == "HasIdentifier"]
    assert len(has) == 3 and sorted(e["highlight"] for e in has) == [False, True, True]
    assert value_hash.hex() not in json.dumps(g)


def test_graph_skips_dangling_evidence(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = f.account(c)
        alert_id = f.alert_with_evidence(
            c,
            "shared_device",
            a,
            [
                Evidence("transfer", 999_999_999),
                Evidence("device", 999_999_999, {"other_accounts": [999_999_999]}),
            ],
            {"group_customers": 2},
        )
    r = client.get(f"/alerts/{alert_id}/graph")
    assert r.status_code == 200
    assert [n["type"] for n in r.json()["nodes"]] == ["Account", "Customer"]


def test_device_graph_highlights_seed_device_uses(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b, outsider = f.account(c), f.account(c), f.account(c)
        dev = f.device(c)
        for acc in (a, b, outsider):
            f.link_device(c, acc, dev, T)
        alert_id = f.alert_with_evidence(
            c,
            "shared_device",
            a,
            [Evidence("device", dev, {"other_accounts": [b], "group_customers": 3})],
            {"group_customers": 3},
        )
        outsider_uuid = f.public_id(c, "accounts", outsider)
    g = client.get(f"/alerts/{alert_id}/graph").json()
    by_source = {e["source"]: e["highlight"] for e in g["edges"] if e["type"] == "Uses"}
    assert sorted(by_source.values()) == [False, True, True]
    assert by_source[f"a:{outsider_uuid}"] is False
    device_node = next(n for n in g["nodes"] if n["type"] == "Device")
    assert (device_node["label"], device_node["highlight"]) == (f"device #{dev}", True)


def test_big_device_group_truncates_at_150(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        members = [f.account(c, balance=0) for _ in range(200)]
        dev = f.device(c)
        for acc in members:
            f.link_device(c, acc, dev, T)
        seeds = members[:4]
        alert_id = f.alert_with_evidence(
            c,
            "shared_device",
            seeds[0],
            [Evidence("device", dev, {"other_accounts": seeds[1:], "group_customers": 200})],
            {"group_customers": 200},
        )
        seed_uuids = [f.public_id(c, "accounts", a) for a in seeds]
    g = client.get(f"/alerts/{alert_id}/graph").json()
    assert (len(g["nodes"]), g["truncated"], g["total_nodes"] > 150) == (150, True, True)
    assert {f"a:{u}" for u in seed_uuids} <= {n["id"] for n in g["nodes"]}


def test_alert_graph_404(client: TestClient) -> None:
    assert client.get("/alerts/999999/graph").status_code == 404


def test_page_and_static_assets_are_served(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "/static/vendor/cytoscape.min.js" in page.text
    for path in ("/static/app.js", "/static/app.css", "/static/vendor/cytoscape.min.js"):
        assert client.get(path).status_code == 200
