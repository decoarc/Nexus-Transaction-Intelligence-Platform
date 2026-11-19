from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text

from nexus.transfers.errors import IdempotencyConflictError
from nexus.transfers.idempotency import IDEMPOTENCY_TTL, StoredResponse, claim, store_response

pytestmark = pytest.mark.integration

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
H1, H2 = b"\x01" * 32, b"\x02" * 32


def _rows(engine: Engine) -> list[tuple[str, datetime]]:
    with engine.connect() as c:
        return [
            (r.idem_key, r.expires_at)
            for r in c.execute(text("SELECT idem_key, expires_at FROM idempotency_keys"))
        ]


def test_claim_new_key_returns_none_and_reserves_row(clean_db: Engine) -> None:
    with clean_db.begin() as conn:
        assert claim(conn, "k1", H1, NOW) is None
    assert _rows(clean_db) == [("k1", (NOW + IDEMPOTENCY_TTL).replace(tzinfo=None))]
    assert timedelta(hours=24) == IDEMPOTENCY_TTL


def test_claim_same_hash_after_store_returns_stored_response(clean_db: Engine) -> None:
    stored = StoredResponse(201, {"id": "abc", "amount_cents": 10})
    with clean_db.begin() as conn:
        assert claim(conn, "k1", H1, NOW) is None
        store_response(conn, "k1", stored, transfer_id=None)
    with clean_db.begin() as conn:
        assert claim(conn, "k1", H1, NOW + timedelta(minutes=1)) == stored


def test_claim_different_hash_raises_conflict(clean_db: Engine) -> None:
    with clean_db.begin() as conn:
        claim(conn, "k1", H1, NOW)
        store_response(conn, "k1", StoredResponse(201, {}), transfer_id=None)
    with clean_db.begin() as conn, pytest.raises(IdempotencyConflictError):
        claim(conn, "k1", H2, NOW)


def test_expired_key_is_reclaimed(clean_db: Engine) -> None:
    with clean_db.begin() as conn:
        claim(conn, "k1", H1, NOW)
        store_response(conn, "k1", StoredResponse(201, {}), transfer_id=None)
    later = NOW + timedelta(hours=25)
    with clean_db.begin() as conn:
        assert claim(conn, "k1", H2, later) is None
    assert _rows(clean_db) == [("k1", (later + IDEMPOTENCY_TTL).replace(tzinfo=None))]


def test_rolled_back_claim_leaves_no_row(clean_db: Engine) -> None:
    with clean_db.connect() as conn, conn.begin() as tx:
        claim(conn, "k1", H1, NOW)
        tx.rollback()
    assert _rows(clean_db) == []
