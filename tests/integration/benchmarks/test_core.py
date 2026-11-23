from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text

from benchmarks.core import (
    BenchContext,
    capture_statements,
    ensure_profile,
    environment,
    explain_analyze,
    main_statement,
    mark_dirty,
    read_bench_state,
    set_buffer_pool,
)
from nexus.db.engine import make_engine
from nexus.generator.config import config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset
from nexus.transfers.queries import list_transfers

pytestmark = pytest.mark.integration


def test_ensure_profile_reuses_matching_mark(bench_ctx: BenchContext) -> None:
    assert ensure_profile(bench_ctx, reset=False) is False


def test_ensure_profile_reloads_when_dirty(bench_ctx: BenchContext) -> None:
    mark_dirty(bench_ctx.engine)
    assert ensure_profile(bench_ctx, reset=True) is True
    with bench_ctx.engine.connect() as c:
        state = read_bench_state(c)
    assert state is not None and state.dirty is False


def test_ensure_profile_refuses_foreign_data_without_reset(
    clean_db: Engine, mysql_url: str, tmp_path: Path
) -> None:
    engine = make_engine(mysql_url, local_infile=True)
    try:
        load_dataset(clean_db, config_for("tiny", 1, "pepper-de-teste-0123456789"), reset=True)
        ctx = BenchContext(engine, "tiny", 7, "pepper-de-teste-0123456789", 1, True, tmp_path)

        def checksum() -> object:
            with engine.connect() as c:
                return c.execute(text("CHECKSUM TABLE transfers")).one()[1]

        before = checksum()
        with pytest.raises(DatabaseNotEmptyError):
            ensure_profile(ctx, reset=False)
        assert checksum() == before
    finally:
        engine.dispose()


def test_explain_analyze_of_captured_api_query(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as conn:
        captured = capture_statements(
            conn,
            lambda c: list_transfers(
                c,
                account_id=None,
                status=None,
                created_from=None,
                created_to=None,
                limit=50,
                cursor=None,
            ),
        )
        statement, params = main_statement(captured)
        assert "actual time" in explain_analyze(conn, statement, params)


def test_alembic_check_ignores_bench_tables(
    bench_ctx: BenchContext, alembic_config: Config
) -> None:
    with bench_ctx.engine.begin() as c:
        c.execute(text("CREATE TABLE bench_transfers_part (id INT PRIMARY KEY)"))
    command.check(alembic_config)


def test_environment_has_versions_and_counts(bench_ctx: BenchContext) -> None:
    with bench_ctx.engine.connect() as conn:
        env = environment(conn)
    assert env["mysql"].startswith("8.4")
    assert int(env["transfers"]) > 0
    for key in (
        "buffer_pool",
        "ledger_entries",
        "accounts",
        "host",
        "cpus",
        "ram",
        "commit",
        "date",
    ):
        assert key in env


def test_set_buffer_pool_without_admin_reports_current() -> None:
    assert "valor atual" in set_buffer_pool(None)
