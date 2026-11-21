"""Transação com nível de isolamento explícito e retry de deadlock (spec §6 Módulo B, ADR-003)."""

import logging
import random
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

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


# eq=False: igualdade por identidade. Coletores aninhados recebem os mesmos eventos e seriam
# "iguais" por valor, então o remove de um tiraria o outro da lista.
@dataclass(eq=False)
class RetryStats:
    """Contagem por código MySQL de repetições e de esgotamentos (erro repetível que subiu)."""

    retries: Counter[int] = field(default_factory=Counter)
    exhausted: Counter[int] = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, kind: Literal["retry", "exhausted"], code: int) -> None:
        with self._lock:
            (self.retries if kind == "retry" else self.exhausted)[code] += 1


# Lista global, não ContextVar: o coletor precisa enxergar as threads que o benchmark cria.
_collectors: list[RetryStats] = []
_collectors_lock = threading.Lock()


@contextmanager
def collect_retries() -> Iterator[RetryStats]:
    """Registra um coletor que recebe as repetições de `run_transaction` em qualquer thread."""
    stats = RetryStats()
    with _collectors_lock:
        _collectors.append(stats)
    try:
        yield stats
    finally:
        with _collectors_lock:
            _collectors[:] = [c for c in _collectors if c is not stats]


def _record(kind: Literal["retry", "exhausted"], code: int | None) -> None:
    if not _collectors or code is None:  # sem coletor, custa só esta checagem
        return
    with _collectors_lock:
        active = list(_collectors)
    for stats in active:
        stats.record(kind, code)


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
            if not is_retryable(exc):
                raise
            if attempt >= max_retries:
                _record("exhausted", mysql_error_code(exc))
                raise
            _record("retry", mysql_error_code(exc))
            delay = base_delay * 2**attempt * random.uniform(0.5, 1.5)
            attempt += 1
            log.warning(
                "transação repetida",
                extra={"mysql_error": mysql_error_code(exc), "attempt": attempt},
            )
            time.sleep(delay)
