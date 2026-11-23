import threading
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, func, insert, select, text

from nexus.config import get_settings
from nexus.db.schema import analysis_jobs, idempotency_keys
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.jobs import handlers
from nexus.jobs.handlers import (
    HANDLERS,
    RISK_DETECTION,
    SYNC,
    detection_jobs,
    enqueue_detection,
    purge_expired_keys,
    sync_jobs,
)
from nexus.jobs.queue import enqueue, enqueue_many, utc_now
from nexus.jobs.worker import InvalidJobError, Worker
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
from nexus.sync.catalog import TABLES
from nexus.sync.memory import InMemoryWarehouse
from tests.integration.factories import funded_account
from tests.integration.risk.alerts import alert_contents

P = Period(datetime(2026, 1, 1, 6), datetime(2026, 1, 3, 12))  # 3 dias UTC, bordas parciais


def test_detection_jobs_split_transfer_rules_by_day() -> None:
    jobs = detection_jobs(P)
    hf = [p for _, p in jobs if p["rule"] == "high_frequency"]
    assert [(p["from"], p["to"]) for p in hf] == [
        ("2026-01-01T06:00:00", "2026-01-02T00:00:00"),
        ("2026-01-02T00:00:00", "2026-01-03T00:00:00"),
        ("2026-01-03T00:00:00", "2026-01-03T12:00:00"),
    ]
    assert len(jobs) == 3 * 3 + 2
    assert {t for t, _ in jobs} == {RISK_DETECTION}


def test_detection_jobs_on_exact_day_boundaries() -> None:
    period = Period(datetime(2026, 1, 1), datetime(2026, 1, 3))
    hf = [p for _, p in detection_jobs(period, ["high_frequency"])]
    assert [p["from"] for p in hf] == ["2026-01-01T00:00:00", "2026-01-02T00:00:00"]


def test_detection_jobs_state_rules_get_whole_period() -> None:
    sd = [p for _, p in detection_jobs(P) if p["rule"] == "shared_device"]
    assert sd == [
        {"rule": "shared_device", "from": "2026-01-01T06:00:00", "to": "2026-01-03T12:00:00"}
    ]


def test_detection_jobs_empty_period_and_unknown_rule() -> None:
    assert detection_jobs(Period(P.start, P.start)) == []
    with pytest.raises(ValueError, match="nao_existe"):
        detection_jobs(P, ["nao_existe"])


def _run_workers(engine: Engine, n: int) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            Worker(engine, HANDLERS, poll_interval=0.01).run(until_empty=True)
        except BaseException as exc:  # a thread não pode engolir a falha
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(300)
    assert not any(t.is_alive() for t in threads)
    assert not errors, errors


@pytest.mark.integration
def test_detection_via_queue_equals_full_run(clean_db: Engine) -> None:
    cfg = config_for("tiny", seed=1, pepper=get_settings().pii_pepper.get_secret_value())
    load_dataset(clean_db, cfg, reset=True)
    with clean_db.connect() as c:
        period = data_period(c)
    run_detection(clean_db, period)
    full = alert_contents(clean_db)
    assert full
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM alert_evidence"))
        c.execute(text("DELETE FROM risk_alerts"))

    created = enqueue_detection(clean_db, period, now=utc_now())
    assert created == len(detection_jobs(period))
    _run_workers(clean_db, 3)

    assert alert_contents(clean_db) == full
    with clean_db.connect() as c:
        statuses = c.execute(select(analysis_jobs.c.status).distinct()).scalars().all()
    assert statuses == ["succeeded"]


@pytest.mark.integration
def test_invalid_detection_payload_fails_permanently(clean_db: Engine) -> None:
    now = utc_now()
    payloads: list[dict[str, Any]] = [
        {"rule": "nao_existe", "from": "2026-01-01T00:00:00", "to": "2026-01-02T00:00:00"},
        {},
        {"rule": "high_frequency", "from": "2026-01-02T00:00:00", "to": "2026-01-01T00:00:00"},
    ]
    with clean_db.begin() as c:
        ids = [enqueue(c, RISK_DETECTION, p, run_after=now) for p in payloads]
    Worker(clean_db, HANDLERS, poll_interval=0.01).run(until_empty=True)
    with clean_db.connect() as c:
        rows = c.execute(
            select(analysis_jobs.c.status, analysis_jobs.c.attempts).where(
                analysis_jobs.c.id.in_(ids)
            )
        ).all()
    assert {tuple(r) for r in rows} == {("failed", 1)}


@pytest.mark.integration
def test_purge_deletes_only_expired_keys_in_batches(clean_db: Engine) -> None:
    now = datetime(2026, 1, 1, 12)
    rows = [
        {
            "idem_key": f"k{i}",
            "request_hash": b"\0" * 32,
            "expires_at": now - timedelta(seconds=1) if i < 2500 else now + timedelta(hours=1),
        }
        for i in range(2503)
    ]
    with clean_db.begin() as c:
        c.execute(insert(idempotency_keys), rows)
    assert purge_expired_keys(clean_db, now, batch=1000) == 2500
    with clean_db.connect() as c:
        assert c.scalar(select(func.count()).select_from(idempotency_keys)) == 3
    assert purge_expired_keys(clean_db, now, batch=1000) == 0


