from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from nexus.sync.catalog import TABLES, SyncTable, arrow_schema
from nexus.sync.memory import InMemoryWarehouse
from nexus.sync.state import Watermark

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _write(spec: SyncTable, path: Path, rows: list[dict[str, Any]]) -> Path:
    schema = arrow_schema(spec)
    filler = {pa.int64(): 0, pa.string(): "x", pa.timestamp("us", tz="UTC"): T0}
    full = [
        {f.name: r.get(f.name, None if f.nullable else filler[f.type]) for f in schema}
        for r in rows
    ]
    pq.write_table(pa.Table.from_pylist(full, schema=schema), path)
    return path


def _account(id_: int, balance: int, minute: int) -> dict[str, Any]:
    ts = T0.replace(minute=minute)
    return {
        "id": id_,
        "balance_cents": balance,
        "updated_at": ts,
    }


def _transfer(id_: int, amount: int) -> dict[str, Any]:
    return {"id": id_, "amount_cents": amount}


def _load(
    wh: InMemoryWarehouse, spec: SyncTable, tmp_path: Path, rows: list[dict[str, Any]], run: str
) -> str:
    f = _write(spec, tmp_path / f"{run}.parquet", rows)
    return wh.load_staging(spec, run, [f])


def test_load_and_merge_inserts(tmp_path: Path) -> None:
    spec = TABLES["transfers"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    stg = _load(wh, spec, tmp_path, [_transfer(1, 10), _transfer(2, 20)], "a")
    assert stg == "_staging_transfers_a"
    stats = wh.merge(spec, stg)
    assert (stats.inserted, stats.updated, stats.bytes_processed, stats.bytes_billed) == (
        2,
        0,
        0,
        0,
    )
    assert set(wh.rows["transfers"]) == {(1,), (2,)}
    assert wh.merges == 1
    wh.drop_staging(stg)
    assert stg not in wh.stagings


def test_merge_twice_does_not_duplicate(tmp_path: Path) -> None:
    spec = TABLES["transfers"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    stg = _load(wh, spec, tmp_path, [_transfer(1, 10), _transfer(2, 20)], "a")
    wh.merge(spec, stg)
    stats = wh.merge(spec, stg)
    assert stats.inserted == 0
    assert len(wh.rows["transfers"]) == 2


def test_merge_mutable_keeps_newest(tmp_path: Path) -> None:
    spec = TABLES["accounts"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    wh.merge(spec, _load(wh, spec, tmp_path, [_account(1, 500, 30)], "a"))
    stats = wh.merge(spec, _load(wh, spec, tmp_path, [_account(1, 100, 10)], "b"))
    assert stats.updated == 0
    assert wh.rows["accounts"][(1,)]["balance_cents"] == 500
    stats = wh.merge(spec, _load(wh, spec, tmp_path, [_account(1, 900, 40)], "c"))
    assert stats.updated == 1
    assert wh.rows["accounts"][(1,)]["balance_cents"] == 900


def test_staging_with_duplicate_keys_takes_newest(tmp_path: Path) -> None:
    spec = TABLES["accounts"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    stg = _load(wh, spec, tmp_path, [_account(1, 100, 10), _account(1, 300, 20)], "a")
    stats = wh.merge(spec, stg)
    assert stats.inserted == 1
    assert wh.rows["accounts"][(1,)]["balance_cents"] == 300


def test_checksum_counts_and_sums(tmp_path: Path) -> None:
    spec = TABLES["accounts"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    rows = [_account(1, 100, 1), _account(2, 200, 2), _account(3, 300, 3)]
    wh.merge(spec, _load(wh, spec, tmp_path, rows, "a"))
    base = int(T0.timestamp()) * 1_000_000
    minute = 60 * 1_000_000
    full = wh.checksum(spec, None)
    assert (full.count, full.key_sum, full.money_sum) == (3, 6, 600)
    assert full.content_sum == 3 * base + 6 * minute
    # upto naive (UTC) até a conta 2
    upto = wh.checksum(spec, Watermark(datetime(2026, 1, 1, 0, 2), 2))
    assert (upto.count, upto.key_sum, upto.money_sum) == (2, 3, 300)


def test_checksum_append_upto_id(tmp_path: Path) -> None:
    spec = TABLES["transfers"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    wh.merge(spec, _load(wh, spec, tmp_path, [_transfer(1, 10), _transfer(5, 20)], "a"))
    c = wh.checksum(spec, Watermark(None, 3))
    t0 = int(T0.timestamp()) * 1_000_000
    # conteúdo: created_at em microssegundos + as FKs (o preenchimento põe 0 nas FKs)
    assert (c.count, c.key_sum, c.money_sum, c.content_sum) == (1, 1, 10, t0)


def test_checksum_mutable_tie_on_updated_at_uses_id_tiebreak(tmp_path: Path) -> None:
    spec = TABLES["account_devices"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    ts = T0.replace(minute=5)
    rows = [
        {"account_id": 1, "device_id": 1, "updated_at": ts},
        {"account_id": 1, "device_id": 2, "updated_at": ts},
        {"account_id": 1, "device_id": 3, "updated_at": ts},
        {"account_id": 2, "device_id": 1, "updated_at": ts},
    ]
    wh.merge(spec, _load(wh, spec, tmp_path, rows, "a"))
    naive = datetime(2026, 1, 1, 0, 5)
    c = wh.checksum(spec, Watermark(naive, 1, 2))
    assert (c.count, c.key_sum) == (2, 5)  # (1,1) e (1,2) entram; (1,3) e (2,1) não
    assert c.content_sum == 2 * int(ts.timestamp()) * 1_000_000


def test_checksum_append_content_covers_created_at_and_fks(tmp_path: Path) -> None:
    spec = TABLES["ledger_entries"]
    wh = InMemoryWarehouse()
    wh.ensure_tables([spec])
    rows = [
        {"id": 1, "transfer_id": 1, "account_id": 3, "amount_cents": -5, "created_at": T0},
        {"id": 2, "transfer_id": 1, "account_id": 4, "amount_cents": 5, "created_at": T0},
    ]
    wh.merge(spec, _load(wh, spec, tmp_path, rows, "a"))
    before = wh.checksum(spec, None)
    assert before.content_sum == 2 * int(T0.timestamp()) * 1_000_000 + 1 + 3 + 1 + 4
    # mesma chave, mesma contagem, mesmo valor; só a conta mudou (o cenário do re-seed)
    wh.rows["ledger_entries"][(1,)]["account_id"] = 9
    after = wh.checksum(spec, None)
    assert (after.count, after.key_sum, after.money_sum) == (
        before.count,
        before.key_sum,
        before.money_sum,
    )
    assert after.content_sum != before.content_sum


def test_is_empty_and_recreate(tmp_path: Path) -> None:
    spec = TABLES["transfers"]
    wh = InMemoryWarehouse()
    assert wh.is_empty(spec)  # nem existe
    wh.ensure_tables([spec])
    assert wh.is_empty(spec)
    wh.merge(spec, _load(wh, spec, tmp_path, [_transfer(1, 10)], "a"))
    assert not wh.is_empty(spec)
    wh.recreate_tables([spec])
    assert wh.is_empty(spec)
    assert "transfers" in wh.rows
