import subprocess
import sys
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from google.api_core.exceptions import BadRequest, ClientError
from google.cloud import bigquery

from nexus.config import Settings
from nexus.graph.bq import GraphBigQuery, to_query_parameters
from nexus.sync.bigquery import MissingProjectError, make_bq_client


class FakeJob:
    def __init__(self, rows: list[dict[str, Any]], error: Exception | None) -> None:
        self._rows = rows
        self._error = error
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        self.started, self.ended = t0, t0 + timedelta(seconds=2)
        self.total_bytes_processed = 1000
        self.total_bytes_billed = 10_485_760
        self.result_timeout: float | None = None
        self.cancelled = False
        self.reloaded = False

    def cancel(self) -> None:
        self.cancelled = True

    def reload(self) -> None:
        self.reloaded = True
        self.total_bytes_billed = 999

    def result(self, timeout: float | None = None) -> list[dict[str, Any]]:
        self.result_timeout = timeout
        if self._error:
            raise self._error
        return self._rows


class FakeClient:
    project = "proj"

    def __init__(
        self, rows: list[dict[str, Any]] | None = None, error: Exception | None = None
    ) -> None:
        self.rows = rows or []
        self.error = error
        self.last_config: bigquery.QueryJobConfig | None = None
        self.last_sql: str | None = None
        self.last_job: FakeJob | None = None

    def query(self, sql: str, job_config: bigquery.QueryJobConfig) -> FakeJob:
        self.last_sql, self.last_config = sql, job_config
        self.last_job = FakeJob(self.rows, self.error)
        return self.last_job


def _bad_request(msg: str, reason: str | None = None) -> BadRequest:
    errors = [{"reason": reason}] if reason else []
    return BadRequest(msg, errors=errors)  # type: ignore[no-untyped-call]


def _gq(client: FakeClient, cap: int = 123) -> GraphBigQuery:
    return GraphBigQuery(client, "ds", max_bytes_billed=cap, timeout_s=120)  # type: ignore[arg-type]


def test_run_sets_cap_no_cache_and_timeout() -> None:
    client = FakeClient()
    _gq(client).run("SELECT 1", {"k": 3})
    cfg = client.last_config
    assert cfg is not None
    assert cfg.maximum_bytes_billed == 123
    assert cfg.use_query_cache is False
    assert int(cfg.job_timeout_ms or 0) == 120_000  # a lib devolve str
    assert str(cfg.default_dataset) == "proj.ds"
    assert cfg.dry_run is not True
    assert [p.name for p in cfg.query_parameters] == ["k"]
    assert client.last_job is not None and client.last_job.result_timeout == 120


def test_run_maps_rows_and_stats() -> None:
    r = _gq(FakeClient(rows=[{"a": 1}])).run("SELECT 1", {})
    assert r.ok and r.rows == [{"a": 1}]
    assert r.job_seconds == 2.0
    assert (r.bytes_processed, r.bytes_billed) == (1000, 10_485_760)
    assert r.seconds >= 0


def test_estimate_is_dry_run() -> None:
    client = FakeClient()
    assert _gq(client).estimate("SELECT 1", {}) == 1000
    assert client.last_config is not None and client.last_config.dry_run is True


def test_execute_ddl_uses_cap() -> None:
    client = FakeClient()
    _gq(client).execute_ddl("CREATE PROPERTY GRAPH g")
    assert client.last_sql == "CREATE PROPERTY GRAPH g"
    assert client.last_config is not None and client.last_config.maximum_bytes_billed == 123


def test_params_types() -> None:
    ps: dict[str, Any] = {
        str(p.name): p
        for p in to_query_parameters({"k": 3, "start": datetime(2026, 1, 1), "seeds": [1, 2]})
    }
    assert ps["k"].type_ == "INT64"
    assert ps["start"].type_ == "TIMESTAMP" and ps["start"].value.tzinfo is not None
    assert ps["seeds"].array_type == "INT64" and ps["seeds"].values == [1, 2]


@pytest.mark.parametrize("bad", [1.5, "x", True, [1.5]])
def test_unknown_param_type_raises(bad: Any) -> None:
    with pytest.raises(TypeError):
        to_query_parameters({"x": bad})


def test_bytes_limit_becomes_result() -> None:
    exc = _bad_request("Query exceeded limit for bytes billed", "bytesBilledLimitExceeded")
    r = _gq(FakeClient(error=exc), 1).run("SELECT 1", {})
    assert r.error == "bytes_limit" and not r.ok


@pytest.mark.parametrize(
    "exc",
    [
        FutureTimeoutError(),
        _bad_request("Job timed out", "jobTimeout"),
        _bad_request("timed out", "timeout"),
    ],
)
def test_timeout_becomes_result(exc: Exception) -> None:
    assert _gq(FakeClient(error=exc), 1).run("SELECT 1", {}).error == "timeout"


def _cancelled(message: str) -> ClientError:
    return ClientError(  # type: ignore[no-untyped-call]
        "499 GET https://bigquery.googleapis.com/...",
        errors=[{"reason": "stopped", "message": message}],
    )


def test_server_side_job_timeout_becomes_timeout() -> None:
    exc = _cancelled("Job execution was cancelled: Job timed out after 2 min 0 sec")
    assert _gq(FakeClient(error=exc), 1).run("SELECT 1", {}).error == "timeout"


def test_manual_cancellation_is_not_timeout() -> None:
    exc = _cancelled("Job execution was cancelled: User requested cancellation")
    r = _gq(FakeClient(error=exc), 1).run("SELECT 1", {})
    assert r.error is not None and r.error != "timeout"


def test_timeout_cancels_and_reloads_before_reading_bytes() -> None:
    client = FakeClient(error=FutureTimeoutError())
    r = _gq(client, 1).run("SELECT 1", {})
    job = client.last_job
    assert job is not None and job.cancelled and job.reloaded
    assert r.bytes_billed == 999


def test_other_api_error_becomes_message() -> None:
    r = _gq(FakeClient(error=_bad_request("sintaxe inválida"))).run("SELECT", {})
    assert r.error is not None and "sintaxe inválida" in r.error


def test_make_bq_client_requires_project() -> None:
    with pytest.raises(MissingProjectError):
        make_bq_client(Settings(pii_pepper="x" * 16, bq_project=None))


def test_import_does_not_need_google() -> None:
    code = "import sys; sys.modules['google'] = None; import nexus.graph.bq"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
