import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta

import pytest

from nexus.generator.config import config_for
from nexus.generator.dataset import Dataset, build_dataset, iter_transfer_batches
from nexus.generator.rows import LedgerEntryRow, TransferRow

P = "pepper-de-teste-0123456789"


@dataclass
class Built:
    ds: Dataset
    transfers: list[TransferRow]
    entries: list[LedgerEntryRow]

    def members(self, case_type: str, role: str | None = None) -> dict[int, list[int]]:
        types = {c.id: c.case_type for c in self.ds.ground_truth_cases}
        out: dict[int, list[int]] = defaultdict(list)
        for m in self.ds.ground_truth_case_accounts:
            if types[m.case_id] == case_type and (role is None or m.role == role):
                out[m.case_id].append(m.account_id)
        return out

    def sent_by(self, account_id: int) -> list[TransferRow]:
        return [t for t in self.transfers if t.source_account_id == account_id]


def _build(seed: int = 7) -> Built:
    ds = build_dataset(config_for("tiny", seed=seed, pepper=P))
    transfers: list[TransferRow] = []
    entries: list[LedgerEntryRow] = []
    for t, e in iter_transfer_batches(ds):
        transfers += t
        entries += e
    return Built(ds, transfers, entries)


@pytest.fixture(scope="module")
def built() -> Built:
    return _build()


def test_one_case_of_each_type_in_tiny(built: Built) -> None:
    assert Counter(c.case_type for c in built.ds.ground_truth_cases) == {
        "cycle": 1,
        "smurfing": 1,
        "burst": 1,
        "shared_device": 1,
        "shared_identifier": 1,
    }


def test_cycle_closes_within_48h(built: Built) -> None:
    for members in built.members("cycle").values():
        assert 3 <= len(members) <= 6
        hops = [t for m in members for t in built.sent_by(m)]
        assert len(hops) == len(members)
        assert all(t.status == "posted" for t in hops)
        nxt = {t.source_account_id: t.destination_account_id for t in hops}
        node, seen = members[0], []
        for _ in members:
            seen.append(node)
            node = nxt[node]
        assert node == members[0] and sorted(seen) == sorted(members)
        times = [t.created_at for t in hops]
        assert max(times) - min(times) <= timedelta(hours=48)


def test_smurfing_sources_send_below_threshold_to_one_collector(built: Built) -> None:
    for case_id, sources in built.members("smurfing", "source").items():
        (collector,) = built.members("smurfing", "collector")[case_id]
        assert 10 <= len(sources) <= 30
        sent = [t for s in sources for t in built.sent_by(s)]
        assert len(sent) == len(sources)
        assert all(t.destination_account_id == collector for t in sent)
        assert all(500_00 <= t.amount_cents <= 990_00 for t in sent)
        times = [t.created_at for t in sent]
        assert max(times) - min(times) <= timedelta(hours=24)


def test_burst_has_at_least_30_outgoing_in_one_hour(built: Built) -> None:
    for (actor,) in built.members("burst", "actor").values():
        sent = built.sent_by(actor)
        assert 30 <= len(sent) <= 60
        times = [t.created_at for t in sent]
        assert max(times) - min(times) <= timedelta(hours=1)


def _customer_of(built: Built) -> dict[int, int | None]:
    return {a.id: a.customer_id for a in built.ds.accounts}


def test_shared_device_links_distinct_customers(built: Built) -> None:
    customer_of = _customer_of(built)
    by_device: dict[int, set[int | None]] = defaultdict(set)
    for ad in built.ds.account_devices:
        by_device[ad.device_id].add(customer_of[ad.account_id])
    shared = {d: c for d, c in by_device.items() if len(c) > 1}
    (members,) = built.members("shared_device").values()
    assert len(shared) == 1
    assert next(iter(shared.values())) == {customer_of[m] for m in members}
    assert 3 <= len(members) <= 5


def test_shared_identifier_links_distinct_customers(built: Built) -> None:
    customer_of = _customer_of(built)
    by_value: dict[tuple[str, bytes], set[int]] = defaultdict(set)
    for i in built.ds.identifiers:
        by_value[(i.type, i.value_hash)].add(i.customer_id)
    shared = [c for c in by_value.values() if len(c) > 1]
    (members,) = built.members("shared_identifier").values()
    assert len(shared) == 1
    assert shared[0] == {customer_of[m] for m in members}
    assert 3 <= len(members) <= 5


def test_account_belongs_to_at_most_one_case(built: Built) -> None:
    counts = Counter(m.account_id for m in built.ds.ground_truth_case_accounts)
    assert max(counts.values()) == 1


def test_scenario_transfers_are_never_rejected(built: Built) -> None:
    members = {m.account_id for m in built.ds.ground_truth_case_accounts}
    assert all(t.status == "posted" for t in built.transfers if t.source_account_id in members)


def test_case_window_covers_its_transfers(built: Built) -> None:
    for case in built.ds.ground_truth_cases:
        if case.case_type in ("cycle", "burst"):
            members = [
                m.account_id for m in built.ds.ground_truth_case_accounts if m.case_id == case.id
            ]
            for t in (t for m in members for t in built.sent_by(m)):
                assert case.window_start <= t.created_at <= case.window_end


def test_everything_happens_inside_the_simulation(built: Built) -> None:
    cfg = built.ds.cfg
    end = cfg.start_naive + timedelta(days=cfg.days)
    assert all(cfg.start_naive <= t.created_at < end for t in built.transfers)
    assert all(c.window_end < end for c in built.ds.ground_truth_cases)


def test_profile_too_small_for_scenarios_raises() -> None:
    cfg = replace(config_for("tiny", 1, P), customers=5, cycles=3)
    with pytest.raises(ValueError, match="não comporta"):
        build_dataset(cfg)


def _digest(b: Built) -> str:
    return hashlib.sha256(repr((b.ds.rows(), b.transfers, b.entries)).encode()).hexdigest()


def test_dataset_is_deterministic(built: Built) -> None:
    assert _digest(_build(7)) == _digest(built)
    assert _digest(_build(8)) != _digest(built)


def test_batches_can_be_iterated_twice_identically(built: Built) -> None:
    again = [t for batch, _ in iter_transfer_batches(built.ds) for t in batch]
    assert again == built.transfers
