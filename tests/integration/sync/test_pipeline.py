import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, insert, text

from nexus.db import schema
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.sync import pipeline
from nexus.sync.catalog import TABLES, get_table
from nexus.sync.memory import InMemoryWarehouse
from nexus.sync.pipeline import (
    SyncBusyError,
    SyncResult,
    SyncTargetNotEmptyError,
    UnsafeLagError,
    sync_table,
)
from nexus.sync.state import Watermark, read_state, write_state
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer
from tests.integration.factories import AccountRef, funded_account

pytestmark = pytest.mark.integration

QUIET: dict[str, Any] = {"lag": timedelta(0), "quiet_db": True}
LAG = timedelta(minutes=5)


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one())


def _max_id(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.execute(text(f"SELECT COALESCE(MAX(id), 0) FROM `{table}`")).scalar_one())


def _state_wm(engine: Engine, table: str) -> Watermark:
    with engine.connect() as c:
        return read_state(c, table).watermark


def _sync(engine: Engine, wh: InMemoryWarehouse, table: str, **kw: Any) -> SyncResult:
    return sync_table(engine, wh, get_table(table), **kw)


def _accounts(engine: Engine, n: int, balance: int = 10_000) -> list[AccountRef]:
    with engine.begin() as c:
        return [funded_account(c, balance) for _ in range(n)]


def _transfer(engine: Engine, source: AccountRef, dest: AccountRef, amount: int = 10) -> None:
    req = TransferRequest(
        source_account_id=source.public_id,
        destination_account_id=dest.public_id,
        amount_cents=amount,
    )
    post_transfer(engine, uuid4().hex, req)


