"""Entidades base: clientes, identificadores, contas e dispositivos.

Fora dos cenários plantados, o único compartilhamento é o de famílias legítimas (2 a 3
clientes com o mesmo endereço e um dispositivo em comum). Elas não entram no ground truth:
são os falsos positivos que uma regra de vínculo ingênua vai acusar (spec §6, Módulo A).
"""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from random import Random

from nexus.generator.config import GeneratorConfig
from nexus.generator.rows import (
    AccountDeviceRow,
    AccountRow,
    CustomerRow,
    DeviceRow,
    IdentifierRow,
)
from nexus.pii import IdentifierType, hash_fingerprint, hash_identifier

FIRST_NAMES = (
    "Ana", "João", "Maria", "José", "Antônio", "Francisca", "Luís", "Márcia", "Paulo",
    "Letícia", "Sebastião", "Conceição", "Raimundo", "Íris", "Fábio", "Lúcia", "Caio",
    "Beatriz", "Otávio", "Mônica",
)  # fmt: skip
LAST_NAMES = (
    "Silva", "Santos", "Oliveira", "Souza", "Conceição", "Gonçalves", "Araújo", "Simões",
    "Ribeiro", "Galvão", "Brandão", "Damião", "Peçanha", "Assunção", "Loureiro", "Magalhães",
)  # fmt: skip
PLATFORMS = ("android", "ios", "web")
SYSTEM_ACCOUNT_ID = 1
HOUSEHOLD_SHARE = 0.03
HOUSEHOLD_SIZE = (2, 3)


def new_public_id(rng: Random) -> bytes:
    return uuid.UUID(int=rng.getrandbits(128), version=4).bytes


@dataclass
class Entities:
    customers: list[CustomerRow] = field(default_factory=list)
    identifiers: list[IdentifierRow] = field(default_factory=list)
    accounts: list[AccountRow] = field(default_factory=list)
    devices: list[DeviceRow] = field(default_factory=list)
    account_devices: list[AccountDeviceRow] = field(default_factory=list)
    system_account_id: int = SYSTEM_ACCOUNT_ID
    households: list[list[int]] = field(default_factory=list)

    @property
    def customer_accounts(self) -> list[AccountRow]:
        return [a for a in self.accounts if a.kind == "customer"]


def _plan_households(customers: int, rng: Random) -> list[list[int]]:
    ids = list(range(1, customers + 1))
    rng.shuffle(ids)
    budget = max(HOUSEHOLD_SIZE[0], round(customers * HOUSEHOLD_SHARE))
    households: list[list[int]] = []
    while budget >= HOUSEHOLD_SIZE[0] and len(ids) >= HOUSEHOLD_SIZE[1]:
        size = rng.randint(*HOUSEHOLD_SIZE)
        households.append(sorted(ids[:size]))
        ids, budget = ids[size:], budget - size
    return households


def generate_entities(cfg: GeneratorConfig, rng: Random) -> Entities:
    start = cfg.start_naive
    e = Entities(households=_plan_households(cfg.customers, rng))
    household_of = {c: n for n, h in enumerate(e.households, start=1) for c in h}
    e.accounts.append(
        AccountRow(SYSTEM_ACCOUNT_ID, new_public_id(rng), None, "system", "active", start)
    )

    for customer_id in range(1, cfg.customers + 1):
        created = start - timedelta(seconds=rng.randrange(1, 365 * 86_400))
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)} {rng.choice(LAST_NAMES)}"
        e.customers.append(CustomerRow(customer_id, new_public_id(rng), name, created))

        own_identifiers: tuple[tuple[IdentifierType, str], ...] = (
            ("phone", f"+55 11 9{customer_id:08d}"),
            ("email", f"cliente{customer_id}@exemplo.com.br"),
            ("address", _address(customer_id, household_of.get(customer_id))),
        )
        for kind, value in own_identifiers:
            e.identifiers.append(
                IdentifierRow(
                    len(e.identifiers) + 1,
                    customer_id,
                    kind,
                    hash_identifier(kind, value, cfg.pepper),
                    created,
                )
            )

        for _ in range(2 if rng.random() < 0.2 else 1):
            account_id = len(e.accounts) + 1
            e.accounts.append(
                AccountRow(
                    account_id, new_public_id(rng), customer_id, "customer", "active", created
                )
            )
            for _ in range(2 if rng.random() < 0.1 else 1):
                device_id = len(e.devices) + 1
                e.devices.append(
                    DeviceRow(
                        device_id,
                        hash_fingerprint(f"device-{device_id}", cfg.pepper),
                        rng.choice(PLATFORMS),
                        created,
                    )
                )
                e.account_devices.append(
                    AccountDeviceRow(account_id, device_id, created, start, created)
                )
    _share_household_devices(e)
    return e


def _address(customer_id: int, household: int | None) -> str:
    if household is not None:
        return f"Rua das Famílias, {household}, casa"
    return f"Rua dos Clientes, {customer_id}"


def _share_household_devices(e: Entities) -> None:
    """Os demais membros da família passam a usar o primeiro dispositivo do primeiro membro."""
    first_account: dict[int, AccountRow] = {}
    for a in e.customer_accounts:
        first_account.setdefault(a.customer_id or 0, a)
    device_of = {ad.account_id: ad for ad in e.account_devices}
    for household in e.households:
        owner = device_of[first_account[household[0]].id]
        for customer_id in household[1:]:
            account = first_account[customer_id]
            e.account_devices.append(
                AccountDeviceRow(
                    account.id, owner.device_id, account.created_at, owner.last_seen_at,
                    account.created_at,
                )
            )  # fmt: skip
