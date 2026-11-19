"""Monta o dataset completo a partir da config: entidades, casos plantados e transferências.

Cada etapa usa seu próprio Random semeado por texto (determinístico entre processos), então
as transferências podem ser regeneradas dia a dia sem guardar 10M de linhas em memória.
"""

import itertools
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from random import Random
from typing import Any

from nexus.generator.config import GeneratorConfig
from nexus.generator.entities import Entities, generate_entities
from nexus.generator.rows import (
    AccountDeviceRow,
    AccountRow,
    CustomerRow,
    DeviceRow,
    GroundTruthAccountRow,
    GroundTruthCaseRow,
    IdentifierRow,
    LedgerEntryRow,
    TransferRow,
)
from nexus.generator.scenarios import PlantedCase, plan_cases
from nexus.generator.transfers import (
    Ledger,
    PlannedTransfer,
    funding_transfers,
    legit_transfers_for_day,
    materialize,
)


@dataclass
class Dataset:
    cfg: GeneratorConfig
    system_account_id: int
    customers: list[CustomerRow]
    identifiers: list[IdentifierRow]
    accounts: list[AccountRow]
    devices: list[DeviceRow]
    account_devices: list[AccountDeviceRow]
    ground_truth_cases: list[GroundTruthCaseRow]
    ground_truth_case_accounts: list[GroundTruthAccountRow]
    planted: list[PlantedCase] = field(repr=False)
    entities: Entities = field(repr=False, default_factory=Entities)

    def rows(self) -> dict[str, list[Any]]:
        """Linhas de todas as tabelas, exceto transfers e ledger_entries, em ordem de FK."""
        return {
            "customers": self.customers,
            "customer_identifiers": self.identifiers,
            "accounts": self.accounts,
            "devices": self.devices,
            "account_devices": self.account_devices,
            "ground_truth_cases": self.ground_truth_cases,
            "ground_truth_case_accounts": self.ground_truth_case_accounts,
        }


TOPUP_LEAD_MICROSECONDS = (3_600 * 1_000_000, 6 * 3_600 * 1_000_000)


def _rng(cfg: GeneratorConfig, stage: str) -> Random:
    return Random(f"{cfg.seed}:{stage}")


def build_dataset(cfg: GeneratorConfig) -> Dataset:
    entities = generate_entities(cfg, _rng(cfg, "entities"))
    planted = plan_cases(entities, cfg, _rng(cfg, "cases"))
    return Dataset(
        cfg=cfg,
        system_account_id=entities.system_account_id,
        customers=entities.customers,
        identifiers=entities.identifiers + [i for p in planted for i in p.identifiers],
        accounts=entities.accounts,
        devices=entities.devices + [d for p in planted for d in p.devices],
        account_devices=entities.account_devices + [a for p in planted for a in p.account_devices],
        ground_truth_cases=[p.case for p in planted],
        ground_truth_case_accounts=[m for p in planted for m in p.members],
        planted=planted,
        entities=entities,
    )


def iter_transfer_batches(
    ds: Dataset,
) -> Iterator[tuple[list[TransferRow], list[LedgerEntryRow]]]:
    """Um lote por dia simulado; o depósito inicial vai no lote do dia 0."""
    cfg = ds.cfg
    rng = _rng(cfg, "transfers")
    entities = ds.entities
    # Depósito inicial primeiro: mesma distribuição para todas as contas, sem inflar as do cenário.
    funding = funding_transfers(entities, cfg, {}, rng)
    by_day: dict[int, list[PlannedTransfer]] = defaultdict(list)

    def schedule(t: PlannedTransfer) -> None:
        by_day[(t.at - cfg.start_naive) // timedelta(days=1)].append(t)

    # O dinheiro de cada conta remetente chega num aporte de 1 a 6 h antes do primeiro envio
    # (nunca antes do início), e a conta não origina ruído do aporte até o último envio.
    sends: dict[int, list[PlannedTransfer]] = defaultdict(list)
    for case in ds.planted:
        for t in case.transfers:
            sends[t.source].append(t)
    blocked: dict[int, tuple[datetime, datetime]] = {}
    for account in sorted(sends):
        first = min(t.at for t in sends[account])
        last = max(t.at for t in sends[account])
        lead = timedelta(microseconds=rng.randrange(*TOPUP_LEAD_MICROSECONDS))
        topup_at = max(cfg.start_naive, first - lead)
        total = sum(t.amount_cents for t in sends[account])
        schedule(PlannedTransfer(topup_at, ds.system_account_id, account, total, "topup"))
        blocked[account] = (topup_at, last)
    for case in ds.planted:
        for t in case.transfers:
            schedule(t)

    ledger = Ledger(ds.system_account_id)
    next_id = itertools.count(1)
    for day in range(cfg.days):
        planned = list(funding) if day == 0 else []
        planned += legit_transfers_for_day(day, entities, cfg, rng, blocked=blocked)
        planned += by_day[day]
        yield materialize(planned, ledger, next_id, rng)
