"""Contratos de entrada e saída das transferências."""

import hashlib
import json
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_AMOUNT_CENTS = 10**12  # R$ 10 bilhões: bem abaixo do limite de BIGINT


class TransferRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_account_id: UUID
    destination_account_id: UUID
    amount_cents: int = Field(strict=True, gt=0, le=MAX_AMOUNT_CENTS)

    @model_validator(mode="after")
    def _distinct_accounts(self) -> Self:
        if self.source_account_id == self.destination_account_id:
            raise ValueError("origem e destino devem ser contas diferentes")
        return self


class TransferOut(BaseModel):
    id: UUID
    source_account_id: UUID
    destination_account_id: UUID
    amount_cents: int
    status: Literal["posted", "rejected"]
    rejection_reason: str | None
    created_at: datetime


def request_hash(req: TransferRequest) -> bytes:
    """SHA-256 do pedido em JSON canônico (chaves ordenadas, sem espaços)."""
    canonical = json.dumps(req.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).digest()


class AccountOut(BaseModel):
    id: UUID
    kind: str
    status: str
    balance_cents: int
    created_at: datetime


class EntryOut(BaseModel):
    """Partida do extrato: valor com sinal (negativo = saída) e a conta do outro lado."""

    transfer_id: UUID
    counterparty_account_id: UUID
    amount_cents: int
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None
