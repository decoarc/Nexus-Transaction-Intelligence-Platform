"""Cenários suspeitos plantados, registrados como ground truth (spec §6, Módulo A).

Cada conta participa de no máximo um caso, e cada caso usa contas de clientes distintos.
As contas de um caso não originam ruído legítimo, e recebem depósito extra igual ao que
enviam: assim nenhuma transferência do cenário é rejeitada por falta de saldo.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from random import Random

from nexus.generator.config import GeneratorConfig
from nexus.generator.entities import Entities
from nexus.generator.rows import (
    AccountDeviceRow,
    DeviceRow,
    GroundTruthAccountRow,
    GroundTruthCaseRow,
    IdentifierRow,
)
from nexus.generator.transfers import PlannedTransfer
from nexus.pii import hash_fingerprint, hash_identifier

CYCLE_SIZE = (3, 6)
CYCLE_SPAN = timedelta(hours=48)
SMURF_SOURCES = (10, 30)
SMURF_AMOUNT_CENTS = (500_00, 990_00)
SMURF_SPAN = timedelta(hours=24)
BURST_COUNT = (30, 60)
BURST_SPAN = timedelta(hours=1)
SHARED_SIZE = (3, 5)
SHARED_SPAN = timedelta(days=3)


@dataclass
class PlantedCase:
    case: GroundTruthCaseRow
    members: list[GroundTruthAccountRow]
    transfers: list[PlannedTransfer] = field(default_factory=list)
    extra_funding: dict[int, int] = field(default_factory=dict)
    identifiers: list[IdentifierRow] = field(default_factory=list)
    devices: list[DeviceRow] = field(default_factory=list)
    account_devices: list[AccountDeviceRow] = field(default_factory=list)


class _Planner:
    def __init__(self, entities: Entities, cfg: GeneratorConfig, rng: Random) -> None:
        self.e, self.cfg, self.rng = entities, cfg, rng
        self.cases: list[PlantedCase] = []
        self.next_identifier_id = len(entities.identifiers) + 1
        self.next_device_id = len(entities.devices) + 1
        self.customer_of = {a.id: a.customer_id for a in entities.accounts}
        # Uma conta por cliente, embaralhada: sortear em ordem garante clientes distintos.
        first_account: dict[int, int] = {}
        for a in entities.customer_accounts:
            first_account.setdefault(a.customer_id or 0, a.id)
        self.pool = list(first_account.values())
        rng.shuffle(self.pool)

    def take(self, n: int) -> list[int]:
        taken, self.pool = self.pool[:n], self.pool[n:]
        return taken

    def window(self, span: timedelta) -> datetime:
        total = timedelta(days=self.cfg.days) - span
        offset = self.rng.randrange(int(total.total_seconds() * 1_000_000))
        return self.cfg.start_naive + timedelta(microseconds=offset)

    def spread(self, start: datetime, span: timedelta, n: int) -> list[datetime]:
        micros = int(span.total_seconds() * 1_000_000)
        return sorted(start + timedelta(microseconds=self.rng.randrange(micros)) for _ in range(n))

    def new_case(
        self, case_type: str, times: list[datetime], description: str, members: dict[int, str]
    ) -> PlantedCase:
        case_id = len(self.cases) + 1
        row = GroundTruthCaseRow(
            case_id, case_type, self.cfg.seed, min(times), max(times), description, min(times)
        )
        planted = PlantedCase(
            row, [GroundTruthAccountRow(case_id, a, role) for a, role in members.items()]
        )
        self.cases.append(planted)
        return planted

    def cycle(self, k: int) -> None:
        accounts = self.take(k)
        times = self.spread(self.window(CYCLE_SPAN), CYCLE_SPAN, k)
        amount = self.rng.randrange(5_000_00, 20_000_00)
        case = self.new_case(
            "cycle", times, f"anel de {k} contas", dict.fromkeys(accounts, "member")
        )
        for i, at in enumerate(times):
            source, dest = accounts[i], accounts[(i + 1) % k]
            case.transfers.append(PlannedTransfer(at, source, dest, amount, "cycle"))
            case.extra_funding[source] = amount
            amount = round(amount * (1 - self.rng.uniform(0.01, 0.03)))

    def smurfing(self, n_sources: int) -> None:
        collector, *sources = self.take(n_sources + 1)
        times = self.spread(self.window(SMURF_SPAN), SMURF_SPAN, n_sources)
        members = {collector: "collector"} | dict.fromkeys(sources, "source")
        case = self.new_case("smurfing", times, f"{n_sources} origens para 1 coletor", members)
        for source, at in zip(sources, times, strict=True):
            amount = self.rng.randint(*SMURF_AMOUNT_CENTS)
            case.transfers.append(PlannedTransfer(at, source, collector, amount, "smurfing"))
            case.extra_funding[source] = amount

    def burst(self, n_transfers: int) -> None:
        (actor,) = self.take(1)
        times = self.spread(self.window(BURST_SPAN), BURST_SPAN, n_transfers)
        case = self.new_case("burst", times, f"{n_transfers} envios em 1 h", {actor: "actor"})
        others = [a.id for a in self.e.customer_accounts if a.id != actor]
        for at in times:
            amount = self.rng.randrange(10_00, 100_00)
            case.transfers.append(
                PlannedTransfer(at, actor, self.rng.choice(others), amount, "burst")
            )
            case.extra_funding[actor] = case.extra_funding.get(actor, 0) + amount

    def shared_device(self, m: int) -> None:
        accounts = self.take(m)
        times = self.spread(self.window(SHARED_SPAN), SHARED_SPAN, m)
        case = self.new_case(
            "shared_device",
            times,
            f"1 dispositivo em {m} clientes",
            dict.fromkeys(accounts, "member"),
        )
        device_id = self.next_device_id
        self.next_device_id += 1
        case.devices.append(
            DeviceRow(device_id, hash_fingerprint(f"shared-device-{device_id}", self.cfg.pepper),
                      self.rng.choice(("android", "ios", "web")), times[0])
        )  # fmt: skip
        for account, at in zip(accounts, times, strict=True):
            case.account_devices.append(AccountDeviceRow(account, device_id, at, times[-1], at))

    def shared_identifier(self, m: int) -> None:
        accounts = self.take(m)
        times = self.spread(self.window(SHARED_SPAN), SHARED_SPAN, m)
        case = self.new_case(
            "shared_identifier",
            times,
            f"1 telefone em {m} clientes",
            dict.fromkeys(accounts, "member"),
        )
        value_hash = hash_identifier("phone", f"+55 21 9{case.case.id:08d}", self.cfg.pepper)
        for account, at in zip(accounts, times, strict=True):
            customer_id = self.customer_of[account]
            assert customer_id is not None
            case.identifiers.append(
                IdentifierRow(self.next_identifier_id, customer_id, "phone", value_hash, at)
            )
            self.next_identifier_id += 1


def plan_cases(entities: Entities, cfg: GeneratorConfig, rng: Random) -> list[PlantedCase]:
    sizes = {
        "cycle": [rng.randint(*CYCLE_SIZE) for _ in range(cfg.cycles)],
        "smurfing": [rng.randint(*SMURF_SOURCES) for _ in range(cfg.smurfing)],
        "burst": [rng.randint(*BURST_COUNT) for _ in range(cfg.bursts)],
        "shared_device": [rng.randint(*SHARED_SIZE) for _ in range(cfg.shared_devices)],
        "shared_identifier": [rng.randint(*SHARED_SIZE) for _ in range(cfg.shared_identifiers)],
    }
    needed = (
        sum(sizes["cycle"])
        + sum(n + 1 for n in sizes["smurfing"])
        + len(sizes["burst"])
        + sum(sizes["shared_device"])
        + sum(sizes["shared_identifier"])
    )
    planner = _Planner(entities, cfg, rng)
    if needed > len(planner.pool):
        raise ValueError(
            f"perfil com {len(planner.pool)} contas não comporta {needed} contas "
            "exigidas pelos cenários"
        )
    for k in sizes["cycle"]:
        planner.cycle(k)
    for n in sizes["smurfing"]:
        planner.smurfing(n)
    for n in sizes["burst"]:
        planner.burst(n)
    for m in sizes["shared_device"]:
        planner.shared_device(m)
    for m in sizes["shared_identifier"]:
        planner.shared_identifier(m)
    return planner.cases
