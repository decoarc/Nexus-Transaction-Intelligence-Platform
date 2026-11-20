"""Efetivação de transferências: uma transação, travas ordenadas, idempotência (spec §6 Módulo B).

Ordem dentro da transação (ADR-003/ADR-004):
1. reservar a chave de idempotência (ou devolver a resposta já gravada);
2. resolver os UUIDs públicos e recusar contas inexistentes ou de sistema;
3. travar as duas contas com SELECT ... FOR UPDATE em ordem crescente de id;
4. decidir posted/rejected, gravar transferência, partidas e saldos;
5. gravar a resposta na linha da chave.
Erros de domínio desfazem tudo, inclusive a chave.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, insert, select, update

from nexus.db.retry import run_transaction
from nexus.db.schema import accounts, ledger_entries, transfers
from nexus.transfers.errors import AccountNotFoundError, InvalidTransferError
from nexus.transfers.idempotency import StoredResponse, claim, store_response
from nexus.transfers.models import TransferOut, TransferRequest, request_hash


@dataclass(frozen=True, slots=True)
class TransferOutcome:
    status_code: int
    body: dict[str, Any]
    replayed: bool


def utc_now() -> datetime:
    return datetime.now(UTC)


def _resolve(conn: Connection, req: TransferRequest) -> tuple[int, int]:
    wanted = [req.source_account_id, req.destination_account_id]
    rows = conn.execute(
        select(accounts.c.id, accounts.c.public_id, accounts.c.kind).where(
            accounts.c.public_id.in_([u.bytes for u in wanted])
        )
    ).all()
    by_uuid = {UUID(bytes=r.public_id): r for r in rows}
    for u in wanted:
        if u not in by_uuid:
            raise AccountNotFoundError(u)
    if any(r.kind == "system" for r in rows):
        raise InvalidTransferError("system_account")
    return by_uuid[wanted[0]].id, by_uuid[wanted[1]].id


def _decide(source: Any, destination: Any, amount: int) -> str | None:
    """Motivo de rejeição, ou None se a transferência pode ser efetivada."""
    if source.status != "active":
        return "source_inactive"
    if destination.status != "active":
        return "destination_inactive"
    if source.balance_cents < amount:
        return "insufficient_funds"
    return None


def _post(conn: Connection, key: str, req: TransferRequest, now: datetime) -> TransferOutcome:
    stored = claim(conn, key, request_hash(req), now)
    if stored is not None:
        return TransferOutcome(stored.status_code, stored.body, replayed=True)

    source_id, destination_id = _resolve(conn, req)
    locked = {
        r.id: r
        for r in conn.execute(
            select(accounts.c.id, accounts.c.status, accounts.c.balance_cents)
            .where(accounts.c.id.in_([source_id, destination_id]))
            .order_by(accounts.c.id)
            .with_for_update()
        )
    }
    reason = _decide(locked[source_id], locked[destination_id], req.amount_cents)
    status = "posted" if reason is None else "rejected"
    public_id = uuid4()
    created_at = now.replace(tzinfo=None)

    transfer_id = conn.execute(
        insert(transfers).values(
            public_id=public_id.bytes,
            source_account_id=source_id,
            destination_account_id=destination_id,
            amount_cents=req.amount_cents,
            status=status,
            rejection_reason=reason,
            created_at=created_at,
        )
    ).lastrowid

    if reason is None:
        conn.execute(
            insert(ledger_entries),
            [
                {
                    "transfer_id": transfer_id,
                    "account_id": source_id,
                    "amount_cents": -req.amount_cents,
                },
                {
                    "transfer_id": transfer_id,
                    "account_id": destination_id,
                    "amount_cents": req.amount_cents,
                },
            ],
        )
        for account_id, delta in (
            (source_id, -req.amount_cents),
            (destination_id, req.amount_cents),
        ):
            conn.execute(
                update(accounts)
                .where(accounts.c.id == account_id)
                .values(
                    balance_cents=accounts.c.balance_cents + delta,
                    version=accounts.c.version + 1,
                )
            )

    body = TransferOut(
        id=public_id,
        source_account_id=req.source_account_id,
        destination_account_id=req.destination_account_id,
        amount_cents=req.amount_cents,
        status=status,
        rejection_reason=reason,
        created_at=created_at.replace(tzinfo=UTC),
    ).model_dump(mode="json")
    status_code = 201 if reason is None else 422
    store_response(conn, key, StoredResponse(status_code, body), transfer_id=int(transfer_id))
    return TransferOutcome(status_code, body, replayed=False)


def post_transfer(
    engine: Engine,
    key: str,
    req: TransferRequest,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> TransferOutcome:
    """Efetiva (ou rejeita e registra) uma transferência de forma idempotente por `key`."""
    return run_transaction(engine, lambda conn: _post(conn, key, req, clock()))
