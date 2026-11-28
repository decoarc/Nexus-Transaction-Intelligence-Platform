"""Dados construídos à mão para testar as regras de risco, coerentes com o ledger."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, insert, select, update

from nexus.db import schema
from nexus.risk.catalog import sync_catalog
from nexus.risk.model import Evidence, Hit
from nexus.risk.persist import persist_hits
from tests.integration.factories import SYSTEM_ACCOUNT_ID, system_account_public_id


def customer(conn: Connection) -> int:
    return int(
        conn.execute(
            insert(schema.customers).values(public_id=uuid4().bytes, full_name="Cliente")
        ).lastrowid
    )


FUNDED_AT = datetime(2025, 1, 1)
T = datetime(2026, 1, 3, 10)


def account(
    conn: Connection,
    customer_id: int | None = None,
    *,
    balance: int = 1_000_000_00,
    created_at: datetime = FUNDED_AT,
) -> int:
    """Conta de cliente já financiada pela conta system (que as regras ignoram)."""
    system_account_public_id(conn)
    owner = customer(conn) if customer_id is None else customer_id
    account_id = int(
        conn.execute(
            insert(schema.accounts).values(
                public_id=uuid4().bytes,
                customer_id=owner,
                kind="customer",
                created_at=created_at,
            )
        ).lastrowid
    )
    if balance > 0:
        fund(conn, account_id, balance, FUNDED_AT)
    return account_id


def transfer(
    conn: Connection,
    src: int,
    dst: int,
    at: datetime,
    amount: int = 10_00,
    status: str = "posted",
) -> int:
    """Grava a transferência; se `posted`, também as partidas e os saldos (a origem pode ficar
    negativa só se for a conta system — os testes financiam a origem antes quando precisam)."""
    system_account_public_id(conn)
    transfer_id = int(
        conn.execute(
            insert(schema.transfers).values(
                public_id=uuid4().bytes,
                source_account_id=src,
                destination_account_id=dst,
                amount_cents=amount,
                status=status,
                rejection_reason=None if status == "posted" else "insufficient_funds",
                created_at=at,
            )
        ).lastrowid
    )
    if status == "posted":
        conn.execute(
            insert(schema.ledger_entries),
            [
                {"transfer_id": transfer_id, "account_id": src, "amount_cents": -amount},
                {"transfer_id": transfer_id, "account_id": dst, "amount_cents": amount},
            ],
        )
        a = schema.accounts
        for account_id, delta in ((src, -amount), (dst, amount)):
            conn.execute(
                update(a)
                .where(a.c.id == account_id)
                .values(balance_cents=a.c.balance_cents + delta)
            )
    return transfer_id


def fund(conn: Connection, account_id: int, amount: int, at: datetime) -> int:
    """Depósito vindo da conta system (as regras ignoram essas transferências)."""
    return transfer(conn, SYSTEM_ACCOUNT_ID, account_id, at, amount)


def device(conn: Connection) -> int:
    return int(
        conn.execute(
            insert(schema.devices).values(fingerprint_hash=uuid4().bytes * 2, platform="android")
        ).lastrowid
    )


def link_device(conn: Connection, account_id: int, device_id: int, first_seen: datetime) -> None:
    conn.execute(
        insert(schema.account_devices).values(
            account_id=account_id,
            device_id=device_id,
            first_seen_at=first_seen,
            last_seen_at=first_seen,
        )
    )


def identifier(
    conn: Connection, customer_id: int, type: str, value_hash: bytes, created_at: datetime
) -> int:
    return int(
        conn.execute(
            insert(schema.customer_identifiers).values(
                customer_id=customer_id, type=type, value_hash=value_hash, created_at=created_at
            )
        ).lastrowid
    )


def ground_truth_case(conn: Connection, case_type: str, members: dict[int, str]) -> None:
    """Cenário de gabarito escrito à mão; `members` mapeia conta para papel."""
    case_id = conn.execute(
        insert(schema.ground_truth_cases).values(
            case_type=case_type,
            seed=1,
            window_start=T,
            window_end=T,
            description="caso de teste",
        )
    ).lastrowid
    conn.execute(
        insert(schema.ground_truth_case_accounts),
        [{"case_id": case_id, "account_id": a, "role": r} for a, r in members.items()],
    )


def alerts(conn: Connection, code: str, accounts: list[int], at: datetime = T) -> None:
    """Grava um alerta de risco baixo da regra `code` para cada conta."""
    rule_id = sync_catalog(conn)[code]
    persist_hits(conn, rule_id, [Hit(a, at, "low") for a in accounts])


def alert_with_evidence(
    conn: Connection,
    code: str,
    account_id: int,
    evidence: Sequence[Evidence],
    details: dict[str, Any] | None,
    at: datetime = T,
) -> int:
    """Grava um alerta da regra `code` com a evidência dada e devolve o `id` do alerta."""
    rule_id = sync_catalog(conn)[code]
    hit = Hit(account_id, at, "low", tuple(evidence), details)
    persist_hits(conn, rule_id, [hit])
    alert_id = conn.scalar(
        select(schema.risk_alerts.c.id).where(
            schema.risk_alerts.c.rule_id == rule_id,
            schema.risk_alerts.c.account_id == account_id,
        )
    )
    assert alert_id is not None
    return int(alert_id)


def public_id(conn: Connection, table: str, id: int) -> UUID:
    """`public_id` de uma linha (`accounts`, `transfers`, `customers`)."""
    t = schema.metadata.tables[table]
    return UUID(bytes=conn.scalar(select(t.c.public_id).where(t.c.id == id)))
