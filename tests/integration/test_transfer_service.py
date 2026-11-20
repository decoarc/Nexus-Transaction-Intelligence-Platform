import threading
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from nexus.db.invariants import check_ledger
from nexus.transfers.errors import (
    AccountNotFoundError,
    IdempotencyConflictError,
    InvalidTransferError,
)
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import TransferOutcome, post_transfer
from tests.integration.factories import AccountRef, funded_account, system_account_public_id

pytestmark = pytest.mark.integration

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


def clock() -> datetime:
    return NOW


def _req(src: UUID, dst: UUID, amount: int) -> TransferRequest:
    return TransferRequest(source_account_id=src, destination_account_id=dst, amount_cents=amount)


def _accounts(engine: Engine, *refs: AccountRef) -> dict[int, tuple[int, int]]:
    """id → (balance_cents, version)."""
    with engine.connect() as c:
        rows = c.execute(
            text("SELECT id, balance_cents, version FROM accounts WHERE id IN :ids").bindparams(
                ids=tuple(r.id for r in refs)
            )
        )
        return {r.id: (r.balance_cents, r.version) for r in rows}


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.scalar(text(f"SELECT COUNT(*) FROM {table}")) or 0)


def _ledger_ok(engine: Engine) -> None:
    with engine.connect() as c:
        assert check_ledger(c) == []


def _pair(engine: Engine, a_balance: int, b_balance: int = 0, **kw: str) -> list[AccountRef]:
    with engine.begin() as c:
        return [
            funded_account(c, a_balance, status=kw.get("a", "active")),
            funded_account(c, b_balance, status=kw.get("b", "active")),
        ]


