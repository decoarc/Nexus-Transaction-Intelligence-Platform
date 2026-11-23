"""Warehouse em memória: mesma semântica do MERGE, para testes e CI."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from nexus.sync.catalog import Kind, SyncTable
from nexus.sync.state import Watermark
from nexus.sync.warehouse import Checksum, MergeStats, staging_name, upto_values

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICRO = timedelta(microseconds=1)


def _utc(value: Any) -> Any:
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _micros(value: datetime) -> int:
    micros: int = (_utc(value) - _EPOCH) // _MICRO
    return micros


class InMemoryWarehouse:
    def __init__(self) -> None:
        self.rows: dict[str, dict[tuple[Any, ...], dict[str, Any]]] = {}
        self.stagings: dict[str, list[dict[str, Any]]] = {}
        self.merges = 0

    def ensure_tables(self, specs: Sequence[SyncTable]) -> None:
        for spec in specs:
            self.rows.setdefault(spec.name, {})

    def load_staging(self, spec: SyncTable, run_id: str, files: Sequence[Path]) -> str:
        name = staging_name(spec, run_id)
        loaded: list[dict[str, Any]] = []
        for f in files:
            loaded.extend(pq.read_table(f).to_pylist())
        self.stagings[name] = loaded
        return name

    def merge(self, spec: SyncTable, staging: str) -> MergeStats:
        mutable = spec.kind is Kind.MUTABLE
        newest: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in self.stagings[staging]:
            k = tuple(row[c] for c in spec.key)
            cur = newest.get(k)
            if cur is None or (mutable and row["updated_at"] > cur["updated_at"]):
                newest[k] = row
        target = self.rows.setdefault(spec.name, {})
        inserted = updated = 0
        for k, row in newest.items():
            existing = target.get(k)
            if existing is None:
                target[k] = dict(row)
                inserted += 1
            elif mutable and row["updated_at"] > existing["updated_at"]:
                target[k] = dict(row)
                updated += 1
        self.merges += 1
        return MergeStats(inserted, updated, 0, 0)

    def drop_staging(self, staging: str) -> None:
        self.stagings.pop(staging, None)

    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        bound = None if upto is None else [_utc(v) for v in upto_values(spec, upto)]
        count = key_sum = money_sum = updated_sum = 0
        for row in self.rows.get(spec.name, {}).values():
            if bound is not None and [_utc(row[c]) for c in spec.watermark] > bound:
                continue
            count += 1
            key_sum += sum(row[c] for c in spec.key)
            money_sum += sum(row[c] or 0 for c in spec.money)
            if spec.kind is Kind.MUTABLE:
                updated_sum += _micros(row["updated_at"])
        return Checksum(count, key_sum, money_sum, updated_sum)
