"""Contas de teste financiadas pelo ledger, sempre coerentes com `check_ledger`."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import Connection, insert, select, update

from nexus.db import schema

SYSTEM_ACCOUNT_ID = 1
_FUNDED_AT = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class AccountRef:
    id: int
    public_id: UUID


def system_account_public_id(conn: Connection) -> UUID:
    a = schema.accounts
    found = conn.scalar(select(a.c.public_id).where(a.c.id == SYSTEM_ACCOUNT_ID))
    if found is None:
        public_id = uuid4()
        conn.execute(
            insert(a).values(id=SYSTEM_ACCOUNT_ID, public_id=public_id.bytes, kind="system")
        )
        return public_id
    return UUID(bytes=found)


def funded_account(conn: Connection, balance_cents: int, *, status: str = "active") -> AccountRef:
    system_account_public_id(conn)
    customer_id = conn.execute(
        insert(schema.customers).values(public_id=uuid4().bytes, full_name="Cliente de Teste")
    ).lastrowid
    public_id = uuid4()
    account_id = conn.execute(
        insert(schema.accounts).values(
            public_id=public_id.bytes, customer_id=customer_id, kind="customer"
        )
    ).lastrowid
    if balance_cents > 0:
        transfer_id = conn.execute(
            insert(schema.transfers).values(
                public_id=uuid4().bytes,
                source_account_id=SYSTEM_ACCOUNT_ID,
                destination_account_id=account_id,
                amount_cents=balance_cents,
                status="posted",
                created_at=_FUNDED_AT,
            )
        ).lastrowid
        conn.execute(
            insert(schema.ledger_entries),
            [
                {
                    "transfer_id": transfer_id,
                    "account_id": SYSTEM_ACCOUNT_ID,
                    "amount_cents": -balance_cents,
                },
                {
                    "transfer_id": transfer_id,
                    "account_id": account_id,
                    "amount_cents": balance_cents,
                },
            ],
        )
        a = schema.accounts
        conn.execute(
            update(a)
            .where(a.c.id == SYSTEM_ACCOUNT_ID)
            .values(balance_cents=a.c.balance_cents - balance_cents)
        )
        conn.execute(update(a).where(a.c.id == account_id).values(balance_cents=balance_cents))
    if status != "active":
        conn.execute(
            update(schema.accounts).where(schema.accounts.c.id == account_id).values(status=status)
        )
    return AccountRef(int(account_id), public_id)


def all_pages(client: TestClient, url: str, **params: Any) -> list[list[dict[str, Any]]]:
    """Percorre a listagem paginada seguindo `next_cursor`, uma lista de itens por página."""
    pages = []
    cursor = None
    while True:
        query = dict(params) | ({"cursor": cursor} if cursor else {})
        r = client.get(url, params=query)
        assert r.status_code == 200, r.text
        pages.append(r.json()["items"])
        cursor = r.json()["next_cursor"]
        if cursor is None:
            return pages
