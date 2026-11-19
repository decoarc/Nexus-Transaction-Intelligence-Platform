"""Tipos comuns às regras de risco (spec §6 Módulo C)."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Connection

EvidenceType = Literal["transfer", "account", "device", "identifier", "path"]
Severity = Literal["low", "medium", "high"]


@dataclass(frozen=True, slots=True)
class Period:
    """Intervalo `[start, end)` em UTC sem fuso (como no banco)."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValueError("o período usa datas UTC sem fuso")
        if self.start > self.end:
            raise ValueError("o início do período é posterior ao fim")

    @property
    def is_empty(self) -> bool:
        return self.start == self.end


@dataclass(frozen=True, slots=True)
class Evidence:
    type: EvidenceType
    ref_id: int | None
    details: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Hit:
    """Uma conta que a regra considera suspeita, e o fato (gatilho) que a fez disparar."""

    account_id: int
    trigger_at: datetime
    severity: Severity
    evidence: tuple[Evidence, ...] = ()
    details: dict[str, Any] | None = field(default=None)


@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str
    version: int
    description: str
    params: dict[str, Any]


RuleFn = Callable[[Connection, Mapping[str, Any], Period], list[Hit]]


def day_window(at: datetime) -> tuple[datetime, datetime]:
    """Janela do alerta: o dia UTC do gatilho."""
    start = at.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def severity_by_ratio(value: float, threshold: float) -> Severity:
    """`high` a partir de 2x o limite, `medium` a partir de 1,5x, senão `low`."""
    if value >= 2 * threshold:
        return "high"
    if value >= 1.5 * threshold:
        return "medium"
    return "low"


def first_per_account_day(hits: Iterable[Hit]) -> list[Hit]:
    """Um hit por (conta, dia): o de gatilho mais cedo. Ordenado por gatilho e conta."""
    chosen: dict[tuple[int, datetime], Hit] = {}
    for hit in hits:
        key = (hit.account_id, day_window(hit.trigger_at)[0])
        if key not in chosen or hit.trigger_at < chosen[key].trigger_at:
            chosen[key] = hit
    return sorted(chosen.values(), key=lambda h: (h.trigger_at, h.account_id))
