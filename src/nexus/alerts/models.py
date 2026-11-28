"""Contratos de saída do dashboard."""

from typing import Any, Literal

from pydantic import BaseModel


class StatsOut(BaseModel):
    customer_accounts: int
    transfers: int
    alerts: int


class RuleOut(BaseModel):
    code: str
    version: int
    description: str
    params: dict[str, Any]
    alerts: int
    unit: Literal["account", "customer"]
    precision: float | None
    recall: float | None
