"""API HTTP síncrona (ADR-008): rotas `def` rodam no threadpool do FastAPI."""

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path as FsPath
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from nexus.alerts.evidence import get_alert
from nexus.alerts.graph import alert_graph
from nexus.alerts.models import (
    AlertDetail,
    AlertGraph,
    AlertNotFoundError,
    AlertOut,
    AlertStatus,
    RuleOut,
    StatsOut,
)
from nexus.alerts.queries import list_alerts
from nexus.alerts.summary import get_stats, list_rules
from nexus.api.logging import request_id_var
from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.retry import is_retryable
from nexus.transfers.errors import (
    AccountNotFoundError,
    IdempotencyConflictError,
    InvalidTransferError,
)
from nexus.transfers.models import AccountOut, EntryOut, Page, TransferOut, TransferRequest
from nexus.transfers.queries import (
    InvalidCursorError,
    InvalidFilterError,
    TransferStatus,
    get_account,
    list_entries,
    list_transfers,
)
from nexus.transfers.service import post_transfer

log = logging.getLogger("nexus.api")

STATIC_DIR = FsPath(__file__).parent / "static"

# ASCII imprimível sem espaço, 1 a 128 caracteres (tamanho da coluna idem_key).
IDEMPOTENCY_KEY = re.compile(r"[\x21-\x7e]{1,128}")
REQUEST_ID = re.compile(r"[\x21-\x7e]{1,128}")


def get_engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


EngineDep = Annotated[Engine, Depends(get_engine)]
Limit = Annotated[int, Query(ge=1, le=200)]


def _error(status: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def create_app(engine: Engine | None = None) -> FastAPI:
    """Sem `engine`, cria um a partir das settings no startup e o descarta no shutdown."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if engine is not None:
            yield
            return
        own = make_engine(get_settings().database_url)
        app.state.engine = own
        try:
            yield
        finally:
            own.dispose()

    app = FastAPI(title="Nexus — Transaction Intelligence Platform", lifespan=lifespan)
    if engine is not None:
        app.state.engine = engine

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            log.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            return response
        finally:
            request_id_var.reset(token)

    @app.exception_handler(AccountNotFoundError)
    def _not_found(request: Request, exc: AccountNotFoundError) -> JSONResponse:
        return _error(404, str(exc))

    @app.exception_handler(AlertNotFoundError)
    def _alert_not_found(request: Request, exc: AlertNotFoundError) -> JSONResponse:
        return _error(404, str(exc))

    @app.exception_handler(InvalidTransferError)
    def _invalid(request: Request, exc: InvalidTransferError) -> JSONResponse:
        return _error(422, exc.reason)

    @app.exception_handler(IdempotencyConflictError)
    def _conflict(request: Request, exc: IdempotencyConflictError) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(InvalidCursorError)
    def _bad_cursor(request: Request, exc: InvalidCursorError) -> JSONResponse:
        return _error(400, str(exc))

    @app.exception_handler(InvalidFilterError)
    def _bad_filter(request: Request, exc: InvalidFilterError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(DBAPIError)
    def _database(request: Request, exc: DBAPIError) -> JSONResponse:
        if is_retryable(exc):
            log.warning("banco ocupado; tentativas esgotadas")
            return _error(503, "banco ocupado, tente novamente", {"Retry-After": "1"})
        log.error("erro de banco", exc_info=exc)
        return _error(500, "erro interno")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/health")
    def health(engine: EngineDep) -> dict[str, str]:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.post("/transfers", status_code=201)
    def create_transfer(
        body: TransferRequest,
        engine: EngineDep,
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        if idempotency_key is None or not IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            return _error(
                400, "header Idempotency-Key obrigatório: 1 a 128 caracteres ASCII sem espaço"
            )
        outcome = post_transfer(engine, idempotency_key, body)
        headers = {"Idempotent-Replayed": "true"} if outcome.replayed else None
        return JSONResponse(outcome.body, status_code=outcome.status_code, headers=headers)

    @app.get("/accounts/{account_id}")
    def read_account(account_id: UUID, engine: EngineDep) -> AccountOut:
        with engine.connect() as conn:
            account = get_account(conn, account_id)
        if account is None:
            raise AccountNotFoundError(account_id)
        return account

    @app.get("/accounts/{account_id}/entries")
    def read_entries(
        account_id: UUID, engine: EngineDep, limit: Limit = 50, cursor: str | None = None
    ) -> Page[EntryOut]:
        with engine.connect() as conn:
            return list_entries(conn, account_id, limit=limit, cursor=cursor)

    @app.get("/transfers")
    def read_transfers(
        engine: EngineDep,
        account_id: UUID | None = None,
        status: TransferStatus | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: Limit = 50,
        cursor: str | None = None,
    ) -> Page[TransferOut]:
        with engine.connect() as conn:
            return list_transfers(
                conn,
                account_id=account_id,
                status=status,
                created_from=created_from,
                created_to=created_to,
                limit=limit,
                cursor=cursor,
            )

    @app.get("/alerts")
    def read_alerts(
        engine: EngineDep,
        rule: str | None = None,
        status: AlertStatus | None = None,
        window_from: datetime | None = None,
        window_to: datetime | None = None,
        limit: Limit = 50,
        cursor: str | None = None,
    ) -> Page[AlertOut]:
        with engine.connect() as conn:
            return list_alerts(
                conn,
                rule=rule,
                status=status,
                window_from=window_from,
                window_to=window_to,
                limit=limit,
                cursor=cursor,
            )

    @app.get("/alerts/{alert_id}")
    def read_alert(alert_id: Annotated[int, Path(ge=1)], engine: EngineDep) -> AlertDetail:
        with engine.connect() as conn:
            return get_alert(conn, alert_id)

    @app.get("/alerts/{alert_id}/graph")
    def read_alert_graph(alert_id: Annotated[int, Path(ge=1)], engine: EngineDep) -> AlertGraph:
        with engine.connect() as conn:
            return alert_graph(conn, alert_id)

    @app.get("/stats")
    def read_stats(engine: EngineDep) -> StatsOut:
        with engine.connect() as conn:
            return get_stats(conn)

    @app.get("/rules")
    def read_rules(engine: EngineDep) -> list[RuleOut]:
        with engine.connect() as conn:
            return list_rules(conn)

    return app
