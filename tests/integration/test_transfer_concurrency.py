import random
import threading
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, text

from nexus.db.invariants import check_ledger
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import TransferOutcome, post_transfer
from tests.integration.factories import AccountRef, funded_account

pytestmark = pytest.mark.integration


def _race(n: int, target: Any) -> list[Any]:
    barrier = threading.Barrier(n)
    results: list[Any] = [None] * n

    def run(i: int) -> None:
        barrier.wait(30)
        try:
            results[i] = target(i)
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not any(t.is_alive() for t in threads)
    return results


def _req(src: UUID, dst: UUID, amount: int) -> TransferRequest:
    return TransferRequest(source_account_id=src, destination_account_id=dst, amount_cents=amount)


def _balances(engine: Engine, refs: list[AccountRef]) -> list[int]:
    with engine.connect() as c:
        by_id: dict[int, int] = dict(
            c.execute(
                text("SELECT id, balance_cents FROM accounts WHERE id IN :ids").bindparams(
                    ids=tuple(r.id for r in refs)
                )
            ).all()
        )
    return [by_id[r.id] for r in refs]


def test_no_double_spend_under_contention(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        source = funded_account(c, 200_00)
        destinations = [funded_account(c, 0) for _ in range(50)]

    results = _race(
        50,
        lambda i: post_transfer(
            clean_db, f"k{i}", _req(source.public_id, destinations[i].public_id, 10_00)
        ),
    )

    assert all(isinstance(r, TransferOutcome) for r in results), results
    posted = [r for r in results if r.status_code == 201]
    rejected = [r for r in results if r.status_code == 422]
    assert len(posted) == 20
    assert len(rejected) == 30
    assert {r.body["rejection_reason"] for r in rejected} == {"insufficient_funds"}
    assert _balances(clean_db, [source]) == [0]
    with clean_db.connect() as c:
        assert check_ledger(c) == []


def test_crossed_transfers_conserve_money(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        accounts = [funded_account(c, 1_000_00) for _ in range(4)]
    rng = random.Random(7)
    plan = []
    for _ in range(40):
        src, dst = rng.sample(accounts, 2)
        plan.append(_req(src.public_id, dst.public_id, rng.randint(1_00, 50_00)))

    results = _race(40, lambda i: post_transfer(clean_db, f"k{i}", plan[i]))

    assert all(isinstance(r, TransferOutcome) for r in results), results
    balances = _balances(clean_db, accounts)
    assert sum(balances) == 4 * 1_000_00
    assert min(balances) >= 0
    with clean_db.connect() as c:
        assert check_ledger(c) == []
