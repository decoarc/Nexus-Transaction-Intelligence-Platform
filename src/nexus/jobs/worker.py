"""Worker da fila: recupera órfãos, pega um job, executa fora da transação e grava o resultado.

Entrega pelo menos uma vez: um job só roda duas vezes se um worker passar do `lock_timeout`
ainda vivo, por isso os handlers são idempotentes (ADR-006).
"""

import logging
import os
import secrets
import signal
import socket
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from types import FrameType
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from nexus.api.logging import job_id_var
from nexus.jobs.queue import (
    ClaimedJob,
    backoff,
    claim,
    complete,
    fail,
    has_pending,
    reclaim_orphans,
    utc_now,
)

log = logging.getLogger("nexus.jobs")

Handler = Callable[[Engine, dict[str, Any]], None]


class InvalidJobError(Exception):
    """Erro permanente (payload inválido, por exemplo): repetir não mudaria nada."""


def make_worker_id() -> str:
    suffix = f":{os.getpid()}:{secrets.token_hex(2)}"
    return socket.gethostname()[: 64 - len(suffix)] + suffix


class Worker:
    def __init__(
        self,
        engine: Engine,
        handlers: Mapping[str, Handler],
        *,
        worker_id: str | None = None,
        clock: Callable[[], datetime] = utc_now,
        poll_interval: float = 1.0,
        lock_timeout: timedelta = timedelta(minutes=10),
        retry_delay: Callable[[int], timedelta] = backoff,
    ) -> None:
        self.engine = engine
        self.handlers = handlers
        self.worker_id = worker_id or make_worker_id()
        self.clock = clock
        self.poll_interval = poll_interval
        self.lock_timeout = lock_timeout
        self.retry_delay = retry_delay
        self._stop = threading.Event()

    def stop(self) -> None:
        """Pede o encerramento: o job em andamento termina, nenhum outro é pego."""
        self._stop.set()

    def run(self, *, until_empty: bool = False) -> int:
        """Processa jobs até `stop()` (ou até a fila esvaziar); devolve quantos processou."""
        processed = 0
        while not self._stop.is_set():
            try:
                outcome = self._step(until_empty=until_empty)
            except DBAPIError:
                # Banco reiniciando ou rede caindo: o worker espera e tenta de novo (o pool
                # reconecta com pool_pre_ping). Um job pego antes da falha vira órfão.
                log.exception("worker_db_error", extra=self._extra())
                self._stop.wait(max(self.poll_interval, 1.0))
                continue
            if outcome == "done":
                break
            if outcome == "idle":
                self._stop.wait(self.poll_interval)
            else:
                processed += 1
        log.info("worker_stopping", extra=self._extra(processed=processed))
        return processed

    def _step(self, *, until_empty: bool) -> str:
        """Uma volta do laço: "processed", "idle" (nada pronto) ou "done" (fila vazia)."""
        reclaimed = reclaim_orphans(self.engine, self.clock(), self.lock_timeout)
        if reclaimed:
            log.warning("jobs_reclaimed", extra=self._extra(count=reclaimed))
        job = claim(self.engine, self.worker_id, self.clock())
        if job is None:
            if until_empty and not has_pending(self.engine, self.clock()):
                return "done"
            return "idle"
        self._process(job)
        return "processed"

    def _process(self, job: ClaimedJob) -> None:
        token = job_id_var.set(job.id)
        try:
            extra = self._extra(job_type=job.job_type, attempt=job.attempts)
            log.info("job_claimed", extra=extra)
            handler = self.handlers.get(job.job_type)
            try:
                if handler is None:
                    raise InvalidJobError(f"tipo de job desconhecido: {job.job_type}")
                if not isinstance(job.payload, dict):
                    raise InvalidJobError(f"payload não é um objeto JSON: {job.payload!r:.200}")
                handler(self.engine, job.payload)
            except InvalidJobError as exc:
                self._record_failure(job, exc, None, extra)
            except Exception as exc:
                self._record_failure(job, exc, self.retry_delay(job.attempts), extra)
            else:
                if complete(self.engine, job, self.worker_id):
                    log.info("job_succeeded", extra=extra)
                else:
                    log.warning("job_lost", extra=extra)
        finally:
            job_id_var.reset(token)

    def _record_failure(
        self,
        job: ClaimedJob,
        exc: Exception,
        retry_in: timedelta | None,
        extra: dict[str, Any],
    ) -> None:
        error = f"{type(exc).__name__}: {exc}"
        status = fail(self.engine, job, self.worker_id, error, now=self.clock(), retry_in=retry_in)
        event = {
            None: "job_lost",
            "queued": "job_retry",
            "dead": "job_dead",
            "failed": "job_failed",
        }[status]
        log.warning(event, extra={**extra, "error": error}, exc_info=status != "queued")

    def _extra(self, **values: Any) -> dict[str, Any]:
        return {"worker_id": self.worker_id, **values}


def install_signal_handlers(worker: Worker) -> None:
    """SIGTERM e SIGINT pedem encerramento gracioso (só na thread principal)."""

    def handle(signum: int, frame: FrameType | None) -> None:
        log.info("signal_received", extra={"signal": signal.Signals(signum).name})
        worker.stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, handle)
