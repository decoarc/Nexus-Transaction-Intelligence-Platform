"""Executor MySQL das consultas do benchmark, com teto de tempo por sessão."""

import time
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Engine as SqlEngine
from sqlalchemy import bindparam, text
from sqlalchemy.exc import DBAPIError

from nexus.graph.model import QueryResult

ER_QUERY_TIMEOUT = 3024  # tempo máximo de execução excedido (MAX_EXECUTION_TIME)


def _is_timeout(exc: DBAPIError) -> bool:
    args: tuple[Any, ...] = tuple(getattr(exc.orig, "args", ()))
    return bool(args) and args[0] == ER_QUERY_TIMEOUT


def run_mysql(
    engine: SqlEngine, text_: str, params: Mapping[str, Any], timeout_s: float = 120
) -> QueryResult:
    """Roda a consulta; estouro de tempo vira `error="timeout"`, não exceção."""
    stmt = text(text_)
    expanding = [k for k, v in params.items() if isinstance(v, list | tuple | set | frozenset)]
    if expanding:
        stmt = stmt.bindparams(*(bindparam(k, expanding=True) for k in expanding))
    values = {k: list(v) if k in expanding else v for k, v in params.items()}
    rows: list[dict[str, Any]] = []
    error: str | None = None
    with engine.connect() as conn:
        conn.execute(text(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_s * 1000)}"))
        start = time.perf_counter()
        try:
            try:
                rows = [dict(r) for r in conn.execute(stmt, values).mappings().all()]
            except DBAPIError as exc:
                if not _is_timeout(exc):
                    raise
                error = "timeout"
            seconds = time.perf_counter() - start
        finally:
            # A conexão volta ao pool: o teto não pode vazar, nem mesmo após erro.
            try:
                conn.rollback()
                conn.execute(text("SET SESSION MAX_EXECUTION_TIME = 0"))
            except DBAPIError:
                conn.invalidate()  # estado da sessão incerto: descarta a conexão
    return QueryResult(rows, seconds, None, 0, 0, error)
