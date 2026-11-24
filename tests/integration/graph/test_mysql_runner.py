import pytest
from sqlalchemy import Engine, text

from nexus.graph.mysql import run_mysql

pytestmark = pytest.mark.integration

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


def test_session_timeout_reset(clean_db: Engine) -> None:
    run_mysql(clean_db, "SELECT 1 FROM DUAL", {}, timeout_s=5)
    with clean_db.connect() as c:
        assert c.execute(text("SELECT @@SESSION.max_execution_time")).scalar_one() == 0
