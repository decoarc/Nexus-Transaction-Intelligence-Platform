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


def test_identifiers_and_devices_are_not_shared_in_baseline() -> None:
    e = _gen()
    owners_by_identifier: dict[tuple[str, bytes], set[int]] = defaultdict(set)
    for i in e.identifiers:
        owners_by_identifier[(i.type, i.value_hash)].add(i.customer_id)
    assert all(len(o) == 1 for o in owners_by_identifier.values())

    customer_of = {a.id: a.customer_id for a in e.accounts}
    customers_by_device: dict[int, set[int | None]] = defaultdict(set)
    for ad in e.account_devices:
        customers_by_device[ad.device_id].add(customer_of[ad.account_id])
    assert all(len(c) == 1 for c in customers_by_device.values())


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
