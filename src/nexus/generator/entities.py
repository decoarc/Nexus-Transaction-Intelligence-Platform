"""Entidades base: clientes, identificadores, contas e dispositivos, sem nenhum vínculo suspeito.

Identificadores e dispositivos são únicos por cliente, de modo que todo compartilhamento
no dataset vem de um cenário plantado (e está no ground truth).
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

    @property
    def customer_accounts(self) -> list[AccountRow]:
        return [a for a in self.accounts if a.kind == "customer"]


def generate_entities(cfg: GeneratorConfig, rng: Random) -> Entities:
    start = cfg.start_naive
    e = Entities()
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
    return e
