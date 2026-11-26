"""Executor BigQuery do grafo: teto de bytes, sem cache e com timeout."""

import contextlib
import time
from collections.abc import Mapping
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from nexus.graph.model import QueryResult

if TYPE_CHECKING:
    from google.api_core.exceptions import GoogleAPICallError
    from google.cloud import bigquery

_TIMEOUT_REASONS = {"timeout", "jobTimeout"}
_BYTES_LIMIT_REASON = "bytesBilledLimitExceeded"


def to_query_parameters(
    params: Mapping[str, Any],
) -> "list[bigquery.ScalarQueryParameter | bigquery.ArrayQueryParameter]":
    from google.cloud import bigquery

    out: list[bigquery.ScalarQueryParameter | bigquery.ArrayQueryParameter] = []
    for name, value in params.items():
        if isinstance(value, bool):
            raise TypeError(f"parâmetro {name!r}: tipo não suportado {type(value).__name__}")
        if isinstance(value, int):
            out.append(bigquery.ScalarQueryParameter(name, "INT64", value))
        elif isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            out.append(bigquery.ScalarQueryParameter(name, "TIMESTAMP", value))
        elif isinstance(value, list) and all(
            isinstance(v, int) and not isinstance(v, bool) for v in value
        ):
            out.append(bigquery.ArrayQueryParameter(name, "INT64", value))
        else:
            raise TypeError(f"parâmetro {name!r}: tipo não suportado {type(value).__name__}")
    return out


def _reasons(exc: "GoogleAPICallError") -> set[str]:
    return {str(e.get("reason")) for e in (exc.errors or []) if hasattr(e, "get")}


def _classify(exc: BaseException) -> str:
    from google.api_core.exceptions import GoogleAPICallError

    if isinstance(exc, FutureTimeoutError):
        return "timeout"
    if isinstance(exc, GoogleAPICallError):
        reasons = _reasons(exc)
        if _BYTES_LIMIT_REASON in reasons:
            return "bytes_limit"
        if reasons & _TIMEOUT_REASONS:
            return "timeout"
        # job_timeout_ms vencido no servidor: HTTP 499, reason "stopped" e "timed out" na mensagem
        for e in exc.errors or []:
            if (
                hasattr(e, "get")
                and e.get("reason") == "stopped"
                and "timed out" in str(e.get("message", "")).lower()
            ):
                return "timeout"
    return str(exc)


def _settle(job: Any) -> None:
    """Melhor esforço: cancela o job e relê as estatísticas, pois um job estourado é cobrado."""
    if job is None:
        return
    for step in (job.cancel, job.reload):
        with contextlib.suppress(Exception):  # o erro original é o que importa
            step()


class GraphBigQuery:
    def __init__(
        self,
        client: "bigquery.Client",
        dataset: str,
        max_bytes_billed: int,
        timeout_s: float = 120,
    ) -> None:
        self.client = client
        self.dataset = dataset
        self.max_bytes_billed = max_bytes_billed
        self.timeout_s = timeout_s

    def _config(
        self, params: Mapping[str, Any], *, dry_run: bool = False
    ) -> "bigquery.QueryJobConfig":
        from google.cloud import bigquery

        return bigquery.QueryJobConfig(
            maximum_bytes_billed=self.max_bytes_billed,
            use_query_cache=False,
            job_timeout_ms=int(self.timeout_s * 1000),
            default_dataset=f"{self.client.project}.{self.dataset}",
            query_parameters=to_query_parameters(params),
            dry_run=dry_run,
        )

    def run(self, text: str, params: Mapping[str, Any]) -> QueryResult:
        from google.api_core.exceptions import GoogleAPICallError

        start = time.perf_counter()
        job: Any = None
        try:
            job = self.client.query(text, job_config=self._config(params))
            rows = [dict(r) for r in job.result(timeout=self.timeout_s)]
        except (GoogleAPICallError, FutureTimeoutError) as exc:
            _settle(job)
            return QueryResult(
                rows=[],
                seconds=time.perf_counter() - start,
                job_seconds=None,
                bytes_processed=int(getattr(job, "total_bytes_processed", 0) or 0),
                bytes_billed=int(getattr(job, "total_bytes_billed", 0) or 0),
                error=_classify(exc),
            )
        seconds = time.perf_counter() - start
        job_seconds = (
            (job.ended - job.started).total_seconds() if job.started and job.ended else None
        )
        return QueryResult(
            rows=rows,
            seconds=seconds,
            job_seconds=job_seconds,
            bytes_processed=int(job.total_bytes_processed or 0),
            bytes_billed=int(job.total_bytes_billed or 0),
            error=None,
        )

    def estimate(self, text: str, params: Mapping[str, Any]) -> int:
        """Dry run: bytes que a consulta processaria, sem custo."""
        job = self.client.query(text, job_config=self._config(params, dry_run=True))
        return int(job.total_bytes_processed or 0)

    def execute_ddl(self, text: str) -> None:
        self.client.query(text, job_config=self._config({})).result(timeout=self.timeout_s)
