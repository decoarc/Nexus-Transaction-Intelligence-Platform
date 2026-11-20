"""Consultas de leitura com paginação por keyset (spec §6 Módulo B).

- Extrato: chave `ledger_entries.id` decrescente (índice `(account_id, id)`).
- Transferências: chave `(created_at, id)` decrescente. Com filtro de conta, um `UNION ALL` de
  origem e destino, para cada lado usar seu índice `(…_account_id, created_at)` em vez de um `OR`.

O cursor é opaco para o cliente: base64url de um JSON com o tipo (`e`/`t`) e a última chave.
"""

import base64
import binascii
import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Connection, Select, and_, case, or_, select, union_all

from nexus.db.schema import accounts, ledger_entries, transfers
from nexus.transfers.errors import AccountNotFoundError
from nexus.transfers.models import AccountOut, EntryOut, Page, TransferOut

TransferStatus = Literal["posted", "rejected"]


MAX_CURSOR_LENGTH = 256  # os cursores gerados têm menos de 100 caracteres


class InvalidCursorError(ValueError):
    pass


class InvalidFilterError(ValueError):
    pass


def _encode(payload: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def _decode(cursor: str, kind: str) -> dict[str, Any]:
    if len(cursor) > MAX_CURSOR_LENGTH:
        raise InvalidCursorError("cursor inválido")
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise InvalidCursorError("cursor inválido") from exc
    if not isinstance(payload, dict) or payload.get("k") != kind:
        raise InvalidCursorError("cursor inválido")
    return payload


def _entry_cursor(cursor: str) -> int:
    last_id = _decode(cursor, "e").get("id")
    if not isinstance(last_id, int) or isinstance(last_id, bool):
        raise InvalidCursorError("cursor inválido")
    return last_id


def _transfer_cursor(cursor: str) -> tuple[datetime, int]:
    payload = _decode(cursor, "t")
    last_id, at = payload.get("id"), payload.get("at")
    if not isinstance(last_id, int) or isinstance(last_id, bool) or not isinstance(at, str):
        raise InvalidCursorError("cursor inválido")
    try:
        return datetime.fromisoformat(at), last_id
    except ValueError as exc:
        raise InvalidCursorError("cursor inválido") from exc


def _naive_utc(dt: datetime) -> datetime:
    """UTC sem fuso (como no banco); datas que saem do intervalo de `datetime` são recusadas."""
    if dt.tzinfo is None:
        return dt
    try:
        return dt.astimezone(UTC).replace(tzinfo=None)
    except OverflowError as exc:
        raise InvalidFilterError("data fora do intervalo suportado") from exc


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC)


def _customer_pk(conn: Connection, account_id: UUID) -> int:
    pk = conn.scalar(
        select(accounts.c.id).where(
            accounts.c.public_id == account_id.bytes, accounts.c.kind == "customer"
        )
    )
    if pk is None:
        raise AccountNotFoundError(account_id)
    return int(pk)


def get_account(conn: Connection, account_id: UUID) -> AccountOut | None:
    row = conn.execute(
        select(accounts).where(
            accounts.c.public_id == account_id.bytes, accounts.c.kind == "customer"
        )
    ).one_or_none()
    if row is None:
        return None
    return AccountOut(
        id=UUID(bytes=row.public_id),
        kind=row.kind,
        status=row.status,
        balance_cents=row.balance_cents,
        created_at=_aware(row.created_at),
    )