def _sync_rows(engine: Engine) -> list[Any]:
    with engine.connect() as c:
        return list(
            c.execute(
                select(
                    analysis_jobs.c.status,
                    analysis_jobs.c.attempts,
                    analysis_jobs.c.run_after,
                    analysis_jobs.c.payload,
                    analysis_jobs.c.last_error,
                )
                .where(analysis_jobs.c.job_type == SYNC)
                .order_by(analysis_jobs.c.id)
            ).all()
        )


def _funded(engine: Engine, n: int) -> None:
    with engine.begin() as c:
        for _ in range(n):
            funded_account(c, 10_000)


@pytest.fixture
def sync_wh(monkeypatch: pytest.MonkeyPatch) -> InMemoryWarehouse:
    warehouse = InMemoryWarehouse()
    monkeypatch.setattr(handlers, "_warehouse", lambda: warehouse)
    return warehouse


@pytest.mark.integration
@pytest.mark.parametrize(
    "payload", [{"table": "nao_existe"}, {}, {"table": "transfers", "x": 1}, {"table": 3}]
)
def test_sync_handler_rejects_invalid_payload(
    clean_db: Engine, sync_wh: InMemoryWarehouse, payload: dict[str, Any]
) -> None:
    with pytest.raises(InvalidJobError):
        HANDLERS[SYNC](clean_db, payload)


@pytest.mark.integration
def test_sync_handler_reenqueues_when_has_more(
    clean_db: Engine, sync_wh: InMemoryWarehouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handlers, "SYNC_JOB_MAX_ROWS", 2)
    _funded(clean_db, 5)
    before = utc_now()
    HANDLERS[SYNC](clean_db, {"table": "transfers"})
    jobs = _sync_rows(clean_db)
    assert [(j.status, j.payload) for j in jobs] == [("queued", {"table": "transfers"})]
    # Sem instantâneo maduro a marca não anda: o job seguinte espera a margem, não roda já.
    assert jobs[0].run_after >= before + timedelta(minutes=5)
    assert len(sync_wh.rows["transfers"]) == 2


@pytest.mark.integration
def test_sync_handler_does_not_reenqueue_when_done(
    clean_db: Engine, sync_wh: InMemoryWarehouse
) -> None:
    _funded(clean_db, 3)
    HANDLERS[SYNC](clean_db, {"table": "transfers"})
    assert _sync_rows(clean_db) == []
    assert len(sync_wh.rows["transfers"]) == 3


@pytest.mark.integration
def test_worker_runs_sync_jobs_until_done(clean_db: Engine, sync_wh: InMemoryWarehouse) -> None:
    _funded(clean_db, 5)
    with clean_db.begin() as c:
        # A margem padrão de 5 min deixa linhas recém-criadas fora do corte das mutáveis.
        for table in ("customers", "accounts", "account_devices", "risk_alerts"):
            c.execute(text(f"UPDATE `{table}` SET updated_at = updated_at - INTERVAL 10 MINUTE"))
        enqueue_many(c, sync_jobs(list(TABLES)), run_after=utc_now())
    Worker(clean_db, HANDLERS, poll_interval=0.01).run(until_empty=True)

    with clean_db.connect() as c:
        for name in TABLES:
            expected = c.scalar(text(f"SELECT COUNT(*) FROM `{name}`"))
            assert len(sync_wh.rows.get(name, {})) == expected, name
    # O job de append lê tudo até o instantâneo (que só amadurece depois): nada ficou na fila.
    assert {j.status for j in _sync_rows(clean_db)} == {"succeeded"}


@pytest.mark.integration
def test_sync_handler_busy_is_transient(clean_db: Engine, sync_wh: InMemoryWarehouse) -> None:
    _funded(clean_db, 2)
    with clean_db.begin() as c:
        enqueue(c, SYNC, {"table": "transfers"}, run_after=utc_now())
    with clean_db.connect() as holder:
        assert holder.execute(text("SELECT GET_LOCK('nexus_sync:transfers', 0)")).scalar() == 1
        try:
            Worker(clean_db, HANDLERS, poll_interval=0.01).run(until_empty=True)
        finally:
            holder.execute(text("SELECT RELEASE_LOCK('nexus_sync:transfers')"))
    (job,) = _sync_rows(clean_db)
    assert (job.status, job.attempts) == ("queued", 1)
    assert "trava ocupada" in job.last_error


@pytest.mark.integration
def test_sync_handler_missing_project_is_permanent(
    clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXUS_BQ_PROJECT", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(InvalidJobError, match="NEXUS_BQ_PROJECT"):
            HANDLERS[SYNC](clean_db, {"table": "transfers"})
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_sync_handler_nonempty_target_without_mark_is_permanent(
    clean_db: Engine, sync_wh: InMemoryWarehouse
) -> None:
    _funded(clean_db, 2)
    HANDLERS[SYNC](clean_db, {"table": "transfers"})
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM sync_state"))
    with pytest.raises(InvalidJobError, match="--recreate"):
        HANDLERS[SYNC](clean_db, {"table": "transfers"})
