import hashlib
import subprocess
import sys
from collections import defaultdict
from random import Random

from nexus.generator.config import GeneratorConfig, config_for
from nexus.generator.entities import Entities, generate_entities

P = "pepper-de-teste-0123456789"


def _cfg(seed: int = 1) -> GeneratorConfig:
    return config_for("tiny", seed=seed, pepper=P)


def _gen(seed: int = 1) -> Entities:
    return generate_entities(_cfg(seed), Random(seed))


def test_same_seed_same_entities() -> None:
    assert _gen(1) == _gen(1)


def test_different_seed_differs() -> None:
    assert _gen(1) != _gen(2)


def test_single_system_account_with_id_1() -> None:
    e = _gen()
    system = [a for a in e.accounts if a.kind == "system"]
    assert len(system) == 1
    assert system[0].id == 1 == e.system_account_id
    assert system[0].customer_id is None


def test_every_customer_has_an_account() -> None:
    e = _gen()
    assert len(e.customers) == _cfg().customers
    owners = {a.customer_id for a in e.accounts if a.kind == "customer"}
    assert owners == {c.id for c in e.customers}


def test_baseline_sharing_happens_only_within_households() -> None:
    e = _gen()
    assert e.households, "o perfil tiny deve ter ao menos uma família"
    assert all(2 <= len(h) <= 3 for h in e.households)
    household_sets = [set(h) for h in e.households]

    owners_by_identifier: dict[tuple[str, bytes], set[int]] = defaultdict(set)
    for i in e.identifiers:
        owners_by_identifier[(i.type, i.value_hash)].add(i.customer_id)
    shared_identifiers = [o for o in owners_by_identifier.values() if len(o) > 1]
    assert shared_identifiers
    assert all(o in household_sets for o in shared_identifiers)

    customer_of = {a.id: a.customer_id for a in e.accounts}
    customers_by_device: dict[int, set[int | None]] = defaultdict(set)
    for ad in e.account_devices:
        customers_by_device[ad.device_id].add(customer_of[ad.account_id])
    shared_devices = [c for c in customers_by_device.values() if len(c) > 1]
    assert shared_devices
    assert all(c in household_sets for c in shared_devices)


def test_every_customer_has_phone_email_and_address() -> None:
    e = _gen()
    kinds: dict[int, set[str]] = defaultdict(set)
    for i in e.identifiers:
        kinds[i.customer_id].add(i.type)
    assert all(k == {"phone", "email", "address"} for k in kinds.values())
    assert len(kinds) == len(e.customers)


def test_rows_use_naive_utc_datetimes() -> None:
    e = _gen()
    assert all(c.created_at.tzinfo is None for c in e.customers)


DIGEST_SCRIPT = """
import hashlib
from random import Random
from nexus.generator.config import config_for
from nexus.generator.entities import generate_entities
e = generate_entities(config_for("tiny", seed=3, pepper="pepper-de-teste-0123456789"), Random(3))
print(hashlib.sha256(repr(e).encode()).hexdigest())
"""


def test_determinism_across_processes() -> None:
    digests = set()
    for hash_seed in ("1", "2"):
        out = subprocess.run(
            [sys.executable, "-c", DIGEST_SCRIPT],
            capture_output=True,
            text=True,
            check=True,
            env={
                "PYTHONHASHSEED": hash_seed,
                "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
            },
        )
        digests.add(out.stdout.strip())
    assert len(digests) == 1
    assert digests == {hashlib.sha256(repr(_gen(3)).encode()).hexdigest()}
