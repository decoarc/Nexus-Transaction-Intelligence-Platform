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


class TransferRef(BaseModel):
    id: UUID
    source_account_id: UUID
    destination_account_id: UUID
    amount_cents: int
    created_at: datetime


class EvidenceOut(BaseModel):
    type: Literal["transfer", "path", "device", "identifier", "account"]
    transfers: list[TransferRef] = []
    accounts: list[UUID] = []
    device: str | None = None
    identifier_type: str | None = None
    group_customers: int | None = None
    summary: dict[str, int] | None = None


class AlertDetail(AlertOut):
    rule_description: str
    rule_version: int
    params: dict[str, Any]
    evidence: list[EvidenceOut]


NodeType = Literal["Account", "Customer", "Device", "Identifier"]
EdgeType = Literal["Transfers", "Owns", "Uses", "HasIdentifier"]


class GraphNode(BaseModel):
    id: str
    type: NodeType
    label: str
    highlight: bool


class GraphEdge(BaseModel):
    source: str
    target: str
    type: EdgeType
    highlight: bool
    count: int | None = None
    sum_cents: int | None = None


class AlertGraph(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool
    total_nodes: int


class AlertNotFoundError(LookupError):
    def __init__(self, alert_id: int) -> None:
        super().__init__(f"alerta {alert_id} não encontrado")
