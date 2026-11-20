"""Chaves de idempotência gravadas na mesma transação da transferência (ADR-004).

`claim` é a primeira escrita da transação: a linha reservada trava a chave, então uma segunda
requisição com a mesma chave espera no índice único até a primeira terminar.
"""

import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from nexus.db.retry import mysql_error_code
from nexus.db.schema import idempotency_keys as ik
from nexus.transfers.errors import IdempotencyConflictError

IDEMPOTENCY_TTL = timedelta(hours=24)
DUPLICATE_KEY = 1062


@dataclass(frozen=True, slots=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None)


def claim(conn: Connection, key: str, req_hash: bytes, now: datetime) -> StoredResponse | None:
    """Reserva a chave (devolve None) ou devolve a resposta já gravada para o mesmo pedido.

    Levanta IdempotencyConflictError se a chave existe com outro pedido.
    """
    conn.execute(delete(ik).where(ik.c.idem_key == key, ik.c.expires_at < _naive(now)))
    try:
        # SAVEPOINT: no MySQL o erro de chave duplicada desfaz só o statement, mas o savepoint
        # deixa isso explícito e independe do driver.
        with conn.begin_nested():
            conn.execute(
                insert(ik).values(
                    idem_key=key,
                    request_hash=req_hash,
                    expires_at=_naive(now + IDEMPOTENCY_TTL),
                )
            )
        return None
    except IntegrityError as exc:
        if mysql_error_code(exc) != DUPLICATE_KEY:
            raise
    row = conn.execute(
        select(ik.c.request_hash, ik.c.response_status, ik.c.response_body).where(
            ik.c.idem_key == key
        )
    ).one()
    if not hmac.compare_digest(row.request_hash, req_hash):
        raise IdempotencyConflictError(key)
    return StoredResponse(row.response_status, row.response_body)


def store_response(
    conn: Connection, key: str, response: StoredResponse, transfer_id: int | None
) -> None:
    conn.execute(
        update(ik)
        .where(ik.c.idem_key == key)
        .values(
            response_status=response.status_code,
            response_body=response.body,
            transfer_id=transfer_id,
        )
    )
