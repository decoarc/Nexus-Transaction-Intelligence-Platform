from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from nexus.graph.mysql import run_mysql

pytestmark = pytest.mark.integration


@pytest.fixture
def pinned(clean_db: Engine, mysql_url: str) -> Iterator[Engine]:
    """Engine de uma conexão só: toda chamada reaproveita a mesma sessão MySQL."""
    eng = create_engine(mysql_url, pool_size=1, max_overflow=0)
    yield eng
    eng.dispose()


LONG_CTE = (
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n < 100000000) "
    "SELECT COUNT(*) FROM r"
)


def test_timeout_becomes_result(clean_db: Engine) -> None:
    with clean_db.connect() as c:  # garante que a sessão do pool aceita a CTE longa
        c.execute(text("SET SESSION cte_max_recursion_depth = 1000000000"))
    r = run_mysql(clean_db, LONG_CTE, {}, timeout_s=0.5)
    assert r.error == "timeout" and r.rows == []
    assert not r.ok


def test_list_param_expands(clean_db: Engine) -> None:
    r = run_mysql(clean_db, "SELECT 1 AS x FROM DUAL WHERE 2 IN :seeds", {"seeds": [1, 2]})
    assert r.ok and r.rows == [{"x": 1}]
    assert r.bytes_processed == 0 and r.job_seconds is None


def test_session_timeout_reset(pinned: Engine) -> None:
    run_mysql(pinned, "SELECT 1 FROM DUAL", {}, timeout_s=5)
    with pinned.connect() as c:
        assert c.execute(text("SELECT @@SESSION.max_execution_time")).scalar_one() == 0


def test_session_timeout_reset_after_error(pinned: Engine) -> None:
    with pytest.raises(DBAPIError):
        run_mysql(pinned, "SELEKT 1", {}, timeout_s=5)
    with pinned.connect() as c:
        assert c.execute(text("SELECT @@SESSION.max_execution_time")).scalar_one() == 0
