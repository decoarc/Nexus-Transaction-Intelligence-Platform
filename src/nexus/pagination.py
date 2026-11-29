"""Cursores opacos e datas do keyset, compartilhados pelas listagens paginadas.

O cursor é base64url de um JSON com o tipo da listagem (`k`) e a última chave; um cursor de
outra listagem é recusado.
"""

import base64
import binascii
import json
from datetime import UTC, datetime
from typing import Any

MAX_CURSOR_LENGTH = 256  # os cursores gerados têm menos de 100 caracteres


class InvalidCursorError(ValueError):
    pass


class InvalidFilterError(ValueError):
    pass


def encode_cursor(payload: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def decode_cursor(cursor: str, kind: str) -> dict[str, Any]:
    if len(cursor) > MAX_CURSOR_LENGTH:
        raise InvalidCursorError("cursor inválido")
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise InvalidCursorError("cursor inválido") from exc
    if not isinstance(payload, dict) or payload.get("k") != kind:
        raise InvalidCursorError("cursor inválido")
    return payload


def naive_utc(dt: datetime) -> datetime:
    """UTC sem fuso (como no banco); datas que saem do intervalo de `datetime` são recusadas."""
    if dt.tzinfo is None:
        return dt
    try:
        return dt.astimezone(UTC).replace(tzinfo=None)
    except OverflowError as exc:
        raise InvalidFilterError("data fora do intervalo suportado") from exc


def aware_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC)


def encode_keyset_cursor(kind: str, at: datetime, last_id: int) -> str:
    return encode_cursor({"k": kind, "at": at.isoformat(), "id": last_id})


def decode_keyset_cursor(cursor: str, kind: str) -> tuple[datetime, int]:
    """Última chave `(data, id)` de uma listagem ordenada por data e id decrescentes."""
    payload = decode_cursor(cursor, kind)
    last_id, at = payload.get("id"), payload.get("at")
    if not isinstance(last_id, int) or isinstance(last_id, bool) or not isinstance(at, str):
        raise InvalidCursorError("cursor inválido")
    try:
        return datetime.fromisoformat(at), last_id
    except ValueError as exc:
        raise InvalidCursorError("cursor inválido") from exc
