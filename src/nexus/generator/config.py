from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

DEFAULT_START = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class GeneratorConfig:
    seed: int
    days: int
    customers: int
    transfers_per_day: int
    cycles: int
    smurfing: int
    bursts: int
    shared_devices: int
    shared_identifiers: int
    pepper: str = field(repr=False)
    start: datetime = DEFAULT_START
    rejected_ratio: float = 0.02

    def __post_init__(self) -> None:
        if self.start.utcoffset() != timedelta(0):
            raise ValueError("start deve ser um datetime aware em UTC")
        if self.days < 1 or self.customers < 2 or self.transfers_per_day < 0:
            raise ValueError("exigido: days >= 1, customers >= 2 e transfers_per_day >= 0")

    @property
    def start_naive(self) -> datetime:
        """Início da simulação na representação do banco (naive UTC)."""
        return self.start.replace(tzinfo=None)


_ONE_EACH = {"cycles": 1, "smurfing": 1, "bursts": 1, "shared_devices": 1, "shared_identifiers": 1}


def _scenarios(n: int) -> dict[str, int]:
    return {k: n for k in _ONE_EACH}


PROFILES: dict[str, dict[str, Any]] = {
    "tiny": {"customers": 200, "days": 7, "transfers_per_day": 50, **_ONE_EACH},
    "small": {"customers": 2_000, "days": 30, "transfers_per_day": 333, **_scenarios(5)},
    "medium": {"customers": 50_000, "days": 90, "transfers_per_day": 11_111, **_scenarios(50)},
    "large": {"customers": 300_000, "days": 180, "transfers_per_day": 55_556, **_scenarios(200)},
}


def config_for(profile: str, seed: int, pepper: str) -> GeneratorConfig:
    if profile not in PROFILES:
        raise ValueError(f"perfil desconhecido: {profile!r}; opções: {', '.join(PROFILES)}")
    return GeneratorConfig(seed=seed, pepper=pepper, **PROFILES[profile])
