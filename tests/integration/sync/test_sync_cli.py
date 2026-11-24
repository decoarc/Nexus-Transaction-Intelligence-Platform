import logging
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from typer.testing import CliRunner, Result

from nexus.cli import app
from nexus.config import get_settings
from nexus.db.schema import analysis_jobs
from nexus.sync.catalog import TABLES
from nexus.sync.memory import InMemoryWarehouse
from tests.integration.factories import funded_account

pytestmark = pytest.mark.integration


def _cli(
    mysql_url: str, monkeypatch: pytest.MonkeyPatch, *args: str, env: dict[str, str] | None = None
) -> Result:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        return CliRunner().invoke(app, list(args))
    finally:
        root.handlers[:], root.level = handlers, level
        get_settings.cache_clear()


@pytest.fixture
def wh(monkeypatch: pytest.MonkeyPatch) -> InMemoryWarehouse:
    warehouse = InMemoryWarehouse()
    monkeypatch.setattr("nexus.cli.make_warehouse", lambda settings: warehouse)
    return warehouse


def _accounts(engine: Engine, n: int = 3) -> None:
    with engine.begin() as c:
        for _ in range(n):
            funded_account(c, 10_000)


def _jobs(engine: Engine) -> list[Any]:
    with engine.connect() as c:
        return list(c.execute(select(analysis_jobs.c.job_type, analysis_jobs.c.payload)).all())


QUIET = ("sync", "run", "--lag", "0", "--quiet-db")


def test_sync_run_quiet_then_verify_ok(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    run = _cli(mysql_url, monkeypatch, *QUIET)
    assert run.exit_code == 0, run.output
    lines = [line.split(":")[0] for line in run.output.splitlines() if line]
    assert lines == list(TABLES)
    assert "transfers: 3 linhas" in run.output
    assert len(wh.rows["transfers"]) == 3

    verify = _cli(mysql_url, monkeypatch, "sync", "verify")
    assert verify.exit_code == 0, verify.output
    assert "DIVERGENTE" not in verify.output
    assert verify.output.count(": ok") == len(TABLES)


def test_sync_run_lag_zero_without_quiet_exits_1(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    result = _cli(mysql_url, monkeypatch, "sync", "run", "--lag", "0")
    assert result.exit_code == 1
    assert "--lag 0 exige --quiet-db" in result.output


def test_sync_run_invalid_lag_exits_2(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    for bad in ("abc", "5d", "-3m", "m"):
        result = _cli(mysql_url, monkeypatch, "sync", "run", "--lag", bad)
        assert result.exit_code == 2, (bad, result.output)


def test_sync_run_unknown_table_exits_1(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    result = _cli(mysql_url, monkeypatch, *QUIET, "--table", "nao_existe")
    assert result.exit_code == 1
    assert "nao_existe" in result.output


def test_sync_without_project_exits_1_without_traceback(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _cli(mysql_url, monkeypatch, *QUIET, env={"NEXUS_BQ_PROJECT": ""})
    assert result.exit_code == 1
    assert "NEXUS_BQ_PROJECT" in result.output
    assert "Traceback" not in result.output


def test_sync_run_reports_busy_table_and_continues(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    with clean_db.connect() as holder:
        assert holder.execute(text("SELECT GET_LOCK('nexus_sync:transfers', 0)")).scalar() == 1
        try:
            result = _cli(mysql_url, monkeypatch, *QUIET)
        finally:
            holder.execute(text("SELECT RELEASE_LOCK('nexus_sync:transfers')"))
    assert result.exit_code == 0, result.output
    assert "transfers: ocupada, pulada" in result.output
    assert "ledger_entries: " in result.output
    assert not wh.rows.get("transfers")
    assert len(wh.rows["customers"]) == 3


def test_sync_status_lists_watermarks(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    assert _cli(mysql_url, monkeypatch, *QUIET).exit_code == 0
    status = _cli(mysql_url, monkeypatch, "sync", "status")
    assert status.exit_code == 0, status.output
    for name in TABLES:
        assert name in status.output
    row = next(line for line in status.output.splitlines() if line.startswith("transfers"))
    assert "id=3" in row
    assert row.split()[-1] == "3"


def test_verify_exits_1_on_divergence(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    assert _cli(mysql_url, monkeypatch, *QUIET).exit_code == 0
    wh.rows["transfers"].popitem()
    result = _cli(mysql_url, monkeypatch, "sync", "verify")
    assert result.exit_code == 1
    assert "transfers: DIVERGENTE" in result.output
    assert "customers: ok" in result.output


def test_verify_reports_never_synced_table_as_failure(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    result = _cli(mysql_url, monkeypatch, "sync", "verify")
    assert result.exit_code == 1
    assert "transfers: nunca sincronizada" in result.output
    assert "customers: nunca sincronizada" in result.output
    assert "risk_alerts: ok" in result.output  # vazia dos dois lados


def test_enqueue_sync_creates_one_job_per_table(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "sync")
    assert result.exit_code == 0, result.output
    assert "8 jobs criados" in result.output
    jobs = _jobs(clean_db)
    assert {t for t, _ in jobs} == {"sync"}
    assert sorted(p["table"] for _, p in jobs) == sorted(TABLES)

    one = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "sync", "--table", "transfers")
    assert one.exit_code == 0, one.output
    assert "1 jobs criados" in one.output
    assert len(_jobs(clean_db)) == 9

    bad = _cli(mysql_url, monkeypatch, "jobs", "enqueue", "sync", "--table", "nao_existe")
    assert bad.exit_code == 1


def test_resync_after_reseed_requires_recreate(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    assert _cli(mysql_url, monkeypatch, *QUIET).exit_code == 0
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM sync_state"))  # o que `nexus seed --reset` faz com a marca
    blocked = _cli(mysql_url, monkeypatch, *QUIET)
    assert blocked.exit_code == 1
    assert "erro: " in blocked.output
    assert "nexus sync init --recreate" in blocked.output
    assert "Traceback" not in blocked.output

    recreate = _cli(mysql_url, monkeypatch, "sync", "init", "--recreate")
    assert recreate.exit_code == 0, recreate.output
    assert all(not rows for rows in wh.rows.values())
    with clean_db.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM sync_state")).scalar_one() == 0

    again = _cli(mysql_url, monkeypatch, *QUIET)
    assert again.exit_code == 0, again.output
    verify = _cli(mysql_url, monkeypatch, "sync", "verify")
    assert verify.exit_code == 0, verify.output


def test_init_recreate_respects_table(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    assert _cli(mysql_url, monkeypatch, *QUIET).exit_code == 0
    result = _cli(mysql_url, monkeypatch, "sync", "init", "--recreate", "--table", "transfers")
    assert result.exit_code == 0, result.output
    assert wh.rows["transfers"] == {}
    assert len(wh.rows["customers"]) == 3
    with clean_db.connect() as c:
        names = set(c.execute(text("SELECT table_name FROM sync_state")).scalars())
    assert "transfers" not in names
    assert "customers" in names


def test_verify_reports_pending_snapshot(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, wh: InMemoryWarehouse
) -> None:
    _accounts(clean_db)
    run = _cli(mysql_url, monkeypatch, "sync", "run", "--table", "transfers")  # margem padrão
    assert run.exit_code == 0, run.output
    assert len(wh.rows["transfers"]) == 3  # copiado, mas a marca espera o instantâneo amadurecer
    result = _cli(mysql_url, monkeypatch, "sync", "verify", "--table", "transfers")
    assert result.exit_code == 1
    assert "transfers: marca ainda não avançou (instantâneo pendente)" in result.output
    assert "nunca sincronizada" not in result.output
