import threading
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, func, insert, select, text

from nexus.config import get_settings
from nexus.db.schema import analysis_jobs, idempotency_keys
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.jobs.handlers import (
    HANDLERS,
    RISK_DETECTION,
    detection_jobs,
    enqueue_detection,
    purge_expired_keys,
)
from nexus.jobs.queue import enqueue, utc_now
from nexus.jobs.worker import Worker
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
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
