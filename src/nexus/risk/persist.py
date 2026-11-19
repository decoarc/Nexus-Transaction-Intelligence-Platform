"""Hits → alertas e evidências, sem duplicar (chave única regra/conta/dia)."""

from collections.abc import Iterable

from sqlalchemy import Connection, insert
from sqlalchemy.exc import IntegrityError

from nexus.db.retry import mysql_error_code
from nexus.db.schema import alert_evidence, risk_alerts
from nexus.risk.model import Hit, day_window

DUPLICATE_KEY = 1062


def _first_per_day(hits: Iterable[Hit]) -> list[Hit]:
    chosen: dict[tuple[int, object], Hit] = {}
    for hit in hits:
        key = (hit.account_id, day_window(hit.trigger_at)[0])
        if key not in chosen or hit.trigger_at < chosen[key].trigger_at:
            chosen[key] = hit
    return sorted(chosen.values(), key=lambda h: (h.trigger_at, h.account_id))


def persist_hits(conn: Connection, rule_id: int, hits: Iterable[Hit]) -> int:
    """Grava um alerta por (regra, conta, dia) e devolve quantos são novos.

    A existência é decidida pela chave única do banco (não por um SELECT antes), então duas
    execuções concorrentes da mesma regra não duplicam alertas. Alerta já existente não ganha
    evidências novas. O resumo do hit (`details`) vira uma evidência `account`.
    """
    new = 0
    for hit in _first_per_day(hits):
        window_start, window_end = day_window(hit.trigger_at)
        try:
            with conn.begin_nested():
                alert_id = conn.execute(
                    insert(risk_alerts).values(
                        rule_id=rule_id,
                        account_id=hit.account_id,
                        window_start=window_start,
                        window_end=window_end,
                        severity=hit.severity,
                    )
                ).lastrowid
        except IntegrityError as exc:
            if mysql_error_code(exc) != DUPLICATE_KEY:
                raise
            continue
        new += 1
        rows = (
            [
                {
                    "alert_id": alert_id,
                    "evidence_type": "account",
                    "ref_id": hit.account_id,
                    "details": hit.details,
                }
            ]
            if hit.details is not None
            else []
        )
        rows += [
            {
                "alert_id": alert_id,
                "evidence_type": e.type,
                "ref_id": e.ref_id,
                "details": e.details,
            }
            for e in hit.evidence
        ]
        if rows:
            conn.execute(insert(alert_evidence), rows)
    return new
