from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine

from nexus.risk.catalog import CATALOG, sync_catalog
from nexus.risk.model import Hit, Period
from nexus.risk.persist import persist_hits
from nexus.risk.rules.sharing import shared_device, shared_identifier
from tests.integration import risk_factories as f

pytestmark = pytest.mark.integration

D0 = datetime(2026, 1, 1)
PERIOD = Period(datetime(2026, 1, 1), datetime(2026, 2, 1))
PARAMS = {r.code: r.params for r in CATALOG}


def day(n: int) -> datetime:
    return D0 + timedelta(days=n, hours=9)


def _devices(engine: Engine, period: Period = PERIOD) -> list[Hit]:
    with engine.connect() as c:
        return shared_device(c, PARAMS["shared_device"], period)


def _identifiers(engine: Engine, period: Period = PERIOD) -> list[Hit]:
    with engine.connect() as c:
        return shared_identifier(c, PARAMS["shared_identifier"], period)


def _device_group(engine: Engine, days: list[int]) -> tuple[int, list[int]]:
    with engine.begin() as c:
        dev = f.device(c)
        accounts = [f.account(c) for _ in days]
        for account_id, d in zip(accounts, days, strict=True):
            f.link_device(c, account_id, dev, day(d))
    return dev, accounts


def test_device_shared_by_3_customers(clean_db: Engine) -> None:
    dev, accounts = _device_group(clean_db, [1, 2, 3])
    hits = {h.account_id: h for h in _devices(clean_db)}
    assert set(hits) == set(accounts)
    assert {h.trigger_at for h in hits.values()} == {day(3)}
    hit = hits[accounts[0]]
    assert hit.severity == "low"
    [ev] = [e for e in hit.evidence if e.type == "device"]
    assert ev.ref_id == dev
    assert ev.details is not None and sorted(ev.details["other_accounts"]) == sorted(accounts[1:])


def test_device_shared_by_2_customers_ignored(clean_db: Engine) -> None:
    _device_group(clean_db, [1, 2])
    assert _devices(clean_db) == []


def test_same_customer_two_accounts_counts_once(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        dev = f.device(c)
        owner = f.customer(c)
        for account_id in (f.account(c, owner), f.account(c, owner), f.account(c)):
            f.link_device(c, account_id, dev, day(1))
    assert _devices(clean_db) == []


def test_links_after_period_end_ignored(clean_db: Engine) -> None:
    _device_group(clean_db, [1, 2, 31])  # 3º vínculo em 2026-02-01 09h, depois do fim
    assert _devices(clean_db) == []


def test_links_before_period_start_count(clean_db: Engine) -> None:
    _, accounts = _device_group(clean_db, [-400, -399, -398])
    hits = _devices(clean_db)
    assert {h.account_id for h in hits} == set(accounts)
    assert {h.trigger_at for h in hits} == {day(-398)}


def test_late_member_triggers_on_own_link(clean_db: Engine) -> None:
    _, accounts = _device_group(clean_db, [1, 2, 3, 10])
    hits = {h.account_id: h.trigger_at for h in _devices(clean_db)}
    assert hits == {
        accounts[0]: day(3),
        accounts[1]: day(3),
        accounts[2]: day(3),
        accounts[3]: day(10),
    }


def test_identifier_shared_by_3_customers_alerts_all_accounts(clean_db: Engine) -> None:
    phone = b"\x07" * 32
    with clean_db.begin() as c:
        owners = [f.customer(c) for _ in range(3)]
        accounts = [f.account(c, owners[0]), f.account(c, owners[0])]
        accounts += [f.account(c, owners[1]), f.account(c, owners[2])]
        ids = [f.identifier(c, o, "phone", phone, day(i)) for i, o in enumerate(owners)]
    hits = {h.account_id: h for h in _identifiers(clean_db)}
    assert set(hits) == set(accounts)
    assert {h.trigger_at for h in hits.values()} == {day(2)}
    [ev] = [e for e in hits[accounts[0]].evidence if e.type == "identifier"]
    assert ev.ref_id == ids[0]
    assert ev.details is not None
    assert ev.details["type"] == "phone"
    assert ev.details["group_customers"] == 3
    assert phone.hex() not in str(ev.details)


def test_identifier_types_do_not_mix(clean_db: Engine) -> None:
    value = b"\x09" * 32
    with clean_db.begin() as c:
        for i, kind in enumerate(["phone", "phone", "email"]):
            owner = f.customer(c)
            f.account(c, owner)
            f.identifier(c, owner, kind, value, day(i))
    assert _identifiers(clean_db) == []


def test_shared_group_growth_keeps_existing_alerts(clean_db: Engine) -> None:
    _, accounts = _device_group(clean_db, [1, 2, 3])
    with clean_db.begin() as c:
        rule_id = sync_catalog(c)["shared_device"]
        assert persist_hits(c, rule_id, _devices(clean_db, Period(D0, day(4)))) == 3
    with clean_db.begin() as c:
        dev = f.device(c)  # dispositivo novo não interfere
        newcomer = f.account(c)
    with clean_db.begin() as c:
        from sqlalchemy import text

        device_id = c.scalar(
            text("SELECT device_id FROM account_devices WHERE account_id = :a"), {"a": accounts[0]}
        )
        f.link_device(c, newcomer, int(device_id), day(10))
        assert dev != device_id
    with clean_db.begin() as c:
        assert persist_hits(c, rule_id, _devices(clean_db)) == 1


def test_sharing_contents_are_as_of_trigger(clean_db: Engine) -> None:
    _, accounts = _device_group(clean_db, [1, 2, 3, 10, 11])
    late = {h.account_id: h for h in _devices(clean_db)}
    early = {h.account_id: h for h in _devices(clean_db, Period(D0, day(4)))}
    for account_id in accounts[:3]:
        assert late[account_id] == early[account_id]
    hit = late[accounts[0]]
    assert hit.severity == "low"
    assert hit.details == {"group_customers": 3}
    [ev] = hit.evidence
    assert ev.details is not None
    assert sorted(ev.details["other_accounts"]) == sorted(accounts[1:3])
    assert late[accounts[4]].details == {"group_customers": 5}


def test_identifier_ignores_accounts_created_later(clean_db: Engine) -> None:
    phone = b"" * 32
    with clean_db.begin() as c:
        owners = [f.customer(c) for _ in range(3)]
        for i, owner in enumerate(owners):
            f.account(c, owner)
            f.identifier(c, owner, "phone", phone, day(i))
        newer = f.account(c, owners[0], created_at=day(20))
    assert newer not in {h.account_id for h in _identifiers(clean_db, Period(D0, day(10)))}
    hits = {h.account_id: h for h in _identifiers(clean_db)}
    assert hits[newer].trigger_at == day(20)
