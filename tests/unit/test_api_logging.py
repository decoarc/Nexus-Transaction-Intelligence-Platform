import json
import logging

from nexus.api.logging import JsonFormatter, job_id_var, request_id_var


def _record(msg: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("nexus.api", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(record, k, v)
    return record


def test_json_formatter_includes_request_id_and_extras() -> None:
    token = request_id_var.set("abc123")
    try:
        line = JsonFormatter().format(_record("request", status=201, path="/transfers"))
    finally:
        request_id_var.reset(token)
    data = json.loads(line)
    assert "\n" not in line
    assert data["level"] == "INFO"
    assert data["logger"] == "nexus.api"
    assert data["message"] == "request"
    assert data["request_id"] == "abc123"
    assert data["status"] == 201
    assert data["path"] == "/transfers"
    assert "ts" in data


def test_json_formatter_without_request_context() -> None:
    data = json.loads(JsonFormatter().format(_record("startup")))
    assert data["request_id"] is None


def test_json_formatter_includes_job_id() -> None:
    token = job_id_var.set(42)
    try:
        data = json.loads(JsonFormatter().format(_record("x")))
    finally:
        job_id_var.reset(token)
    assert data["job_id"] == 42
    assert json.loads(JsonFormatter().format(_record("y")))["job_id"] is None
