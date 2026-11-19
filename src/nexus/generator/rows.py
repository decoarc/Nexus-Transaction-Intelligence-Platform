"""Uma dataclass por tabela, com campos iguais às colunas.

Datetimes são naive em UTC (a representação gravada em DATETIME(6)).
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class CustomerRow:
    id: int
    public_id: bytes
    full_name: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class IdentifierRow:
    id: int
    customer_id: int
    type: str
    value_hash: bytes
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AccountRow:
    id: int
    public_id: bytes
    customer_id: int | None
    kind: str
    status: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DeviceRow:
    id: int
    fingerprint_hash: bytes
    platform: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AccountDeviceRow:
    account_id: int
    device_id: int
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TransferRow:
    id: int
    public_id: bytes
    source_account_id: int
    destination_account_id: int
    amount_cents: int
    status: str
    rejection_reason: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class LedgerEntryRow:
    id: int
    transfer_id: int
    account_id: int
    amount_cents: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class GroundTruthCaseRow:
    id: int
    case_type: str
    seed: int
    window_start: datetime
    window_end: datetime
    description: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class GroundTruthAccountRow:
    case_id: int
    account_id: int
    role: str
