import re
from uuid import UUID

import pymysql
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from nexus.api import app as app_module
from nexus.api.app import create_app
from tests.integration.factories import AccountRef, funded_account, system_account_public_id

pytestmark = pytest.mark.integration


@pytest.fixture
def client(clean_db: Engine) -> TestClient:
    return TestClient(create_app(clean_db))


def _pair(engine: Engine, a_balance: int = 100_00) -> tuple[AccountRef, AccountRef]:
    with engine.begin() as c:
        return funded_account(c, a_balance), funded_account(c, 0)


def _body(src: UUID | str, dst: UUID | str, amount: int = 30_00) -> dict[str, object]:
    return {
        "source_account_id": str(src),
        "destination_account_id": str(dst),
        "amount_cents": amount,
    }


def _post(client: TestClient, body: dict[str, object], key: str | bytes | None = "k1"):  # type: ignore[no-untyped-def]
    headers = {} if key is None else {"Idempotency-Key": key}
    return client.post("/transfers", json=body, headers=headers)


def test_post_transfer_returns_201(client: TestClient, clean_db: Engine) -> None:
    a, b = _pair(clean_db)
    r = _post(client, _body(a.public_id, b.public_id))
    assert r.status_code == 201
    data = r.json()
    assert set(data) == {
        "id",
        "source_account_id",
        "destination_account_id",
        "amount_cents",
        "status",
        "rejection_reason",
        "created_at",
    }
    assert data["status"] == "posted"
    UUID(data["id"])
    assert "Idempotent-Replayed" not in r.headers


def test_rejected_transfer_returns_422_with_body(client: TestClient, clean_db: Engine) -> None:
    a, b = _pair(clean_db, a_balance=10_00)
    r = _post(client, _body(a.public_id, b.public_id))
    assert r.status_code == 422
    assert r.json()["status"] == "rejected"
    assert r.json()["rejection_reason"] == "insufficient_funds"


def test_replay_sets_header(client: TestClient, clean_db: Engine) -> None:
    a, b = _pair(clean_db)
    first = _post(client, _body(a.public_id, b.public_id))
    second = _post(client, _body(a.public_id, b.public_id))
    assert second.status_code == first.status_code == 201
    assert second.json() == first.json()
    assert second.headers["Idempotent-Replayed"] == "true"


def test_conflict_returns_409(client: TestClient, clean_db: Engine) -> None:
    a, b = _pair(clean_db)
    _post(client, _body(a.public_id, b.public_id))
    r = _post(client, _body(a.public_id, b.public_id, amount=31_00))
    assert r.status_code == 409
    assert "detail" in r.json()


def test_unknown_account_returns_404(client: TestClient, clean_db: Engine) -> None:
    a, _ = _pair(clean_db)
    r = _post(client, _body(a.public_id, "00000000-0000-4000-8000-000000000000"))
    assert r.status_code == 404


def test_system_account_returns_422(client: TestClient, clean_db: Engine) -> None:
    a, _ = _pair(clean_db)
    with clean_db.connect() as c:
        system = system_account_public_id(c)
    r = _post(client, _body(system, a.public_id))
    assert r.status_code == 422
    assert r.json()["detail"] == "system_account"


@pytest.mark.parametrize("key", [None, "", "x" * 129, "com espaco", "chave-ç".encode()], ids=str)
def test_missing_or_invalid_idempotency_key_returns_400(
    client: TestClient, clean_db: Engine, key: str | bytes | None
) -> None:
    a, b = _pair(clean_db)
    r = _post(client, _body(a.public_id, b.public_id), key=key)
    assert r.status_code == 400
    assert "Idempotency-Key" in r.json()["detail"]


def test_longest_valid_idempotency_key_is_accepted(client: TestClient, clean_db: Engine) -> None:
    a, b = _pair(clean_db)
    assert _post(client, _body(a.public_id, b.public_id), key="x" * 128).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"source_account_id": "não-é-uuid", "destination_account_id": "x", "amount_cents": 1},
        {"amount_cents": 1},
        {"source_account_id": "1", "destination_account_id": "2", "amount_cents": "abc"},
    ],
)
def test_malformed_body_returns_422(client: TestClient, body: dict[str, object]) -> None:
    assert _post(client, body).status_code == 422


def test_retry_exhausted_returns_503(
    client: TestClient, clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = _pair(clean_db)

    def deadlocked(*args: object, **kwargs: object) -> None:
        raise OperationalError("SELECT 1", {}, pymysql.err.OperationalError(1213, "Deadlock"))

    monkeypatch.setattr(app_module, "post_transfer", deadlocked)
    r = _post(client, _body(a.public_id, b.public_id))
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "1"


def test_health_checks_database(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_request_id_is_echoed_or_generated(client: TestClient) -> None:
    assert client.get("/health", headers={"X-Request-ID": "req-42"}).headers["X-Request-ID"] == (
        "req-42"
    )
    generated = client.get("/health").headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", generated)
    bad = client.get("/health", headers={"X-Request-ID": "x" * 200}).headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", bad)
