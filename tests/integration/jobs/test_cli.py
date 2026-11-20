import logging
from typing import Any

import pytest
from sqlalchemy import Engine, select, text, update
from typer.testing import CliRunner, Result

from nexus.cli import app
from nexus.config import get_settings
from nexus.db.schema import analysis_jobs
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.jobs.handlers import PURGE_IDEMPOTENCY_KEYS
from nexus.jobs.queue import enqueue, utc_now

pytestmark = pytest.mark.integration


def _cli(mysql_url: str, monkeypatch: pytest.MonkeyPatch, *args: str) -> Result:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level  # `nexus worker` troca os handlers do root
    try:
        return CliRunner().invoke(app, list(args))
    finally:
        root.handlers[:], root.level = handlers, level
        get_settings.cache_clear()


def _jobs(engine: Engine) -> list[Any]:
    with engine.connect() as c:
        return list(c.execute(select(analysis_jobs.c.job_type, analysis_jobs.c.status)).all())


def test_enqueue_detect_then_worker_until_empty(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = config_for("tiny", seed=1, pepper=get_settings().pii_pepper.get_secret_value())
    load_dataset(clean_db, cfg, reset=True)

    enq = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "detect")
    assert enq.exit_code == 0, enq.output
    total = len(_jobs(clean_db))
    assert total > 0
    assert f"{total} jobs criados" in enq.output

    work = _cli(mysql_url, monkeypatch, "worker", "--until-empty", "--poll-interval", "0.01")
    assert work.exit_code == 0, work.output
    assert f"{total} jobs processados" in work.output

    status = _cli(mysql_url, monkeypatch, "jobs", "status")
    assert status.exit_code == 0, status.output
    assert "succeeded" in status.output
    assert str(total) in status.output
    with clean_db.connect() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM risk_alerts")) > 0


def test_enqueue_detect_on_empty_database_creates_nothing(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "detect")
    assert result.exit_code == 0, result.output
    assert "nenhum job criado" in result.output
    assert "1970" not in result.output
    assert _jobs(clean_db) == []


def test_enqueue_purge(clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "purge-idempotency")
    assert result.exit_code == 0, result.output
    assert [tuple(r) for r in _jobs(clean_db)] == [(PURGE_IDEMPOTENCY_KEYS, "queued")]


def test_jobs_cli_input_errors(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = [
        ("jobs", "enqueue", "detect", "--from", "2026-01-05", "--to", "2026-01-01"),
        ("jobs", "enqueue", "detect", "--rule", "nao_existe"),
        ("jobs", "enqueue", "detect", "--from", "ontem"),
    ]
    for args in cases:
        result = _cli(mysql_url, monkeypatch, *args)
        assert result.exit_code == 1, (args, result.output)
        assert "erro:" in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, ValueError)
    assert _jobs(clean_db) == []


def test_status_shows_recent_dead_errors(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with clean_db.begin() as c:
        job_id = enqueue(c, "teste", {}, run_after=utc_now())
        c.execute(
            update(analysis_jobs)
            .where(analysis_jobs.c.id == job_id)
            .values(status="dead", attempts=5, last_error="RuntimeError: boom")
        )
    result = _cli(mysql_url, monkeypatch, "jobs", "status")
    assert result.exit_code == 0, result.output
    assert "dead" in result.output
    assert "boom" in result.output
