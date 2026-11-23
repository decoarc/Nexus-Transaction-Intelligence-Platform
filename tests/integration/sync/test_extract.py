from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pyarrow.parquet as pq
import pytest
from sqlalchemy import Engine, insert, text

from nexus.db import schema
from nexus.sync.catalog import get_table
from nexus.sync.extract import Batch, extract
from nexus.sync.state import Watermark
from tests.integration.factories import funded_account

pytestmark = pytest.mark.integration

START = Watermark(None, 0)


def _run(engine: Engine, table: str, out: Path, **kw: Any) -> list[Batch]:
    args: dict[str, Any] = {
        "after": START,
        "until_id": None,
        "cutoff": None,
        "batch_size": 100,
        "max_rows": None,
        "out_dir": out,
    } | kw
    with engine.connect() as conn:
        return extract(conn, get_table(table), **args)


def _rows(batches: list[Batch]) -> list[dict[str, Any]]:
    return [r for b in batches for r in pq.read_table(b.path).to_pylist()]


def _five_transfers(engine: Engine) -> None:
    with engine.begin() as c:
        for _ in range(5):
            funded_account(c, 1000)


def test_extract_append_in_batches(clean_db: Engine, tmp_path: Path) -> None:
    _five_transfers(clean_db)
    batches = _run(clean_db, "transfers", tmp_path, batch_size=2)
    assert [b.rows for b in batches] == [2, 2, 1]
    assert [r["id"] for r in _rows(batches)] == [1, 2, 3, 4, 5]
    assert batches[-1].last.id == 5


def test_extract_respects_after_and_until(clean_db: Engine, tmp_path: Path) -> None:
    _five_transfers(clean_db)
    batches = _run(clean_db, "transfers", tmp_path, after=Watermark(None, 2), until_id=4)
    assert [r["id"] for r in _rows(batches)] == [3, 4]


def test_extract_max_rows_stops_early(clean_db: Engine, tmp_path: Path) -> None:
    _five_transfers(clean_db)
    batches = _run(clean_db, "transfers", tmp_path, batch_size=2, max_rows=3)
    assert sum(b.rows for b in batches) == 3
    assert batches[-1].last.id == 3


def test_extract_mutable_ties_at_batch_boundary(clean_db: Engine, tmp_path: Path) -> None:
    with clean_db.begin() as c:
        for _ in range(5):
            funded_account(c, 0)
        c.execute(text("UPDATE accounts SET status=status, updated_at='2026-01-01 00:00:00'"))
    batches = _run(clean_db, "accounts", tmp_path, batch_size=2)
    ids = [r["id"] for r in _rows(batches)]
    assert sorted(ids) == [1, 2, 3, 4, 5, 6]
    assert len(ids) == len(set(ids))


def test_extract_mutable_cutoff(clean_db: Engine, tmp_path: Path) -> None:
    with clean_db.begin() as c:
        for _ in range(2):
            funded_account(c, 0)
        c.execute(text("UPDATE accounts SET updated_at='2026-01-01 00:00:00'"))
        c.execute(text("UPDATE accounts SET updated_at='2026-06-01 00:00:00' WHERE id = 3"))
    cutoff = datetime(2026, 3, 1)
    ids = [r["id"] for r in _rows(_run(clean_db, "accounts", tmp_path, cutoff=cutoff))]
    assert sorted(ids) == [1, 2]


def test_extract_preserves_nulls_text_and_bytes(clean_db: Engine, tmp_path: Path) -> None:
    public_id = uuid4()
    fingerprint = bytes(range(32))
    with clean_db.begin() as c:
        funded_account(c, 500)
        c.execute(
            insert(schema.customers).values(public_id=uuid4().bytes, full_name="Zoë Ångström 🚀")
        )
        c.execute(insert(schema.devices).values(fingerprint_hash=fingerprint, platform="web"))
        c.execute(
            insert(schema.transfers).values(
                public_id=public_id.bytes,
                source_account_id=2,
                destination_account_id=1,
                amount_cents=10,
                status="rejected",
                rejection_reason="insufficient_funds",
                created_at=datetime(2026, 1, 1),
            )
        )
    accounts = {r["id"]: r for r in _rows(_run(clean_db, "accounts", tmp_path / "a"))}
    assert accounts[1]["customer_id"] is None
    assert accounts[2]["customer_id"] is not None
    transfers = _rows(_run(clean_db, "transfers", tmp_path / "t"))
    assert transfers[0]["rejection_reason"] is None
    assert transfers[-1]["rejection_reason"] == "insufficient_funds"
    assert transfers[-1]["public_id"] == str(public_id)
    UUID(transfers[-1]["public_id"])
    assert transfers[-1]["created_at"] == datetime(2026, 1, 1, tzinfo=UTC)
    customers = _rows(_run(clean_db, "customers", tmp_path / "c"))
    assert customers[-1]["full_name"] == "Zoë Ångström 🚀"
    devices = _rows(_run(clean_db, "devices", tmp_path / "d"))
    assert devices[0]["fingerprint_hash"] == fingerprint


def test_extract_empty_returns_no_batches(clean_db: Engine, tmp_path: Path) -> None:
    assert _run(clean_db, "transfers", tmp_path) == []
    assert _run(clean_db, "accounts", tmp_path) == []
