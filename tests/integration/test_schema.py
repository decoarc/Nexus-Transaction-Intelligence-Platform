from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError

from nexus.db.schema import metadata

pytestmark = pytest.mark.integration

NEW_UUID = "UNHEX(REPLACE(UUID(), '-', ''))"


@pytest.fixture
def seeded_minimal(clean_db: Engine) -> Iterator[Engine]:
    """1 cliente, conta system (id 1), conta customer (id 2) e uma transferência válida (id 1)."""
    with clean_db.begin() as c:
        c.execute(
            text(f"INSERT INTO customers (id, public_id, full_name) VALUES (1, {NEW_UUID}, 'Ana')")
        )
        c.execute(
            text(
                f"INSERT INTO accounts (id, public_id, customer_id, kind) VALUES "
                f"(1, {NEW_UUID}, NULL, 'system'), (2, {NEW_UUID}, 1, 'customer')"
            )
        )
        c.execute(
            text(
                "INSERT INTO transfers (id, public_id, source_account_id, destination_account_id,"
                f" amount_cents, status, created_at) VALUES (1, {NEW_UUID}, 1, 2, 100, 'posted',"
                " NOW(6))"
            )
        )
    yield clean_db


def test_upgrade_creates_all_tables(engine: Engine) -> None:
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables == set(metadata.tables)
    assert len(metadata.tables) == 15


def test_migration_matches_metadata(alembic_config: Config, engine: Engine) -> None:
    command.check(alembic_config)


def test_downgrade_drops_everything(alembic_config: Config, clean_db: Engine) -> None:
    engine = clean_db
    command.downgrade(alembic_config, "base")
    try:
        assert inspect(engine).get_table_names() == ["alembic_version"]
    finally:
        command.upgrade(alembic_config, "head")


def _transfer(source: int, dest: int, amount: int, status: str, reason: str) -> str:
    return (
        "INSERT INTO transfers (public_id, source_account_id, destination_account_id,"
        " amount_cents, status, rejection_reason, created_at) VALUES"
        f" ({NEW_UUID}, {source}, {dest}, {amount}, '{status}', {reason}, NOW(6))"
    )


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(_transfer(1, 2, 0, "posted", "NULL"), id="amount-zero"),
        pytest.param(_transfer(2, 2, 100, "posted", "NULL"), id="self-transfer"),
        pytest.param(_transfer(1, 2, 100, "rejected", "NULL"), id="rejected-without-reason"),
        pytest.param(_transfer(1, 2, 100, "posted", "'x'"), id="posted-with-reason"),
        pytest.param(_transfer(1, 2, 100, "pending", "NULL"), id="unknown-status"),
        pytest.param(
            "INSERT INTO ledger_entries (transfer_id, account_id, amount_cents, created_at)"
            " VALUES (1, 2, 0, NOW(6))",
            id="ledger-zero",
        ),
        pytest.param(
            "UPDATE accounts SET balance_cents = -1 WHERE id = 2", id="customer-negative-balance"
        ),
        pytest.param(
            f"INSERT INTO accounts (public_id, customer_id, kind) VALUES ({NEW_UUID}, NULL,"
            " 'customer')",
            id="customer-account-without-customer",
        ),
    ],
)
def test_constraints_reject_invalid_rows(seeded_minimal: Engine, stmt: str) -> None:
    with pytest.raises((IntegrityError, OperationalError)), seeded_minimal.begin() as c:
        c.execute(text(stmt))


def test_system_account_may_go_negative(seeded_minimal: Engine) -> None:
    with seeded_minimal.begin() as c:
        c.execute(text("UPDATE accounts SET balance_cents = -500 WHERE id = 1"))
        assert c.scalar(text("SELECT balance_cents FROM accounts WHERE id = 1")) == -500


def test_datetime_roundtrip_keeps_utc_and_microseconds(clean_db: Engine) -> None:
    ts = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)
    with clean_db.begin() as c:
        c.execute(text("SET time_zone = '-03:00'"))
        c.execute(
            text(
                "INSERT INTO customers (id, public_id, full_name, created_at)"
                f" VALUES (1, {NEW_UUID}, 'Ana', :ts)"
            ),
            {"ts": ts.replace(tzinfo=None)},
        )
        back = c.scalar(text("SELECT created_at FROM customers WHERE id = 1"))
        c.execute(text("SET time_zone = '+00:00'"))
    assert back.replace(tzinfo=UTC) == ts


def test_utf8mb4_roundtrip(clean_db: Engine) -> None:
    name = "João Ñúñez 😀"
    with clean_db.begin() as c:
        c.execute(
            text(f"INSERT INTO customers (id, public_id, full_name) VALUES (1, {NEW_UUID}, :n)"),
            {"n": name},
        )
        assert c.scalar(text("SELECT full_name FROM customers WHERE id = 1")) == name
