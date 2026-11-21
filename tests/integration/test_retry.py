import threading
from collections import Counter
from collections.abc import Iterator

import pymysql
import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import OperationalError

from nexus.db.retry import collect_retries, run_transaction

pytestmark = pytest.mark.integration

WAIT = 15  # segundos; nenhum passo deve chegar perto disso


@pytest.fixture
def probe(clean_db: Engine) -> Iterator[Engine]:
    """Tabela própria do teste, removida no fim para não sujar o `alembic check`."""
    with clean_db.begin() as c:
        c.execute(text("CREATE TABLE retry_probe (id INT PRIMARY KEY, v INT) ENGINE=InnoDB"))
        c.execute(
            text("INSERT INTO retry_probe (id, v) VALUES (:id, 0)"),
            [{"id": i} for i in range(1, 61)],
        )
    try:
        yield clean_db
    finally:
        with clean_db.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS retry_probe"))


def _db_error(code: int) -> OperationalError:
    return OperationalError("SELECT 1", {}, pymysql.err.OperationalError(code, "simulado"))


def _deadlock_once(probe: Engine) -> tuple[str, int]:
    """Provoca um deadlock real em que `fn` é a vítima; devolve (resultado, tentativas)."""
    heavy_holds_2 = threading.Event()
    fn_holds_1 = threading.Event()
    heavy_errors: list[BaseException] = []

    def heavy() -> None:
        # Transação "pesada": muitas linhas alteradas, então o InnoDB escolhe a outra como vítima.
        try:
            with probe.connect() as conn, conn.begin():
                conn.execute(text("UPDATE retry_probe SET v = v + 1 WHERE id BETWEEN 3 AND 60"))
                conn.execute(text("SELECT v FROM retry_probe WHERE id = 2 FOR UPDATE"))
                heavy_holds_2.set()
                assert fn_holds_1.wait(WAIT)
                conn.execute(text("SELECT v FROM retry_probe WHERE id = 1 FOR UPDATE"))
        except BaseException as exc:
            heavy_errors.append(exc)

    attempts: list[int] = []

    def fn(conn: Connection) -> str:
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            assert heavy_holds_2.wait(WAIT)
            conn.execute(text("SELECT v FROM retry_probe WHERE id = 1 FOR UPDATE"))
            fn_holds_1.set()
        conn.execute(text("SELECT v FROM retry_probe WHERE id = 1 FOR UPDATE"))
        conn.execute(text("SELECT v FROM retry_probe WHERE id = 2 FOR UPDATE"))
        return "ok"

    t = threading.Thread(target=heavy)
    t.start()
    result = run_transaction(probe, fn, base_delay=0.01)
    t.join(WAIT)

    assert not t.is_alive()
    assert heavy_errors == [], f"a transação pesada não deveria ser a vítima: {heavy_errors}"
    return result, len(attempts)


def test_retries_real_deadlock_and_succeeds(probe: Engine) -> None:
    assert _deadlock_once(probe) == ("ok", 2)


def test_collect_retries_counts_real_deadlock(probe: Engine) -> None:
    with collect_retries() as stats:
        _deadlock_once(probe)
    assert stats.retries == Counter({1213: 1})
    assert stats.exhausted == Counter()


def test_collect_retries_counts_exhaustion(clean_db: Engine) -> None:
    def fn(conn: Connection) -> None:
        raise _db_error(1205)

    with collect_retries() as stats, pytest.raises(OperationalError):
        run_transaction(clean_db, fn, max_retries=2, base_delay=0)
    assert stats.retries == Counter({1205: 2})
    assert stats.exhausted == Counter({1205: 1})


def test_collect_retries_ignores_other_errors(clean_db: Engine) -> None:
    def fn(conn: Connection) -> None:
        raise _db_error(1062)

    with collect_retries() as stats, pytest.raises(OperationalError):
        run_transaction(clean_db, fn, base_delay=0)
    assert stats.retries == Counter() and stats.exhausted == Counter()


def test_no_collector_outside_context(probe: Engine) -> None:
    with collect_retries() as stats:
        pass
    _deadlock_once(probe)
    assert stats.retries == Counter()


def test_gives_up_after_max_retries(clean_db: Engine) -> None:
    calls: list[int] = []

    def fn(conn: Connection) -> None:
        calls.append(1)
        raise _db_error(1213)

    with pytest.raises(OperationalError):
        run_transaction(clean_db, fn, max_retries=3, base_delay=0)
    assert len(calls) == 4


def test_retries_lock_wait_timeout(clean_db: Engine) -> None:
    calls: list[int] = []

    def fn(conn: Connection) -> str:
        calls.append(1)
        if len(calls) == 1:
            raise _db_error(1205)
        return "ok"

    assert run_transaction(clean_db, fn, base_delay=0) == "ok"
    assert len(calls) == 2


def test_does_not_retry_other_errors(clean_db: Engine) -> None:
    calls: list[int] = []

    def fn(conn: Connection) -> None:
        calls.append(1)
        raise _db_error(1062)

    with pytest.raises(OperationalError):
        run_transaction(clean_db, fn, base_delay=0)
    assert len(calls) == 1


def test_uses_read_committed(clean_db: Engine) -> None:
    level = run_transaction(clean_db, lambda c: c.scalar(text("SELECT @@transaction_isolation")))
    assert level == "READ-COMMITTED"
