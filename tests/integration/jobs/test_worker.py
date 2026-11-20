import json
import logging
import signal
import threading
import time
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, update
from sqlalchemy.exc import OperationalError

from nexus.api.logging import JsonFormatter
from nexus.db.schema import analysis_jobs
from nexus.jobs.queue import enqueue
from nexus.jobs.worker import Handler, InvalidJobError, Worker, install_signal_handlers

pytestmark = pytest.mark.integration

NOW = datetime(2026, 1, 1, 12)


def _worker(engine: Engine, handlers: Mapping[str, Handler], **kw: Any) -> Worker:
    kw.setdefault("clock", lambda: NOW)
    kw.setdefault("poll_interval", 0.01)
    kw.setdefault("retry_delay", lambda attempt: timedelta(0))
    return Worker(engine, handlers, **kw)


def _add(engine: Engine, job_type: str = "teste", max_attempts: int = 5, **payload: Any) -> int:
    with engine.begin() as c:
        return enqueue(c, job_type, payload, run_after=NOW, max_attempts=max_attempts)


def _row(engine: Engine, job_id: int) -> Any:
    with engine.connect() as c:
        return c.execute(select(analysis_jobs).where(analysis_jobs.c.id == job_id)).one()


class _JsonLines(logging.Handler):
    """Formata no momento do log, como o handler real (o ContextVar só vale durante o job)."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(JsonFormatter().format(record)))


@pytest.fixture
def json_logs() -> Iterator[_JsonLines]:
    handler = _JsonLines()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


def test_parallel_workers_never_run_a_job_twice(clean_db: Engine) -> None:
    ids = [_add(clean_db, n=i) for i in range(60)]
    seen: list[int] = []
    lock = threading.Lock()

    def record(engine: Engine, payload: dict[str, Any]) -> None:
        time.sleep(0.005)
        with lock:
            seen.append(int(payload["n"]))

    barrier = threading.Barrier(4)
    totals: list[int] = []

    def run() -> None:
        worker = _worker(clean_db, {"teste": record})
        barrier.wait(30)
        totals.append(worker.run(until_empty=True))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not any(t.is_alive() for t in threads)

    assert sorted(seen) == list(range(60))
    assert sum(totals) == 60
    with clean_db.connect() as c:
        statuses = c.execute(
            select(analysis_jobs.c.status).where(analysis_jobs.c.id.in_(ids))
        ).scalars()
        assert set(statuses) == {"succeeded"}


def test_failing_job_is_retried_then_dead(clean_db: Engine) -> None:
    job_id = _add(clean_db, max_attempts=3)

    def boom(engine: Engine, payload: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    assert _worker(clean_db, {"teste": boom}).run(until_empty=True) == 3
    row = _row(clean_db, job_id)
    assert (row.status, row.attempts) == ("dead", 3)
    assert "RuntimeError: boom" in row.last_error


def test_failure_waits_for_backoff(clean_db: Engine) -> None:
    job_id = _add(clean_db)

    def boom(engine: Engine, payload: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    worker = _worker(clean_db, {"teste": boom}, retry_delay=lambda attempt: timedelta(seconds=5))
    assert worker.run(until_empty=True) == 1  # o job volta para daqui a 5 s: nada mais pronto
    row = _row(clean_db, job_id)
    assert (row.status, row.attempts, row.run_after) == ("queued", 1, NOW + timedelta(seconds=5))


def test_job_succeeds_after_transient_failure(clean_db: Engine) -> None:
    job_id = _add(clean_db)
    calls: list[int] = []

    def flaky(engine: Engine, payload: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("passageiro")

    _worker(clean_db, {"teste": flaky}).run(until_empty=True)
    row = _row(clean_db, job_id)
    assert (row.status, row.attempts, row.last_error) == ("succeeded", 2, None)


def test_unknown_type_and_invalid_payload_fail_permanently(clean_db: Engine) -> None:
    unknown = _add(clean_db, job_type="nao_existe")
    invalid = _add(clean_db)

    def reject(engine: Engine, payload: dict[str, Any]) -> None:
        raise InvalidJobError("payload sem campo x")

    _worker(clean_db, {"teste": reject}).run(until_empty=True)
    u, i = _row(clean_db, unknown), _row(clean_db, invalid)
    assert (u.status, u.attempts) == ("failed", 1)
    assert "nao_existe" in u.last_error
    assert (i.status, i.attempts) == ("failed", 1)
    assert "payload sem campo x" in i.last_error


def test_lost_job_result_is_discarded_and_logged(clean_db: Engine, json_logs: _JsonLines) -> None:
    job_id = _add(clean_db)

    def stolen(engine: Engine, payload: dict[str, Any]) -> None:
        with engine.begin() as c:  # simula recuperação como órfão e posse por outro worker
            c.execute(
                update(analysis_jobs).where(analysis_jobs.c.id == job_id).values(locked_by="outro")
            )
        worker.stop()  # o job segue running com outro dono; sem isso o worker esperaria por ele

    worker = _worker(clean_db, {"teste": stolen})
    assert worker.run(until_empty=True) == 1
    row = _row(clean_db, job_id)
    assert (row.status, row.locked_by) == ("running", "outro")
    lost = [e for e in json_logs.lines if e["message"] == "job_lost"]
    assert len(lost) == 1 and lost[0]["job_id"] == job_id


def test_sigterm_finishes_current_job_and_stops(clean_db: Engine) -> None:
    first = _add(clean_db)
    second = _add(clean_db)

    def slow(engine: Engine, payload: dict[str, Any]) -> None:
        signal.raise_signal(signal.SIGTERM)
        time.sleep(0.05)

    worker = _worker(clean_db, {"teste": slow})
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        install_signal_handlers(worker)
        assert worker.run() == 1  # sem until_empty: só para por causa do sinal
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    assert _row(clean_db, first).status == "succeeded"
    assert (_row(clean_db, second).status, _row(clean_db, second).attempts) == ("queued", 0)


def test_keyboard_interrupt_in_handler_leaves_job_running(clean_db: Engine) -> None:
    job_id = _add(clean_db)

    def interrupted(engine: Engine, payload: dict[str, Any]) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _worker(clean_db, {"teste": interrupted}).run(until_empty=True)
    assert _row(clean_db, job_id).status == "running"


def test_worker_reclaims_orphans_before_claiming(clean_db: Engine) -> None:
    job_id = _add(clean_db)
    with clean_db.begin() as c:
        c.execute(
            update(analysis_jobs)
            .where(analysis_jobs.c.id == job_id)
            .values(
                status="running",
                locked_by="morto",
                locked_at=NOW - timedelta(minutes=11),
                attempts=1,
            )
        )
    done: list[int] = []
    _worker(clean_db, {"teste": lambda e, p: done.append(1)}).run(until_empty=True)
    row = _row(clean_db, job_id)
    assert (row.status, row.attempts) == ("succeeded", 2)
    assert done == [1]


def test_logs_carry_job_id(clean_db: Engine, json_logs: _JsonLines) -> None:
    job_id = _add(clean_db)

    def chatty(engine: Engine, payload: dict[str, Any]) -> None:
        logging.getLogger("nexus.teste").info("dentro")

    _worker(clean_db, {"teste": chatty}, worker_id="w-teste").run(until_empty=True)
    inside = [e for e in json_logs.lines if e["message"] == "dentro"]
    assert inside and inside[0]["job_id"] == job_id
    events = {e["message"]: e for e in json_logs.lines if e.get("job_id") == job_id}
    assert {"job_claimed", "job_succeeded"} <= set(events)
    assert events["job_claimed"]["worker_id"] == "w-teste"
    assert events["job_claimed"]["job_type"] == "teste"
    assert events["job_claimed"]["attempt"] == 1


def test_worker_survives_transient_database_errors(
    clean_db: Engine, json_logs: _JsonLines, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nexus.jobs.worker as worker_module

    job_id = _add(clean_db)
    from nexus.jobs.queue import claim as real_claim

    calls: list[int] = []

    def flaky_claim(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:  # MySQL reiniciando: conexão perdida
            raise OperationalError("SELECT 1", {}, Exception("(2013, 'Lost connection')"))
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(worker_module, "claim", flaky_claim)
    assert _worker(clean_db, {"teste": lambda e, p: None}).run(until_empty=True) == 1
    assert _row(clean_db, job_id).status == "succeeded"
    assert any(e["message"] == "worker_db_error" for e in json_logs.lines)


def test_non_object_payload_fails_instead_of_blocking_the_queue(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        bad = c.execute(
            insert(analysis_jobs).values(job_type="teste", payload=[1, 2], run_after=NOW)
        ).lastrowid
    good = _add(clean_db)
    done: list[int] = []
    _worker(clean_db, {"teste": lambda e, p: done.append(1)}).run(until_empty=True)
    b = _row(clean_db, bad)
    assert (b.status, b.attempts) == ("failed", 1)
    assert _row(clean_db, good).status == "succeeded"
    assert done == [1]
