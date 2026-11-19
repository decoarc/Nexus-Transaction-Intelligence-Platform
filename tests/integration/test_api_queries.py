import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from nexus.api.app import create_app
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer
from tests.integration.factories import AccountRef, funded_account, system_account_public_id

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


@pytest.fixture
def client(clean_db: Engine) -> TestClient:
    return TestClient(create_app(clean_db))


def _send(engine: Engine, src: AccountRef, dst: AccountRef, amount: int, at: datetime) -> str:
    out = post_transfer(
        engine,
        f"k-{src.id}-{dst.id}-{amount}-{at.timestamp()}",
        TransferRequest(
            source_account_id=src.public_id,
            destination_account_id=dst.public_id,
            amount_cents=amount,
        ),
        clock=lambda: at,
    )
    return str(out.body["id"])


def _all_pages(client: TestClient, url: str, **params: Any) -> list[list[dict[str, Any]]]:
    pages = []
    cursor = None
    while True:
        query = dict(params) | ({"cursor": cursor} if cursor else {})
        r = client.get(url, params=query)
        assert r.status_code == 200, r.text
        pages.append(r.json()["items"])
        cursor = r.json()["next_cursor"]
        if cursor is None:
            return pages


def test_entries_paginate_without_gaps_or_duplicates(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = funded_account(c, 100_00), funded_account(c, 0)
    ids = [_send(clean_db, a, b, 1_00 + i, T0 + timedelta(minutes=i)) for i in range(7)]

    pages = _all_pages(client, f"/accounts/{b.public_id}/entries", limit=3)

    assert [len(p) for p in pages] == [3, 3, 1]
    assert [e["transfer_id"] for p in pages for e in p] == list(reversed(ids))


def test_entries_have_signed_amount_and_counterparty(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = funded_account(c, 100_00), funded_account(c, 0)
    _send(clean_db, a, b, 25_00, T0)

    newest_out = client.get(f"/accounts/{a.public_id}/entries").json()["items"][0]
    [inn] = client.get(f"/accounts/{b.public_id}/entries").json()["items"]
    assert newest_out["amount_cents"] == -25_00
    assert newest_out["counterparty_account_id"] == str(b.public_id)
    assert inn["amount_cents"] == 25_00
    assert inn["counterparty_account_id"] == str(a.public_id)
    assert inn["created_at"].startswith("2026-11-19T12:00:00")


def test_transfers_filter_by_account_status_and_period(
    client: TestClient, clean_db: Engine
) -> None:
    with clean_db.begin() as c:
        a, b, other = funded_account(c, 10_00), funded_account(c, 10_00), funded_account(c, 10_00)
    out_ok = _send(clean_db, a, b, 5_00, T0)
    in_ok = _send(clean_db, b, a, 1_00, T0 + timedelta(hours=1))
    out_rej = _send(clean_db, a, b, 99_00, T0 + timedelta(hours=2))
    _send(clean_db, b, other, 1_00, T0 + timedelta(hours=3))

    def ids(**params: Any) -> list[str]:
        return [str(t["id"]) for p in _all_pages(client, "/transfers", **params) for t in p]

    # cada conta também recebeu um depósito inicial da conta system (em 2026-01-01)
    assert ids(account_id=a.public_id)[:3] == [out_rej, in_ok, out_ok]
    assert len(ids(account_id=a.public_id)) == 4
    assert ids(account_id=a.public_id, status="rejected") == [out_rej]
    assert ids(
        account_id=a.public_id,
        status="posted",
        created_from=(T0 - timedelta(minutes=1)).isoformat(),
    ) == [in_ok, out_ok]
    assert ids(
        account_id=a.public_id,
        created_from=(T0 + timedelta(minutes=30)).isoformat(),
        created_to=(T0 + timedelta(hours=2)).isoformat(),
    ) == [in_ok]
    assert len(ids()) == 4 + 3


def test_get_account_and_404(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = funded_account(c, 12_34)
        system = system_account_public_id(c)
    r = client.get(f"/accounts/{a.public_id}")
    assert r.status_code == 200
    data = r.json()
    assert data["id"] == str(a.public_id)
    assert data["balance_cents"] == 12_34
    assert data["status"] == "active"
    assert client.get("/accounts/00000000-0000-4000-8000-000000000000").status_code == 404
    assert client.get(f"/accounts/{system}").status_code == 404
    assert client.get(f"/accounts/{system}/entries").status_code == 404
    assert client.get("/transfers", params={"account_id": str(system)}).status_code == 404


def _b64(obj: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode()


def test_invalid_cursor_returns_400(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = funded_account(c, 100_00), funded_account(c, 0)
    for i in range(3):
        _send(clean_db, a, b, 1_00 + i, T0 + timedelta(minutes=i))
    entries = client.get(f"/accounts/{a.public_id}/entries", params={"limit": 1}).json()
    entries_cursor = entries["next_cursor"]
    assert entries_cursor
    bad = ["lixo!!", _b64({"k": "t"}), _b64([1, 2]), _b64({"k": "e", "id": "x"}), entries_cursor]
    for cursor in bad:
        r = client.get("/transfers", params={"cursor": cursor})
        assert r.status_code == 400, (cursor, r.text)
    r = client.get(f"/accounts/{a.public_id}/entries", params={"cursor": _b64({"k": "t"})})
    assert r.status_code == 400


def test_malformed_uuid_in_path_returns_422(client: TestClient) -> None:
    assert client.get("/accounts/nao-e-uuid").status_code == 422
    assert client.get("/accounts/nao-e-uuid/entries").status_code == 422
    assert client.get("/transfers", params={"account_id": "x"}).status_code == 422


def test_limit_bounds(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = funded_account(c, 1_00)
    for limit in (0, 201):
        assert client.get("/transfers", params={"limit": limit}).status_code == 422
        r = client.get(f"/accounts/{a.public_id}/entries", params={"limit": limit})
        assert r.status_code == 422
    assert client.get("/transfers", params={"limit": 200}).status_code == 200
    assert client.get("/transfers", params={"status": "pending"}).status_code == 422


def test_deeply_nested_or_huge_cursor_returns_400(client: TestClient, clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = funded_account(c, 1_00)
    nested = base64.urlsafe_b64encode(b"[" * 1500).decode()
    for cursor in (nested, _b64({"k": "t", "pad": "x" * 5000})):
        assert client.get("/transfers", params={"cursor": cursor}).status_code == 400
        r = client.get(f"/accounts/{a.public_id}/entries", params={"cursor": cursor})
        assert r.status_code == 400


@pytest.mark.parametrize(
    "params",
    [
        {"created_from": "9999-12-31T23:00:00-05:00"},
        {"created_to": "0001-01-01T00:30:00+01:00"},
    ],
)
def test_out_of_range_dates_return_422(client: TestClient, params: dict[str, str]) -> None:
    r = client.get("/transfers", params=params)
    assert r.status_code == 422, r.text
