import copy
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, insert, text

from nexus.db import schema
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.sync.catalog import TABLES, get_table
from nexus.sync.memory import InMemoryWarehouse
from nexus.sync.pipeline import sync_table
from nexus.sync.state import Watermark, read_state, write_state
from nexus.sync.verify import verify_table
from nexus.sync.warehouse import Checksum
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer
from tests.integration.factories import funded_account

pytestmark = pytest.mark.integration

QUIET: dict[str, Any] = {"lag": timedelta(0), "quiet_db": True}


def _insert_alert(conn: Connection) -> None:
    rule_id = conn.execute(
        insert(schema.risk_rules).values(
            code="teste_verify", version=1, description="regra de teste", params={}
        )
    ).lastrowid
    account_id = conn.execute(text("SELECT MIN(id) FROM accounts WHERE kind='customer'")).scalar()
    conn.execute(
        insert(schema.risk_alerts).values(
            rule_id=rule_id,
            account_id=account_id,
            window_start=datetime(2026, 1, 1),
            window_end=datetime(2026, 1, 2),
            severity="high",
        )
    )


@pytest.fixture
def synced(clean_db: Engine) -> InMemoryWarehouse:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    with clean_db.begin() as c:
        _insert_alert(c)
    wh = InMemoryWarehouse()
    for name in TABLES:
        sync_table(clean_db, wh, get_table(name), **QUIET)
    return wh


def test_verify_ok_after_sync(clean_db: Engine, synced: InMemoryWarehouse) -> None:
    for name, spec in TABLES.items():
        result = verify_table(clean_db, synced, spec)
        assert result.ok, (name, result)
        assert result.mysql.count > 0, name


def test_verify_detects_missing_row(clean_db: Engine, synced: InMemoryWarehouse) -> None:
    key = next(iter(synced.rows["transfers"]))
    del synced.rows["transfers"][key]
    result = verify_table(clean_db, synced, get_table("transfers"))
    assert result.ok is False
    assert result.mysql.count != result.warehouse.count


def test_verify_detects_duplicate(clean_db: Engine, synced: InMemoryWarehouse) -> None:
    rows = synced.rows["ledger_entries"]
    key = next(iter(rows))
    new_id = max(k[0] for k in rows) + 1
    # mesmo conteúdo, chave nova (id), dentro da marca
    clone = copy.deepcopy(rows[key])
    clone["id"] = new_id
    rows[(new_id,)] = clone
    with clean_db.begin() as c:
        write_state(
            c,
            "ledger_entries",
            watermark=Watermark(None, new_id),
            pending=None,
            rows=0,
            now=c.execute(text("SELECT NOW(6)")).scalar_one(),
        )
    result = verify_table(clean_db, synced, get_table("ledger_entries"))
    assert result.ok is False
    assert result.warehouse.count == result.mysql.count + 1


def test_verify_detects_stale_update(clean_db: Engine, synced: InMemoryWarehouse) -> None:
    with clean_db.begin() as c:
        cid = c.execute(text("SELECT MIN(id) FROM customers")).scalar_one()
        c.execute(text("UPDATE customers SET full_name = 'Outro Nome' WHERE id = :i"), {"i": cid})
        updated_at = c.execute(
            text("SELECT updated_at FROM customers WHERE id = :i"), {"i": cid}
        ).scalar_one()
        now = c.execute(text("SELECT NOW(6)")).scalar_one()
        mark = read_state(c, "customers").watermark
        write_state(
            c,
            "customers",
            watermark=Watermark(updated_at, max(cid, mark.id)),
            pending=None,
            rows=0,
            now=now,
        )
    result = verify_table(clean_db, synced, get_table("customers"))
    assert result.ok is False
    assert result.mysql.count == result.warehouse.count
    assert result.mysql.key_sum == result.warehouse.key_sum
    assert result.mysql.money_sum == result.warehouse.money_sum
    assert result.mysql.content_sum != result.warehouse.content_sum


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("ledger_entries", "account_id"),
        ("devices", "created_at"),
        ("customer_identifiers", "customer_id"),
        ("transfers", "source_account_id"),
    ],
)
def test_verify_detects_append_content_change(
    clean_db: Engine, synced: InMemoryWarehouse, table: str, column: str
) -> None:
    """Cenário do re-seed: mesma chave e mesma contagem, conteúdo de outro dataset."""
    row = synced.rows[table][min(synced.rows[table])]
    if column == "created_at":
        row[column] = row[column] + timedelta(seconds=1)
    else:
        row[column] = row[column] + 1
    result = verify_table(clean_db, synced, get_table(table))
    assert result.ok is False
    assert result.mysql.count == result.warehouse.count
    assert result.mysql.key_sum == result.warehouse.key_sum
    assert result.mysql.money_sum == result.warehouse.money_sum
    assert result.mysql.content_sum != result.warehouse.content_sum


def test_verify_append_ignores_rows_past_watermark(
    clean_db: Engine, synced: InMemoryWarehouse
) -> None:
    with clean_db.begin() as c:
        src = funded_account(c, 10_000)
        dst = funded_account(c, 10_000)
    for _ in range(2):
        post_transfer(
            clean_db,
            uuid4().hex,
            TransferRequest(
                source_account_id=src.public_id,
                destination_account_id=dst.public_id,
                amount_cents=10,
            ),
        )
    for name in ("transfers", "ledger_entries"):
        result = verify_table(clean_db, synced, get_table(name))
        assert result.ok, name


def test_verify_never_synced_table_is_empty_ok(clean_db: Engine) -> None:
    wh = InMemoryWarehouse()
    empty = Checksum(0, 0, 0, 0)
    for name in ("customers", "transfers"):
        result = verify_table(clean_db, wh, get_table(name))
        assert result.ok
        assert result.mysql == empty
        assert result.warehouse == empty
