"""Listagem de alertas (versões ativas das regras) com paginação por keyset.

Ordem `window_start DESC, id DESC`; o cursor guarda `{"k": "a", "at": <window_start>, "id": <id>}`.
"""

from dataclasses import asdict
from datetime import datetime
from uuid import UUID

from sqlalchemy import Connection, and_, or_, select

from nexus.alerts.models import AlertOut, AlertStatus, GroundTruthOut
from nexus.db.schema import accounts, risk_alerts, risk_rules
from nexus.pagination import (
    InvalidCursorError,
    InvalidFilterError,
    aware_utc,
    decode_cursor,
    encode_cursor,
    naive_utc,
)
from nexus.risk.catalog import CATALOG
from nexus.risk.truth import label_alerts
from nexus.transfers.models import Page


def _alert_cursor(cursor: str) -> tuple[datetime, int]:
    payload = decode_cursor(cursor, "a")
    last_id, at = payload.get("id"), payload.get("at")
    if not isinstance(last_id, int) or isinstance(last_id, bool) or not isinstance(at, str):
        raise InvalidCursorError("cursor inválido")
    try:
        return datetime.fromisoformat(at), last_id
    except ValueError as exc:
        raise InvalidCursorError("cursor inválido") from exc


def list_alerts(
    conn: Connection,
    *,
    rule: str | None,
    status: AlertStatus | None,
    window_from: datetime | None,
    window_to: datetime | None,
    limit: int,
    cursor: str | None,
) -> Page[AlertOut]:
    if rule is not None and rule not in {spec.code for spec in CATALOG}:
        raise InvalidFilterError(f"regra desconhecida: {rule}")
    a, r = risk_alerts, risk_rules
    stmt = (
        select(
            a.c.id,
            r.c.code,
            a.c.account_id,
            accounts.c.public_id,
            a.c.window_start,
            a.c.window_end,
            a.c.severity,
            a.c.status,
        )
        .join(r, r.c.id == a.c.rule_id)
        .join(accounts, accounts.c.id == a.c.account_id)
        .where(r.c.is_active == 1)
        .order_by(a.c.window_start.desc(), a.c.id.desc())
        .limit(limit + 1)
    )
    if rule is not None:
        stmt = stmt.where(r.c.code == rule)
    if status is not None:
        stmt = stmt.where(a.c.status == status)
    if window_from is not None:
        stmt = stmt.where(a.c.window_start >= naive_utc(window_from))
    if window_to is not None:
        stmt = stmt.where(a.c.window_start < naive_utc(window_to))
    if cursor is not None:
        at, last_id = _alert_cursor(cursor)
        stmt = stmt.where(
            or_(a.c.window_start < at, and_(a.c.window_start == at, a.c.id < last_id))
        )
    rows = conn.execute(stmt).all()
    page = rows[:limit]
    labels = label_alerts(conn, [(str(row.code), int(row.account_id)) for row in page])
    items = [
        AlertOut(
            id=row.id,
            rule=row.code,
            account_id=UUID(bytes=row.public_id),
            window_start=aware_utc(row.window_start),
            window_end=aware_utc(row.window_end),
            severity=row.severity,
            status=row.status,
            ground_truth=None if label is None else GroundTruthOut(**asdict(label)),
        )
        for row, label in zip(page, labels, strict=True)
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = encode_cursor({"k": "a", "at": last.window_start.isoformat(), "id": last.id})
    return Page[AlertOut](items=items, next_cursor=next_cursor)
