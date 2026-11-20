import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, select, text, update

from nexus.db.schema import analysis_jobs
from nexus.jobs.queue import (
    MAX_ERROR_LENGTH,
    ClaimedJob,
    claim,
    complete,
    enqueue,
    enqueue_many,
    fail,
    has_pending,
    reclaim_orphans,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 1, 1, 12)


def _add(engine: Engine, run_after: datetime = NOW, **payload: Any) -> int:
    with engine.begin() as c:
        return enqueue(c, "teste", payload, run_after=run_after)


def _row(engine: Engine, job_id: int) -> Any:
    with engine.connect() as c:
        return c.execute(select(analysis_jobs).where(analysis_jobs.c.id == job_id)).one()


def _force(engine: Engine, job_id: int, **values: Any) -> None:
    with engine.begin() as c:
        c.execute(update(analysis_jobs).where(analysis_jobs.c.id == job_id).values(**values))


def test_claim_takes_oldest_ready_job_and_marks_running(clean_db: Engine) -> None:
    _add(clean_db, NOW - timedelta(minutes=1), n=1)
    oldest = _add(clean_db, NOW - timedelta(minutes=2), n=2, nested={"a": [1, 2]})
    _add(clean_db, NOW + timedelta(minutes=1), n=3)

    job = claim(clean_db, "w1", NOW)

    assert job is not None
    assert job.id == oldest
    assert job.payload == {"n": 2, "nested": {"a": [1, 2]}}
    assert (job.attempts, job.max_attempts, job.claimed_at) == (1, 5, NOW)
    row = _row(clean_db, oldest)
    assert (row.status, row.locked_by, row.locked_at, row.attempts) == ("running", "w1", NOW, 1)


def test_claim_skips_future_and_returns_none_when_empty(clean_db: Engine) -> None:
    assert claim(clean_db, "w1", NOW) is None
    later = NOW + timedelta(seconds=1)
    job_id = _add(clean_db, later)
    assert claim(clean_db, "w1", NOW) is None
    job = claim(clean_db, "w1", later)
    assert job is not None and job.id == job_id
    assert claim(clean_db, "w1", later) is None  # já está running


def test_claim_skips_locked_row_without_waiting(clean_db: Engine) -> None:
    first = _add(clean_db, NOW - timedelta(minutes=1))
    second = _add(clean_db, NOW)
    with clean_db.connect() as holder, holder.begin():
        holder.execute(
            text("SELECT id FROM analysis_jobs WHERE id = :id FOR UPDATE"), {"id": first}
        )
        started = time.perf_counter()
        job = claim(clean_db, "w2", NOW)
        elapsed = time.perf_counter() - started
    assert job is not None and job.id == second
    assert elapsed < 1.0


def test_enqueue_many_inserts_all(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        n = enqueue_many(c, [("a", {"x": 1}), ("b", {})], run_after=NOW)
    assert n == 2
    with clean_db.begin() as c:
        assert enqueue_many(c, [], run_after=NOW) == 0
    with clean_db.connect() as c:
        rows = c.execute(select(analysis_jobs.c.job_type, analysis_jobs.c.status)).all()
    assert sorted(tuple(r) for r in rows) == [("a", "queued"), ("b", "queued")]


def _claimed(engine: Engine, worker: str = "w1") -> ClaimedJob:
    job = claim(engine, worker, NOW)
    assert job is not None
    return job


def test_complete_with_fence(clean_db: Engine) -> None:
    job_id = _add(clean_db)
    _force(clean_db, job_id, last_error="erro antigo")
    job = _claimed(clean_db)
    assert complete(clean_db, job, "w1") is True
    row = _row(clean_db, job_id)
    assert (row.status, row.locked_by, row.locked_at, row.last_error) == (
        "succeeded",
        None,
        None,
        None,
    )

    other_id = _add(clean_db)
    stale = _claimed(clean_db)
    _force(clean_db, other_id, locked_by="outro")  # recuperado e pego por outro worker
    assert complete(clean_db, stale, "w1") is False
    assert _row(clean_db, other_id).status == "running"
    # mesma posse com outro locked_at (segunda posse do mesmo worker) também é recusada
    _force(clean_db, other_id, locked_by="w1", locked_at=NOW + timedelta(seconds=1))
    assert complete(clean_db, stale, "w1") is False


def test_fail_retry_dead_and_failed(clean_db: Engine) -> None:
    job_id = _add(clean_db)
    job = _claimed(clean_db)
    status = fail(clean_db, job, "w1", "x" * 5000, now=NOW, retry_in=timedelta(seconds=5))
    assert status == "queued"
    row = _row(clean_db, job_id)
    assert (row.status, row.run_after, row.locked_by, row.locked_at) == (
        "queued",
        NOW + timedelta(seconds=5),
        None,
        None,
    )
    assert len(row.last_error) == MAX_ERROR_LENGTH

    _force(clean_db, job_id, attempts=4, run_after=NOW)
    last = _claimed(clean_db)  # 5ª tentativa
    assert fail(clean_db, last, "w1", "boom", now=NOW, retry_in=timedelta(seconds=5)) == "dead"
    assert _row(clean_db, job_id).status == "dead"

    other = _add(clean_db)
    job = _claimed(clean_db)
    assert fail(clean_db, job, "w1", "payload inválido", now=NOW, retry_in=None) == "failed"
    assert (_row(clean_db, other).status, _row(clean_db, other).attempts) == ("failed", 1)

    fenced = _add(clean_db)
    job = _claimed(clean_db)
    _force(clean_db, fenced, locked_by="outro")
    assert fail(clean_db, job, "w1", "x", now=NOW, retry_in=None) is None
    assert _row(clean_db, fenced).status == "running"


def test_reclaim_orphans(clean_db: Engine) -> None:
    stale = _add(clean_db)
    fresh = _add(clean_db)
    exhausted = _add(clean_db)
    _force(
        clean_db,
        stale,
        status="running",
        locked_by="morto",
        locked_at=NOW - timedelta(minutes=11),
        attempts=1,
    )
    _force(
        clean_db,
        fresh,
        status="running",
        locked_by="vivo",
        locked_at=NOW - timedelta(minutes=9),
        attempts=1,
    )
    _force(
        clean_db,
        exhausted,
        status="running",
        locked_by="morto",
        locked_at=NOW - timedelta(minutes=30),
        attempts=5,
    )

    assert reclaim_orphans(clean_db, NOW, timedelta(minutes=10)) == 2

    row = _row(clean_db, stale)
    assert (row.status, row.run_after, row.locked_by, row.locked_at) == ("queued", NOW, None, None)
    assert "órfão" in row.last_error and "morto" in row.last_error
    assert _row(clean_db, fresh).status == "running"
    assert _row(clean_db, exhausted).status == "dead"
    assert reclaim_orphans(clean_db, NOW, timedelta(minutes=10)) == 0


def test_has_pending(clean_db: Engine) -> None:
    assert has_pending(clean_db, NOW) is False
    job_id = _add(clean_db, NOW + timedelta(minutes=1))
    assert has_pending(clean_db, NOW) is False  # só um job futuro
    assert has_pending(clean_db, NOW + timedelta(minutes=1)) is True
    _force(clean_db, job_id, status="running")
    assert has_pending(clean_db, NOW) is True
    _force(clean_db, job_id, status="succeeded")
    assert has_pending(clean_db, NOW) is False
