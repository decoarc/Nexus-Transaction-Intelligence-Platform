"""Contratos de saída do dashboard."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from nexus.risk.truth import TruthState

AlertStatus = Literal["open", "investigating", "dismissed", "confirmed"]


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


class GroundTruthOut(BaseModel):
    state: TruthState
    case_type: str | None
    role: str | None


class AlertOut(BaseModel):
    id: int
    rule: str
    account_id: UUID
    window_start: datetime
    window_end: datetime
    severity: Literal["low", "medium", "high"]
    status: AlertStatus
    ground_truth: GroundTruthOut | None
