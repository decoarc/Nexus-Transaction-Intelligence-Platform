"""Transação com nível de isolamento explícito e retry de deadlock (spec §6 Módulo B, ADR-003)."""

import logging
import random
import time
from collections.abc import Callable

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DBAPIError

log = logging.getLogger(__name__)

# 1205 = lock wait timeout, 1213 = deadlock. O wrapper desfaz a transação inteira (no 1205 o MySQL
# só desfaz o statement), então repetir do início é seguro.
RETRYABLE_ERRORS: frozenset[int] = frozenset({1205, 1213})


def mysql_error_code(exc: BaseException) -> int | None:
    """Código de erro do MySQL por trás de uma exceção do SQLAlchemy, se houver."""
    if isinstance(exc, DBAPIError) and exc.orig is not None and exc.orig.args:
        code = exc.orig.args[0]
        if isinstance(code, int):
            return code
    return None


def is_retryable(exc: BaseException) -> bool:
    return mysql_error_code(exc) in RETRYABLE_ERRORS


def run_transaction[T](
    engine: Engine,
    fn: Callable[[Connection], T],
    *,
    isolation_level: str = "READ COMMITTED",
    max_retries: int = 3,
    base_delay: float = 0.05,
) -> T:
    """Executa `fn` numa transação; repete a transação inteira em deadlock/lock wait timeout.

    `fn` pode ser chamada até `max_retries + 1` vezes, então não deve ter efeitos fora do banco.
    Esgotadas as tentativas, a última exceção sobe.
    """
    attempt = 0
    while True:
        try:
            with engine.connect() as conn:
                conn = conn.execution_options(isolation_level=isolation_level)
                with conn.begin():
                    return fn(conn)
        except DBAPIError as exc:
            if not is_retryable(exc) or attempt >= max_retries:
                raise
            delay = base_delay * 2**attempt * random.uniform(0.5, 1.5)
            attempt += 1
            log.warning(
                "transação repetida",
                extra={"mysql_error": mysql_error_code(exc), "attempt": attempt},
            )
            time.sleep(delay)
