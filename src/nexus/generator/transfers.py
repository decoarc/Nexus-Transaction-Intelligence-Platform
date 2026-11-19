"""Depósito inicial, transferências legítimas (ruído) e o ledger em memória que as valida.

O ledger aplica as mesmas regras do banco (ADR-003): partidas dobradas que somam zero e
saldo nunca negativo, exceto na conta system. Uma tentativa sem saldo vira `rejected`.
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from random import Random
from types import MappingProxyType

from nexus.generator.config import GeneratorConfig
from nexus.generator.entities import Entities, new_public_id
from nexus.generator.rows import LedgerEntryRow, TransferRow

FUNDING_MEDIAN_CENTS = 2_000_00
LEGIT_MEDIAN_CENTS = 150_00
LEGIT_MAX_CENTS = 20_000_00
OVERDRAW_RANGE_CENTS = (500_000_00, 1_000_000_00)
DAY_MICROSECONDS = 86_400 * 1_000_000


class Ledger:
    def __init__(self, system_account_id: int) -> None:
        self._system = system_account_id
        self._balances: dict[int, int] = defaultdict(int)
        self._next_entry_id = 1

    @property
    def balances(self) -> Mapping[int, int]:
        return MappingProxyType(self._balances)

    def post(
        self, transfer_id: int, source: int, dest: int, amount: int, at: datetime
    ) -> list[LedgerEntryRow] | None:
        """Aplica a transferência e devolve as duas partidas, ou None se faltar saldo."""
        if source != self._system and self._balances[source] < amount:
            return None
        self._balances[source] -= amount
        self._balances[dest] += amount
        debit = LedgerEntryRow(self._next_entry_id, transfer_id, source, -amount, at)
        credit = LedgerEntryRow(self._next_entry_id + 1, transfer_id, dest, amount, at)
        self._next_entry_id += 2
        return [debit, credit]


@dataclass(frozen=True)
class PlannedTransfer:
    at: datetime
    source: int
    dest: int
    amount_cents: int
    case_tag: str | None


def _lognormal_cents(rng: Random, median: int, sigma: float) -> int:
    return max(1, round(rng.lognormvariate(math.log(median), sigma)))


def funding_transfers(
    entities: Entities, cfg: GeneratorConfig, extra: Mapping[int, int], rng: Random
) -> list[PlannedTransfer]:
    """Um depósito da conta system para cada conta de cliente, no instante inicial."""
    return [
        PlannedTransfer(
            cfg.start_naive,
            entities.system_account_id,
            account.id,
            _lognormal_cents(rng, FUNDING_MEDIAN_CENTS, 0.8) + extra.get(account.id, 0),
            None,
        )
        for account in entities.customer_accounts
    ]


def legit_transfers_for_day(
    day: int,
    entities: Entities,
    cfg: GeneratorConfig,
    rng: Random,
    *,
    blocked: Mapping[int, tuple[datetime, datetime]] | None = None,
) -> list[PlannedTransfer]:
    """Ruído legítimo; uma fração `rejected_ratio` tenta de propósito um valor sem saldo.

    `blocked` mapeia conta -> intervalo em que ela não origina ruído (a janela do cenário,
    do aporte ao último envio), para que o ruído não consuma o dinheiro do cenário.
    """
    blocked = blocked or {}
    ids = [a.id for a in entities.customer_accounts]
    day_start = cfg.start_naive + timedelta(days=day)
    planned = []
    for _ in range(cfg.transfers_per_day):
        at = day_start + timedelta(microseconds=rng.randrange(DAY_MICROSECONDS))
        source = rng.choice(ids)
        while source in blocked and blocked[source][0] <= at <= blocked[source][1]:
            source = rng.choice(ids)
        dest = rng.choice(ids)
        while dest == source:
            dest = rng.choice(ids)
        if rng.random() < cfg.rejected_ratio:
            amount = rng.randrange(*OVERDRAW_RANGE_CENTS)
        else:
            amount = min(_lognormal_cents(rng, LEGIT_MEDIAN_CENTS, 1.0), LEGIT_MAX_CENTS)
        planned.append(PlannedTransfer(at, source, dest, amount, None))
    return planned


def materialize(
    planned: Iterable[PlannedTransfer], ledger: Ledger, next_id: Iterator[int], rng: Random
) -> tuple[list[TransferRow], list[LedgerEntryRow]]:
    """Ordena por instante (estável), atribui ids crescentes e aplica no ledger."""
    transfers: list[TransferRow] = []
    entries: list[LedgerEntryRow] = []
    for p in sorted(planned, key=lambda p: p.at):
        tid = next(next_id)
        posted = ledger.post(tid, p.source, p.dest, p.amount_cents, p.at)
        status, reason = ("posted", None) if posted else ("rejected", "insufficient_funds")
        transfers.append(
            TransferRow(
                tid, new_public_id(rng), p.source, p.dest, p.amount_cents, status, reason, p.at
            )
        )
        entries.extend(posted or [])
    return transfers, entries
