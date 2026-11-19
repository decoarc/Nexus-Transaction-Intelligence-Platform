import itertools
from collections import defaultdict
from datetime import datetime, timedelta
from random import Random

from hypothesis import given
from hypothesis import strategies as st

from nexus.generator.config import GeneratorConfig, config_for
from nexus.generator.entities import Entities, generate_entities
from nexus.generator.rows import TransferRow
from nexus.generator.transfers import (
    Ledger,
    PlannedTransfer,
    funding_transfers,
    legit_transfers_for_day,
    materialize,
)

P = "pepper-de-teste-0123456789"
T0 = datetime(2026, 1, 1)
SYSTEM = 1


def _setup(seed: int = 1) -> tuple[GeneratorConfig, Entities]:
    cfg = config_for("tiny", seed=seed, pepper=P)
    return cfg, generate_entities(cfg, Random(seed))


account = st.integers(min_value=1, max_value=5)


@given(st.lists(st.tuples(account, account, st.integers(1, 10**7)), max_size=200))
def test_ledger_never_lets_customer_balance_go_negative(
    ops: list[tuple[int, int, int]],
) -> None:
    ledger = Ledger(SYSTEM)
    sums: dict[int, int] = defaultdict(int)
    for tid, (src, dst, amount) in enumerate(ops, start=1):
        if src == dst:
            continue
        entries = ledger.post(tid, src, dst, amount, T0)
        for e in entries or []:
            sums[e.account_id] += e.amount_cents
        assert all(b >= 0 for acc, b in ledger.balances.items() if acc != SYSTEM)
    assert {k: v for k, v in ledger.balances.items() if v} == {k: v for k, v in sums.items() if v}


def test_posted_transfer_has_two_entries_summing_to_zero() -> None:
    entries = Ledger(SYSTEM).post(1, SYSTEM, 2, 500, T0)
    assert entries is not None
    assert len(entries) == 2
    assert sum(e.amount_cents for e in entries) == 0
    assert {e.account_id for e in entries} == {SYSTEM, 2}
    assert all(e.created_at == T0 and e.transfer_id == 1 for e in entries)


def test_insufficient_funds_returns_none() -> None:
    assert Ledger(SYSTEM).post(1, 2, 3, 1, T0) is None


def test_rejected_transfer_has_no_entries() -> None:
    planned = [PlannedTransfer(T0, 2, 3, 100, None)]
    transfers, entries = materialize(planned, Ledger(SYSTEM), itertools.count(1), Random(1))
    assert transfers[0].status == "rejected"
    assert transfers[0].rejection_reason == "insufficient_funds"
    assert entries == []


def _simulate(seed: int = 1) -> tuple[GeneratorConfig, list[PlannedTransfer], list[TransferRow]]:
    cfg, ents = _setup(seed)
    rng = Random(seed)
    planned = funding_transfers(ents, cfg, {}, rng)
    for day in range(cfg.days):
        planned += legit_transfers_for_day(day, ents, cfg, rng)
    transfers, _ = materialize(planned, Ledger(SYSTEM), itertools.count(1), rng)
    return cfg, planned, transfers


def test_ids_increase_with_time() -> None:
    _, _, transfers = _simulate()
    assert [t.id for t in transfers] == list(range(1, len(transfers) + 1))
    assert all(a.created_at <= b.created_at for a, b in itertools.pairwise(transfers))


def test_legit_transfers_stay_inside_their_day() -> None:
    cfg, ents = _setup()
    day_start = cfg.start_naive + timedelta(days=3)
    for p in legit_transfers_for_day(3, ents, cfg, Random(1)):
        assert day_start <= p.at < day_start + timedelta(days=1)


def test_no_self_transfers() -> None:
    _, planned, _ = _simulate()
    assert all(p.source != p.dest for p in planned)


def test_some_but_few_legit_transfers_are_rejected() -> None:
    _, _, transfers = _simulate()
    rejected = sum(t.status == "rejected" for t in transfers)
    assert 0 < rejected < 0.2 * len(transfers)


def test_funding_covers_every_customer_account_plus_extra() -> None:
    cfg, ents = _setup()
    target = ents.customer_accounts[0].id
    with_extra = funding_transfers(ents, cfg, {target: 10_000_00}, Random(1))
    without = funding_transfers(ents, cfg, {}, Random(1))
    assert {p.dest for p in without} == {a.id for a in ents.customer_accounts}
    assert all(p.source == SYSTEM and p.at == cfg.start_naive for p in without)
    diff = {
        a.dest: a.amount_cents - b.amount_cents
        for a, b in zip(with_extra, without, strict=True)
        if a.amount_cents != b.amount_cents
    }
    assert diff == {target: 10_000_00}
