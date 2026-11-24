"""Tipos de job: detecção de risco e limpeza de chaves de idempotência vencidas."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import Connection, Engine, text

from nexus.config import get_settings
from nexus.db.retry import run_transaction
from nexus.jobs.queue import enqueue, enqueue_many, utc_now
from nexus.jobs.worker import Handler, InvalidJobError
from nexus.risk.catalog import sync_catalog
from nexus.risk.detect import RULES, STATE_RULES, run_detection
from nexus.risk.model import Period
from nexus.sync.bigquery import MissingProjectError, make_warehouse
from nexus.sync.catalog import TABLES
from nexus.sync.pipeline import SyncTargetNotEmptyError, sync_table
from nexus.sync.warehouse import Warehouse

RISK_DETECTION = "risk_detection"
PURGE_IDEMPOTENCY_KEYS = "purge_idempotency_keys"
SYNC = "sync"
SYNC_JOB_MAX_ROWS = 200_000

PURGE_SQL = text("DELETE FROM idempotency_keys WHERE expires_at < :now ORDER BY id LIMIT :batch")


class DetectionPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    rule: str
    from_: datetime = Field(alias="from")
    to: datetime

    @field_validator("rule")
    @classmethod
    def _known_rule(cls, value: str) -> str:
        if value not in RULES:
            raise ValueError(f"regra desconhecida: {value}")
        return value

    @field_validator("from_", "to")
    @classmethod
    def _utc_naive(cls, value: datetime) -> datetime:
        return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value

    @model_validator(mode="after")
    def _ordered(self) -> "DetectionPayload":
        if self.from_ > self.to:
            raise ValueError("período invertido")
        return self


def _payload(rule: str, start: datetime, end: datetime) -> dict[str, Any]:
    return {"rule": rule, "from": start.isoformat(), "to": end.isoformat()}


def _days(period: Period) -> list[Period]:
    """Fatias do período cortadas na meia-noite UTC (a primeira e a última podem ser parciais)."""
    slices: list[Period] = []
    start = period.start
    while start < period.end:
        midnight = datetime(start.year, start.month, start.day) + timedelta(days=1)
        end = min(midnight, period.end)
        slices.append(Period(start, end))
        start = end
    return slices


def detection_jobs(
    period: Period, codes: Sequence[str] | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """Um job por regra de transferência e dia; um por regra de compartilhamento no período."""
    selected = list(RULES) if codes is None else list(codes)
    unknown = [c for c in selected if c not in RULES]
    if unknown:
        raise ValueError(f"regra desconhecida: {', '.join(unknown)}")
    if period.is_empty:
        return []
    jobs: list[tuple[str, dict[str, Any]]] = []
    for code in selected:
        slices = [period] if code in STATE_RULES else _days(period)
        jobs.extend((RISK_DETECTION, _payload(code, s.start, s.end)) for s in slices)
    return jobs


def enqueue_detection(
    engine: Engine, period: Period, codes: Sequence[str] | None = None, *, now: datetime
) -> int:
    """Sincroniza o catálogo (para os jobs não disputarem o primeiro INSERT) e enfileira."""
    jobs = detection_jobs(period, codes)

    def write(conn: Connection) -> int:
        sync_catalog(conn)
        return enqueue_many(conn, jobs, run_after=now)

    return run_transaction(engine, write)


def purge_expired_keys(engine: Engine, now: datetime, *, batch: int = 1000) -> int:
    """Apaga chaves de idempotência vencidas em lotes, cada um numa transação curta."""
    total = 0
    while True:

        def purge(conn: Connection) -> int:
            # DELETE ... ORDER BY ... LIMIT é extensão do MySQL, sem equivalente no Core.
            result = conn.execute(PURGE_SQL, {"now": now, "batch": batch})
            return int(result.rowcount)

        deleted = run_transaction(engine, purge)
        total += deleted
        if deleted < batch:
            return total


def _risk_detection(engine: Engine, payload: dict[str, Any]) -> None:
    try:
        p = DetectionPayload.model_validate(payload)
    except ValidationError as exc:
        raise InvalidJobError(str(exc)) from exc
    run_detection(engine, Period(p.from_, p.to), codes=[p.rule])


def _purge_idempotency_keys(engine: Engine, payload: dict[str, Any]) -> None:
    if payload:
        raise InvalidJobError(f"payload deve ser vazio: {payload}")
    purge_expired_keys(engine, utc_now())


def sync_jobs(tables: Sequence[str]) -> list[tuple[str, dict[str, str]]]:
    """Um job `sync` por tabela."""
    unknown = [t for t in tables if t not in TABLES]
    if unknown:
        raise ValueError(f"tabela não sincronizada: {', '.join(unknown)}")
    return [(SYNC, {"table": t}) for t in tables]


def _warehouse() -> Warehouse:
    return make_warehouse(get_settings())


def _sync(engine: Engine, payload: dict[str, Any]) -> None:
    table = payload.get("table")
    if set(payload) != {"table"} or not isinstance(table, str) or table not in TABLES:
        raise InvalidJobError(f"payload de sync inválido: {payload}")
    # Sem projeto ou com destino a recriar, repetir não muda nada: erro permanente.
    try:
        warehouse = _warehouse()
    except MissingProjectError as exc:
        raise InvalidJobError(str(exc)) from exc
    try:
        # Margem padrão (5 min) e nunca `quiet_db`: na fila o banco está em uso.
        result = sync_table(engine, warehouse, TABLES[table], max_rows=SYNC_JOB_MAX_ROWS)
    except SyncTargetNotEmptyError as exc:
        raise InvalidJobError(str(exc)) from exc
    if result.resume_at is not None:
        # resume_at é o relógio do MySQL: já inclui a espera até o instantâneo amadurecer.
        run_after = result.resume_at

        def again(conn: Connection) -> None:
            enqueue(conn, SYNC, {"table": table}, run_after=run_after)

        run_transaction(engine, again)


HANDLERS: dict[str, Handler] = {
    RISK_DETECTION: _risk_detection,
    PURGE_IDEMPOTENCY_KEYS: _purge_idempotency_keys,
    SYNC: _sync,
}
