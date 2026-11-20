"""Operações da fila `analysis_jobs`, cada uma numa transação curta (ADR-006).

O job é pego com `SELECT ... FOR UPDATE SKIP LOCKED` e marcado `running` na mesma transação; a
execução acontece fora dela. Concluir ou falhar exige ainda ser o dono (cerca por `locked_by` e
`locked_at`), porque um job pode ter sido recuperado como órfão enquanto rodava.
"""

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, insert, or_, select, update

from nexus.db.retry import run_transaction
from nexus.db.schema import analysis_jobs as jobs

MAX_ERROR_LENGTH = 2000


def utc_now() -> datetime:
    """Agora em UTC, sem fuso (como as colunas DATETIME do projeto)."""
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    job_type: str
    payload: Any  # um objeto JSON; outro valor vira InvalidJobError no worker
    attempts: int
    max_attempts: int
    claimed_at: datetime


def enqueue(
    conn: Connection,
    job_type: str,
    payload: Mapping[str, Any],
    *,
    run_after: datetime,
    max_attempts: int = 5,
) -> int:
    result = conn.execute(
        insert(jobs).values(
            job_type=job_type,
            payload=dict(payload),
            run_after=run_after,
            max_attempts=max_attempts,
        )
    )
    return int(result.lastrowid)


def enqueue_many(
    conn: Connection, items: Sequence[tuple[str, Mapping[str, Any]]], *, run_after: datetime
) -> int:
    """Insere vários jobs num único INSERT em lote; devolve quantos."""
    if not items:
        return 0
    conn.execute(
        insert(jobs),
        [{"job_type": t, "payload": dict(p), "run_after": run_after} for t, p in items],
    )
    return len(items)


def claim(engine: Engine, worker_id: str, now: datetime) -> ClaimedJob | None:
    """Pega o job pronto mais antigo, pulando os travados por outros workers."""

    def take(conn: Connection) -> ClaimedJob | None:
        row = conn.execute(
            select(jobs.c.id, jobs.c.job_type, jobs.c.payload, jobs.c.attempts, jobs.c.max_attempts)
            .where(jobs.c.status == "queued", jobs.c.run_after <= now)
            .order_by(jobs.c.run_after, jobs.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).one_or_none()
        if row is None:
            return None
        conn.execute(
            update(jobs)
            .where(jobs.c.id == row.id)
            .values(
                status="running",
                locked_by=worker_id,
                locked_at=now,
                attempts=jobs.c.attempts + 1,
            )
        )
        return ClaimedJob(
            id=int(row.id),
            job_type=str(row.job_type),
            payload=row.payload,
            attempts=int(row.attempts) + 1,
            max_attempts=int(row.max_attempts),
            claimed_at=now,
        )

    return run_transaction(engine, take)


def _finish(engine: Engine, job: ClaimedJob, worker_id: str, **values: Any) -> bool:
    def apply(conn: Connection) -> bool:
        result = conn.execute(
            update(jobs)
            .where(
                jobs.c.id == job.id,
                jobs.c.status == "running",
                jobs.c.locked_by == worker_id,
                jobs.c.locked_at == job.claimed_at,
            )
            .values(locked_by=None, locked_at=None, **values)
        )
        return result.rowcount == 1

    return run_transaction(engine, apply)


def complete(engine: Engine, job: ClaimedJob, worker_id: str) -> bool:
    """Marca `succeeded`; False se o job não é mais deste worker."""
    return _finish(engine, job, worker_id, status="succeeded", last_error=None)


def fail(
    engine: Engine,
    job: ClaimedJob,
    worker_id: str,
    error: str,
    *,
    now: datetime,
    retry_in: timedelta | None,
) -> str | None:
    """Registra a falha. `retry_in=None` é erro permanente (`failed`); senão volta para a fila
    depois de `retry_in`, ou `dead` se esgotou as tentativas. Devolve o novo status, ou None se
    o job não é mais deste worker."""
    values: dict[str, Any] = {"last_error": error[:MAX_ERROR_LENGTH]}
    if retry_in is None:
        status = "failed"
    elif job.attempts >= job.max_attempts:
        status = "dead"
    else:
        status = "queued"
        values["run_after"] = now + retry_in
    return status if _finish(engine, job, worker_id, status=status, **values) else None


def reclaim_orphans(
    engine: Engine, now: datetime, lock_timeout: timedelta, *, limit: int = 100
) -> int:
    """Devolve à fila (ou manda para `dead`) jobs `running` cujo lock venceu."""
    cutoff = now - lock_timeout

    def sweep(conn: Connection) -> int:
        rows = conn.execute(
            select(jobs.c.id, jobs.c.attempts, jobs.c.max_attempts, jobs.c.locked_by)
            .where(jobs.c.status == "running", jobs.c.locked_at < cutoff)
            .order_by(jobs.c.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            conn.execute(
                update(jobs)
                .where(jobs.c.id == row.id)
                .values(
                    status="dead" if row.attempts >= row.max_attempts else "queued",
                    run_after=now,
                    locked_by=None,
                    locked_at=None,
                    last_error=f"órfão: worker {row.locked_by} não concluiu em {lock_timeout}",
                )
            )
        return len(rows)

    return run_transaction(engine, sweep)


def has_pending(engine: Engine, now: datetime) -> bool:
    """Há job pronto para rodar ou em execução?"""
    with engine.connect() as conn:
        found = conn.execute(
            select(jobs.c.id)
            .where(
                or_(
                    (jobs.c.status == "queued") & (jobs.c.run_after <= now),
                    jobs.c.status == "running",
                )
            )
            .limit(1)
        ).first()
    return found is not None


def backoff(
    attempt: int,
    *,
    base: float = 5.0,
    cap: float = 300.0,
    jitter: float = 0.25,
    rand: Callable[[], float] = random.random,
) -> timedelta:
    """Espera antes da tentativa seguinte à `attempt`: dobra a cada falha, com teto e jitter."""
    delay = min(base * 2 ** (attempt - 1), cap)
    return timedelta(seconds=delay * (1 + jitter * rand()))
