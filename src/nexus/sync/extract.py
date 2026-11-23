"""Extração incremental de uma tabela do MySQL em lotes Parquet, por keyset."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import Column, Connection, select, tuple_
from sqlalchemy.dialects import mysql

from nexus.db.schema import metadata
from nexus.sync.catalog import SyncTable, arrow_schema
from nexus.sync.state import Watermark


@dataclass(frozen=True)
class Batch:
    path: Path
    rows: int
    last: Watermark  # marca da última linha do lote


def _watermark_of(spec: SyncTable, row: Any) -> Watermark:
    values = [row[c] for c in spec.watermark]
    if spec.watermark[0] == "updated_at":
        return Watermark(values[0], values[1], values[2] if len(values) > 2 else 0)
    return Watermark(None, values[0])


def _after_values(spec: SyncTable, after: Watermark) -> list[Any]:
    if spec.watermark[0] == "updated_at":
        return [after.updated_at, after.id, after.id2][: len(spec.watermark)]
    return [after.id]


def _convert(value: Any, column: Column[Any]) -> Any:
    if value is None:
        return None
    if isinstance(column.type, mysql.DATETIME):
        return value.replace(tzinfo=UTC)
    if isinstance(column.type, mysql.BINARY):
        if column.type.length == 16:
            return str(UUID(bytes=bytes(value)))
        return bytes(value)
    return value


def extract(
    conn: Connection,
    spec: SyncTable,
    *,
    after: Watermark,
    until_id: int | None,
    cutoff: datetime | None,
    batch_size: int,
    max_rows: int | None,
    out_dir: Path,
) -> list[Batch]:
    table = metadata.tables[spec.name]
    schema = arrow_schema(spec)
    wm_cols = [table.c[c] for c in spec.watermark]
    mutable = spec.watermark[0] == "updated_at"
    cursor = after
    batches: list[Batch] = []
    total = 0
    out_dir.mkdir(parents=True, exist_ok=True)
    while max_rows is None or total < max_rows:
        limit = batch_size if max_rows is None else min(batch_size, max_rows - total)
        values = _after_values(spec, cursor)
        conditions: list[Any] = []
        if mutable:
            if values[0] is not None:
                conditions.append(tuple_(*wm_cols) > tuple_(*values))
            if cutoff is not None:
                conditions.append(table.c.updated_at <= cutoff)
        else:
            conditions.append(table.c.id > values[0])
            if until_id is not None:
                conditions.append(table.c.id <= until_id)
        stmt = (
            select(*[table.c[c] for c in spec.columns])
            .where(*conditions)
            .order_by(*wm_cols)
            .limit(limit)
        )
        rows = conn.execute(stmt).mappings().all()
        if not rows:
            break
        records = [{c: _convert(r[c], table.c[c]) for c in spec.columns} for r in rows]
        path = out_dir / f"{spec.name}-{len(batches) + 1}.parquet"
        pq.write_table(pa.Table.from_pylist(records, schema=schema), path)
        cursor = _watermark_of(spec, rows[-1])
        batches.append(Batch(path=path, rows=len(rows), last=cursor))
        total += len(rows)
        if len(rows) < limit:
            break
    return batches
