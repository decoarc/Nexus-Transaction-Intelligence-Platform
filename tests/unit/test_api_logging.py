import json
import logging

from nexus.api.logging import JsonFormatter, request_id_var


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
