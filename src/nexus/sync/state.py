"""Estado do sync incremental MySQL -> BigQuery (tabela sync_state)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, delete, select
from sqlalchemy.dialects.mysql import insert

from nexus.db.schema import sync_state


@dataclass(frozen=True)
class Watermark:
    updated_at: datetime | None  # None nas tabelas append-only
    id: int  # 0 = nada sincronizado; em account_devices é o account_id
    id2: int = 0  # só account_devices: device_id


@dataclass(frozen=True)
class Snapshot:
    max_id: int
    at: datetime  # NOW(6) do MySQL


@dataclass(frozen=True)
class SyncState:
    watermark: Watermark
    pending: Snapshot | None
    last_run_at: datetime | None
    rows_synced: int
    stored: bool = True  # False: sem linha em sync_state (nunca rodou, ou banco recarregado)


def read_state(conn: Connection, table: str) -> SyncState:
    row = conn.execute(select(sync_state).where(sync_state.c.table_name == table)).one_or_none()
    if row is None:
        return SyncState(Watermark(None, 0, 0), None, None, 0, stored=False)
    pending = (
        Snapshot(row.pending_max_id, row.pending_at) if row.pending_max_id is not None else None
    )
    return SyncState(
        watermark=Watermark(row.watermark_updated_at, row.watermark_id, row.watermark_id2),
        pending=pending,
        last_run_at=row.last_run_at,
        rows_synced=row.rows_synced,
    )


def write_state(
    conn: Connection,
    table: str,
    *,
    watermark: Watermark,
    pending: Snapshot | None,
    rows: int,
    now: datetime,
) -> None:
    values = {
        "table_name": table,
        "watermark_updated_at": watermark.updated_at,
        "watermark_id": watermark.id,
        "watermark_id2": watermark.id2,
        "pending_max_id": pending.max_id if pending else None,
        "pending_at": pending.at if pending else None,
        "last_run_at": now,
        "rows_synced": rows,
    }
    stmt = insert(sync_state).values(values)
    update: dict[str, Any] = {
        k: stmt.inserted[k] for k in values if k not in ("table_name", "rows_synced")
    }
    update["rows_synced"] = sync_state.c.rows_synced + stmt.inserted.rows_synced
    conn.execute(stmt.on_duplicate_key_update(**update))


def claim_state(conn: Connection, table: str) -> None:
    """Cria a linha da tabela com a marca zerada, se faltar; não mexe numa linha existente.

    Gravada antes da primeira carga: se o processo morrer entre o MERGE e `write_state`, a
    próxima execução acha a linha e relê o intervalo, em vez de recusar o destino não vazio.
    """
    conn.execute(insert(sync_state).prefix_with("IGNORE").values(table_name=table))


def clear_state(conn: Connection, tables: Sequence[str]) -> None:
    """Apaga a marca das tabelas (o destino vai ser recriado)."""
    conn.execute(delete(sync_state).where(sync_state.c.table_name.in_(list(tables))))