def _insert_alert(conn: Connection) -> None:
    rule_id = conn.execute(
        insert(schema.risk_rules).values(
            code="teste_sync", version=1, description="regra de teste", params={}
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


def test_first_sync_quiet_copies_everything(clean_db: Engine) -> None:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    with clean_db.begin() as c:
        _insert_alert(c)
    wh = InMemoryWarehouse()
    for name in TABLES:
        result = _sync(clean_db, wh, name, **QUIET)
        mysql_count = _count(clean_db, name)
        assert mysql_count > 0, name
        assert result.rows == mysql_count, name
        assert len(wh.rows[name]) == mysql_count, name
        assert result.has_more is False
    assert _state_wm(clean_db, "transfers").id == _max_id(clean_db, "transfers")
    assert wh.stagings == {}


def test_lag_zero_requires_quiet_db(clean_db: Engine) -> None:
    _accounts(clean_db, 1)
    wh = InMemoryWarehouse()
    with pytest.raises(UnsafeLagError):
        _sync(clean_db, wh, "transfers", lag=timedelta(0))
    assert wh.merges == 0
    assert wh.rows == {}
    assert wh.stagings == {}
    with clean_db.connect() as c:
        assert read_state(c, "transfers").last_run_at is None


def test_rerun_without_changes_is_noop(clean_db: Engine) -> None:
    _accounts(clean_db, 3)
    wh = InMemoryWarehouse()
    first = _sync(clean_db, wh, "transfers", **QUIET)
    assert first.rows == 3
    with clean_db.connect() as c:
        before = read_state(c, "transfers")
    merges = wh.merges
    second = _sync(clean_db, wh, "transfers", **QUIET)
    assert second.rows == 0
    assert second.merge is None
    assert wh.merges == merges
    assert wh.stagings == {}
    with clean_db.connect() as c:
        after = read_state(c, "transfers")
    assert after.watermark == before.watermark
    assert before.last_run_at is not None and after.last_run_at is not None
    assert after.last_run_at > before.last_run_at


def test_incremental_picks_new_rows_only(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    for name in ("transfers", "ledger_entries"):
        _sync(clean_db, wh, name, **QUIET)
    for _ in range(3):
        _transfer(clean_db, a, b)
    transfers = _sync(clean_db, wh, "transfers", **QUIET)
    entries = _sync(clean_db, wh, "ledger_entries", **QUIET)
    assert transfers.rows == 3
    assert entries.rows == 6
    assert transfers.merge is not None and transfers.merge.inserted == 3
    for name in ("transfers", "ledger_entries"):
        assert len(wh.rows[name]) == _count(clean_db, name)
        assert sorted(k[0] for k in wh.rows[name]) == list(range(1, _max_id(clean_db, name) + 1))
    assert transfers.watermark.id == _max_id(clean_db, "transfers")


def test_out_of_order_commit_is_not_lost(clean_db: Engine) -> None:
    a, b, c, d = _accounts(clean_db, 4)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "transfers", **QUIET)
    n = _max_id(clean_db, "transfers") + 1
    conn_a = clean_db.connect()
    try:
        held = conn_a.execute(
            insert(schema.transfers).values(
                public_id=uuid4().bytes,
                source_account_id=a.id,
                destination_account_id=b.id,
                amount_cents=5,
                status="posted",
                created_at=datetime.now(UTC).replace(tzinfo=None),
            )
        ).lastrowid
        assert held == n
        conn_a.execute(
            insert(schema.ledger_entries),
            [
                {"transfer_id": held, "account_id": a.id, "amount_cents": -5},
                {"transfer_id": held, "account_id": b.id, "amount_cents": 5},
            ],
        )
        _transfer(clean_db, c, d)
        assert _max_id(clean_db, "transfers") == n + 1

        first = _sync(clean_db, wh, "transfers", lag=LAG)
        assert first.rows == 1
        assert (n + 1,) in wh.rows["transfers"]
        assert (n,) not in wh.rows["transfers"]
        assert first.watermark.id <= n - 1
        with clean_db.connect() as conn:
            state = read_state(conn, "transfers")
        assert state.watermark.id <= n - 1
        assert state.pending is not None and state.pending.max_id == n + 1

        conn_a.commit()
    finally:
        conn_a.close()

    with clean_db.begin() as conn:
        conn.execute(text("UPDATE sync_state SET pending_at = pending_at - INTERVAL 10 MINUTE"))
    second = _sync(clean_db, wh, "transfers", lag=LAG)
    assert (n,) in wh.rows["transfers"]
    assert (n + 1,) in wh.rows["transfers"]
    assert second.watermark.id == n + 1
    assert _state_wm(clean_db, "transfers").id == n + 1
    assert len(wh.rows["transfers"]) == _count(clean_db, "transfers")


def test_pending_is_not_replaced_by_newer_snapshot(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "transfers", lag=LAG)
    with clean_db.connect() as c:
        first = read_state(c, "transfers").pending
    assert first is not None
    _transfer(clean_db, a, b)
    _sync(clean_db, wh, "transfers", lag=LAG)
    with clean_db.connect() as c:
        state = read_state(c, "transfers")
    assert state.pending == first
    assert state.watermark.id == 0
    assert len(wh.rows["transfers"]) == _count(clean_db, "transfers")


def test_ripe_snapshot_caps_watermark(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "transfers", lag=LAG)
    snap_max = _max_id(clean_db, "transfers")
    _transfer(clean_db, a, b)
    with clean_db.begin() as conn:
        conn.execute(text("UPDATE sync_state SET pending_at = pending_at - INTERVAL 10 MINUTE"))
    result = _sync(clean_db, wh, "transfers", lag=LAG)
    assert result.rows == snap_max + 1  # relê tudo acima da marca, inclusive o id novo
    assert result.watermark.id == snap_max  # mas só avança até o instantâneo maduro
    with clean_db.connect() as c:
        state = read_state(c, "transfers")
    assert state.watermark.id == snap_max
    assert state.pending is not None and state.pending.max_id == snap_max + 1
    assert len(wh.rows["transfers"]) == _count(clean_db, "transfers")


def test_failure_before_state_write_rereads_without_duplicates(
    clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accounts(clean_db, 3)
    wh = InMemoryWarehouse()
    real = write_state
    calls = {"n": 0}

    def flaky(*args: Any, **kw: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("processo morto entre o MERGE e a marca")
        real(*args, **kw)

    monkeypatch.setattr(pipeline, "write_state", flaky)
    with pytest.raises(RuntimeError):
        _sync(clean_db, wh, "transfers", **QUIET)
    assert wh.merges == 1
    assert len(wh.rows["transfers"]) == 3
    assert _state_wm(clean_db, "transfers") == Watermark(None, 0, 0)

    second = _sync(clean_db, wh, "transfers", **QUIET)
    assert second.rows == 3
    assert second.merge is not None and second.merge.inserted == 0
    assert len(wh.rows["transfers"]) == _count(clean_db, "transfers")
    assert _state_wm(clean_db, "transfers").id == 3


def test_lock_busy_raises(clean_db: Engine) -> None:
    _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    with clean_db.connect() as holder:
        got = holder.execute(text("SELECT GET_LOCK('nexus_sync:transfers', 0)")).scalar()
        assert got == 1
        try:
            with pytest.raises(SyncBusyError):
                _sync(clean_db, wh, "transfers", **QUIET)
        finally:
            holder.execute(text("SELECT RELEASE_LOCK('nexus_sync:transfers')"))
    assert wh.merges == 0
    with clean_db.connect() as c:
        state = read_state(c, "transfers")
    assert state.watermark == Watermark(None, 0, 0)
    assert state.last_run_at is None


def test_max_rows_sets_has_more(clean_db: Engine) -> None:
    _accounts(clean_db, 5)
    wh = InMemoryWarehouse()
    results = [
        _sync(clean_db, wh, "transfers", max_rows=2, batch_size=1, **QUIET) for _ in range(3)
    ]
    assert [r.rows for r in results] == [2, 2, 1]
    assert [r.has_more for r in results] == [True, True, False]
    assert results[-1].resume_at is None
    assert [r.watermark.id for r in results] == [2, 4, 5]
    assert len(wh.rows["transfers"]) == 5


def test_truncated_without_ripe_pending_defers_resume(clean_db: Engine) -> None:
    _accounts(clean_db, 5)
    wh = InMemoryWarehouse()
    first = _sync(clean_db, wh, "transfers", lag=LAG, max_rows=2)
    with clean_db.connect() as c:
        state = read_state(c, "transfers")
    assert first.rows == 2
    assert state.watermark.id == 0  # nenhum instantâneo maduro: a marca não pode avançar
    assert first.has_more is True
    assert state.pending is not None
    assert first.resume_at == state.pending.at + LAG  # retomar só quando ele amadurecer

    with clean_db.begin() as conn:
        conn.execute(text("UPDATE sync_state SET pending_at = pending_at - INTERVAL 10 MINUTE"))
    second = _sync(clean_db, wh, "transfers", lag=LAG, max_rows=2)
    with clean_db.connect() as c:
        after = read_state(c, "transfers")
        now = c.execute(text("SELECT NOW(6)")).scalar_one()
    assert after.watermark.id == 2
    assert second.has_more is True
    assert second.resume_at is not None
    assert after.last_run_at == second.resume_at  # o `now` da execução, do relógio do MySQL
    assert second.resume_at <= now


def test_mutable_update_reaches_destination(clean_db: Engine) -> None:
    a, b = _accounts(clean_db, 2, balance=1_000)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "accounts", **QUIET)
    _transfer(clean_db, a, b, amount=300)
    result = _sync(clean_db, wh, "accounts", **QUIET)
    assert result.rows == 2
    assert result.merge is not None and result.merge.updated == 2
    assert wh.rows["accounts"][(a.id,)]["balance_cents"] == 700
    assert wh.rows["accounts"][(b.id,)]["balance_cents"] == 1_300
    assert len(wh.rows["accounts"]) == _count(clean_db, "accounts")


def test_account_devices_incremental(clean_db: Engine) -> None:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "account_devices", **QUIET)
    total = _count(clean_db, "account_devices")
    assert len(wh.rows["account_devices"]) == total
    seen = datetime(2030, 1, 1, 12, 0, 0, 123456)
    with clean_db.begin() as c:
        account_id, device_id = c.execute(
            text("SELECT account_id, device_id FROM account_devices ORDER BY account_id LIMIT 1")
        ).one()
        c.execute(
            text(
                "UPDATE account_devices SET last_seen_at = :s"
                " WHERE account_id = :a AND device_id = :d"
            ),
            {"s": seen, "a": account_id, "d": device_id},
        )
        updated_at = c.execute(
            text("SELECT updated_at FROM account_devices WHERE account_id = :a AND device_id = :d"),
            {"a": account_id, "d": device_id},
        ).scalar_one()
    result = _sync(clean_db, wh, "account_devices", **QUIET)
    assert result.rows == 1
    assert result.merge is not None and result.merge.updated == 1
    row = wh.rows["account_devices"][(account_id, device_id)]
    assert row["last_seen_at"] == seen.replace(tzinfo=UTC)
    assert len(wh.rows["account_devices"]) == total
    wm = _state_wm(clean_db, "account_devices")
    assert wm == Watermark(updated_at, account_id, device_id)
    assert wm.id2 == device_id


def test_fresh_mark_with_nonempty_target_raises(clean_db: Engine) -> None:
    """Re-seed: o MySQL perdeu a marca (sync_state truncado), mas o destino tem linhas."""
    _accounts(clean_db, 3)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "transfers", **QUIET)
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM sync_state"))
    merges = wh.merges
    with pytest.raises(SyncTargetNotEmptyError, match="nexus sync init --recreate"):
        _sync(clean_db, wh, "transfers", **QUIET)
    assert wh.merges == merges
    with clean_db.connect() as c:
        assert read_state(c, "transfers").stored is False


def test_fresh_mark_with_empty_target_claims_state(clean_db: Engine) -> None:
    _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    result = _sync(clean_db, wh, "transfers", **QUIET)
    assert result.rows == 2
    with clean_db.connect() as c:
        assert read_state(c, "transfers").stored is True


def test_snapshot_time_is_read_after_max_id(clean_db: Engine) -> None:
    """O instantâneo usa um NOW(6) lido depois do MAX(id), não o `now` do início."""
    _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    _sync(clean_db, wh, "transfers", lag=LAG)
    with clean_db.connect() as c:
        state = read_state(c, "transfers")
    assert state.pending is not None and state.last_run_at is not None
    assert state.pending.at > state.last_run_at


def test_release_lock_failure_is_logged_not_raised(
    clean_db: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _accounts(clean_db, 2)
    wh = InMemoryWarehouse()
    real = Connection.execute

    def failing(self: Connection, statement: Any, *args: Any, **kw: Any) -> Any:
        result = real(self, statement, *args, **kw)
        if "RELEASE_LOCK" in str(statement):
            raise RuntimeError("conexão da trava caiu")
        return result

    monkeypatch.setattr(Connection, "execute", failing)
    with caplog.at_level(logging.WARNING, logger="nexus.sync"):
        result = _sync(clean_db, wh, "transfers", **QUIET)
    monkeypatch.undo()
    assert result.rows == 2
    assert any(r.getMessage() == "sync_release_lock_failed" for r in caplog.records)
    assert _state_wm(clean_db, "transfers").id == 2
    # a trava não ficou presa numa conexão do pool
    with clean_db.connect() as c:
        assert c.execute(text("SELECT IS_FREE_LOCK('nexus_sync:transfers')")).scalar() == 1