def list_entries(
    conn: Connection, account_id: UUID, *, limit: int, cursor: str | None
) -> Page[EntryOut]:
    pk = _customer_pk(conn, account_id)
    e, t = ledger_entries, transfers
    counterparty = accounts.alias("cp")
    stmt = (
        select(e.c.id, e.c.amount_cents, t.c.public_id, t.c.created_at, counterparty.c.public_id)
        .join(t, t.c.id == e.c.transfer_id)
        .join(
            counterparty,
            counterparty.c.id
            == case(
                (e.c.amount_cents < 0, t.c.destination_account_id), else_=t.c.source_account_id
            ),
        )
        .where(e.c.account_id == pk)
        .order_by(e.c.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        stmt = stmt.where(e.c.id < _entry_cursor(cursor))
    rows = conn.execute(stmt).all()
    items = [
        EntryOut(
            transfer_id=UUID(bytes=r[2]),
            counterparty_account_id=UUID(bytes=r[4]),
            amount_cents=r[1],
            created_at=_aware(r[3]),
        )
        for r in rows[:limit]
    ]
    next_cursor = _encode({"k": "e", "id": rows[limit - 1][0]}) if len(rows) > limit else None
    return Page[EntryOut](items=items, next_cursor=next_cursor)


def build_transfers_query(
    *,
    account_pk: int | None,
    status: TransferStatus | None,
    created_from: datetime | None,
    created_to: datetime | None,
    limit: int,
    cursor: tuple[datetime, int] | None,
) -> Select[Any]:
    """Ids e `created_at` da página (limit + 1 linhas, para saber se há próxima)."""
    t = transfers
    filters = []
    if status is not None:
        filters.append(t.c.status == status)
    if created_from is not None:
        filters.append(t.c.created_at >= _naive_utc(created_from))
    if created_to is not None:
        filters.append(t.c.created_at < _naive_utc(created_to))
    if cursor is not None:
        at, last_id = cursor
        filters.append(or_(t.c.created_at < at, and_(t.c.created_at == at, t.c.id < last_id)))

    def side(*extra: Any) -> Select[Any]:
        return (
            select(t.c.id, t.c.created_at)
            .where(*filters, *extra)
            .order_by(t.c.created_at.desc(), t.c.id.desc())
            .limit(limit + 1)
        )

    if account_pk is None:
        return side()
    both = union_all(
        side(t.c.source_account_id == account_pk),
        side(t.c.destination_account_id == account_pk),
    ).subquery("candidates")
    return (
        select(both.c.id, both.c.created_at)
        .order_by(both.c.created_at.desc(), both.c.id.desc())
        .limit(limit + 1)
    )


def list_transfers(
    conn: Connection,
    *,
    account_id: UUID | None,
    status: TransferStatus | None,
    created_from: datetime | None,
    created_to: datetime | None,
    limit: int,
    cursor: str | None,
) -> Page[TransferOut]:
    account_pk = None if account_id is None else _customer_pk(conn, account_id)
    page = build_transfers_query(
        account_pk=account_pk,
        status=status,
        created_from=created_from,
        created_to=created_to,
        limit=limit,
        cursor=None if cursor is None else _transfer_cursor(cursor),
    ).subquery("page")
    t = transfers
    src, dst = accounts.alias("src"), accounts.alias("dst")
    rows = conn.execute(
        select(
            page.c.id,
            t.c.public_id,
            src.c.public_id.label("src_public_id"),
            dst.c.public_id.label("dst_public_id"),
            t.c.amount_cents,
            t.c.status,
            t.c.rejection_reason,
            t.c.created_at,
        )
        .select_from(page)
        .join(t, t.c.id == page.c.id)
        .join(src, src.c.id == t.c.source_account_id)
        .join(dst, dst.c.id == t.c.destination_account_id)
        .order_by(page.c.created_at.desc(), page.c.id.desc())
    ).all()
    items = [
        TransferOut(
            id=UUID(bytes=r.public_id),
            source_account_id=UUID(bytes=r.src_public_id),
            destination_account_id=UUID(bytes=r.dst_public_id),
            amount_cents=r.amount_cents,
            status=r.status,
            rejection_reason=r.rejection_reason,
            created_at=_aware(r.created_at),
        )
        for r in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = _encode({"k": "t", "at": last.created_at.isoformat(), "id": last.id})
    return Page[TransferOut](items=items, next_cursor=next_cursor)