def test_posts_transfer_and_moves_balances(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    before = _accounts(clean_db, a, b)

    out = post_transfer(clean_db, "k1", _req(a.public_id, b.public_id, 30_00), clock=clock)

    assert out.status_code == 201
    assert not out.replayed
    assert out.body["status"] == "posted"
    assert out.body["rejection_reason"] is None
    assert out.body["amount_cents"] == 30_00
    assert out.body["source_account_id"] == str(a.public_id)
    assert out.body["destination_account_id"] == str(b.public_id)
    assert out.body["created_at"].startswith("2026-11-19T12:00:00")
    after = _accounts(clean_db, a, b)
    assert after[a.id] == (70_00, before[a.id][1] + 1)
    assert after[b.id] == (30_00, before[b.id][1] + 1)
    _ledger_ok(clean_db)


def _assert_rejected(engine: Engine, a: AccountRef, b: AccountRef, reason: str) -> None:
    before = _accounts(engine, a, b)
    entries = _count(engine, "ledger_entries")

    out = post_transfer(engine, "k1", _req(a.public_id, b.public_id, 30_00), clock=clock)

    assert out.status_code == 422
    assert out.body["status"] == "rejected"
    assert out.body["rejection_reason"] == reason
    assert _accounts(engine, a, b) == before
    assert _count(engine, "ledger_entries") == entries
    with engine.connect() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM transfers WHERE status = 'rejected'")) == 1
    _ledger_ok(engine)


def test_insufficient_funds_records_rejected(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 10_00)
    _assert_rejected(clean_db, a, b, "insufficient_funds")


def test_frozen_source_records_source_inactive(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00, a="frozen")
    _assert_rejected(clean_db, a, b, "source_inactive")


def test_frozen_destination_records_destination_inactive(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00, b="closed")
    _assert_rejected(clean_db, a, b, "destination_inactive")


def test_unknown_account_raises_not_found_and_writes_nothing(clean_db: Engine) -> None:
    a, _ = _pair(clean_db, 100_00)
    transfers = _count(clean_db, "transfers")
    with pytest.raises(AccountNotFoundError):
        post_transfer(clean_db, "k1", _req(a.public_id, uuid4(), 10_00), clock=clock)
    with pytest.raises(AccountNotFoundError):
        post_transfer(clean_db, "k1", _req(uuid4(), a.public_id, 10_00), clock=clock)
    assert _count(clean_db, "transfers") == transfers
    assert _count(clean_db, "idempotency_keys") == 0


def test_system_account_is_refused_and_writes_nothing(clean_db: Engine) -> None:
    a, _ = _pair(clean_db, 100_00)
    with clean_db.connect() as c:
        system = system_account_public_id(c)
    transfers = _count(clean_db, "transfers")
    for src, dst in [(system, a.public_id), (a.public_id, system)]:
        with pytest.raises(InvalidTransferError) as exc:
            post_transfer(clean_db, "k1", _req(src, dst, 10_00), clock=clock)
        assert exc.value.reason == "system_account"
    assert _count(clean_db, "transfers") == transfers
    assert _count(clean_db, "idempotency_keys") == 0


def test_replay_same_request_returns_same_response(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    req = _req(a.public_id, b.public_id, 30_00)
    first = post_transfer(clean_db, "k1", req, clock=clock)
    transfers = _count(clean_db, "transfers")

    second = post_transfer(clean_db, "k1", req, clock=clock)

    assert second == TransferOutcome(first.status_code, first.body, replayed=True)
    assert _count(clean_db, "transfers") == transfers
    assert _accounts(clean_db, a)[a.id][0] == 70_00


def test_replay_of_rejected_returns_422_again(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 10_00)
    req = _req(a.public_id, b.public_id, 30_00)
    first = post_transfer(clean_db, "k1", req, clock=clock)
    second = post_transfer(clean_db, "k1", req, clock=clock)
    assert first.status_code == second.status_code == 422
    assert second.body == first.body
    assert second.replayed


def test_same_key_different_request_raises_conflict(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    post_transfer(clean_db, "k1", _req(a.public_id, b.public_id, 30_00), clock=clock)
    with pytest.raises(IdempotencyConflictError):
        post_transfer(clean_db, "k1", _req(a.public_id, b.public_id, 31_00), clock=clock)
    assert _accounts(clean_db, a)[a.id][0] == 70_00


def _race(n: int, target: Any) -> list[Any]:
    """Roda `target(i)` em n threads largando juntas; devolve resultado ou exceção de cada uma."""
    barrier = threading.Barrier(n)
    results: list[Any] = [None] * n

    def run(i: int) -> None:
        barrier.wait(15)
        try:
            results[i] = target(i)
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads)
    return results


def test_concurrent_same_key_creates_single_transfer(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    req = _req(a.public_id, b.public_id, 30_00)
    transfers = _count(clean_db, "transfers")

    results = _race(10, lambda i: post_transfer(clean_db, "same", req, clock=clock))

    assert all(isinstance(r, TransferOutcome) for r in results), results
    assert len({r.body["id"] for r in results}) == 1
    assert {r.status_code for r in results} == {201}
    assert sum(not r.replayed for r in results) == 1
    assert _count(clean_db, "transfers") == transfers + 1
    assert _accounts(clean_db, a)[a.id][0] == 70_00
    _ledger_ok(clean_db)


def test_concurrent_same_key_different_requests(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    reqs = [_req(a.public_id, b.public_id, 10_00), _req(a.public_id, b.public_id, 20_00)]
    transfers = _count(clean_db, "transfers")

    results = _race(2, lambda i: post_transfer(clean_db, "same", reqs[i], clock=clock))

    winners = [r for r in results if isinstance(r, TransferOutcome)]
    losers = [r for r in results if isinstance(r, IdempotencyConflictError)]
    assert len(winners) == 1 and len(losers) == 1, results
    assert _count(clean_db, "transfers") == transfers + 1
    assert _accounts(clean_db, a)[a.id][0] == 100_00 - winners[0].body["amount_cents"]
    _ledger_ok(clean_db)


def test_idempotency_keys_are_case_sensitive(clean_db: Engine) -> None:
    a, b = _pair(clean_db, 100_00)
    req = _req(a.public_id, b.public_id, 10_00)
    first = post_transfer(clean_db, "abc-key", req, clock=clock)
    second = post_transfer(clean_db, "ABC-KEY", req, clock=clock)
    assert not second.replayed
    assert second.body["id"] != first.body["id"]
    assert _accounts(clean_db, a)[a.id][0] == 80_00
