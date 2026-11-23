from datetime import datetime

import pytest
from sqlalchemy import Engine, text

from nexus.sync.state import (
    Snapshot,
    SyncState,
    Watermark,
    claim_state,
    clear_state,
    read_state,
    write_state,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 2, 1, 12)


def test_read_state_without_row_is_zero(clean_db: Engine) -> None:
    with clean_db.connect() as conn:
        state = read_state(conn, "transfers")
    assert state.watermark == Watermark(None, 0, 0)
    assert state.pending is None
    assert state.rows_synced == 0
    assert state.stored is False


def test_write_then_read_roundtrip(clean_db: Engine) -> None:
    wm = Watermark(datetime(2026, 1, 2, 3, 4, 5, 678901), 7, 9)
    snap = Snapshot(42, datetime(2026, 1, 3))
    with clean_db.begin() as conn:
        write_state(conn, "account_devices", watermark=wm, pending=snap, rows=3, now=NOW)
    with clean_db.connect() as conn:
        state = read_state(conn, "account_devices")
    assert state == SyncState(watermark=wm, pending=snap, last_run_at=NOW, rows_synced=3)


def test_rows_synced_accumulates(clean_db: Engine) -> None:
    wm = Watermark(None, 5)
    with clean_db.begin() as conn:
        write_state(conn, "transfers", watermark=wm, pending=None, rows=10, now=NOW)
        write_state(conn, "transfers", watermark=wm, pending=None, rows=5, now=NOW)
    with clean_db.connect() as conn:
        assert read_state(conn, "transfers").rows_synced == 15


def test_pending_can_be_cleared(clean_db: Engine) -> None:
    wm = Watermark(None, 5)
    with clean_db.begin() as conn:
        write_state(conn, "transfers", watermark=wm, pending=Snapshot(9, NOW), rows=1, now=NOW)
        write_state(conn, "transfers", watermark=wm, pending=None, rows=0, now=NOW)
    with clean_db.connect() as conn:
        row = conn.execute(
            text("SELECT pending_max_id, pending_at FROM sync_state WHERE table_name='transfers'")
        ).one()
    assert row == (None, None)


def test_claim_state_creates_row_without_run(clean_db: Engine) -> None:
    with clean_db.begin() as conn:
        claim_state(conn, "transfers")
        claim_state(conn, "transfers")  # idempotente
    with clean_db.connect() as conn:
        state = read_state(conn, "transfers")
    assert state.stored is True
    assert state.watermark == Watermark(None, 0, 0)
    assert state.last_run_at is None
    assert state.pending is None


def test_claim_state_keeps_existing_mark(clean_db: Engine) -> None:
    wm = Watermark(None, 5)
    with clean_db.begin() as conn:
        write_state(conn, "transfers", watermark=wm, pending=None, rows=5, now=NOW)
        claim_state(conn, "transfers")
    with clean_db.connect() as conn:
        assert read_state(conn, "transfers").watermark == wm


def test_clear_state_only_given_tables(clean_db: Engine) -> None:
    wm = Watermark(None, 5)
    with clean_db.begin() as conn:
        for t in ("transfers", "devices"):
            write_state(conn, t, watermark=wm, pending=None, rows=5, now=NOW)
        clear_state(conn, ["transfers"])
    with clean_db.connect() as conn:
        assert read_state(conn, "transfers").stored is False
        assert read_state(conn, "devices").watermark == wm
