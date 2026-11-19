"""Regras de velocidade: muitos envios de uma conta, ou muitas origens para um destino.

Só transferências `posted` e sem a conta `system` contam. O gatilho fica em `[start, end)`,
mas a janela de cálculo olha para trás de `start`, então rodar o período em fatias dá o mesmo
resultado que rodá-lo inteiro.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Row, text

from nexus.risk.model import Evidence, Hit, Period, day_window, severity_by_ratio

SYSTEM_ACCOUNT_ID = 1
MAX_EVIDENCE = 50

ELIGIBLE = (
    "t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys"
)

# Contagem por janela deslizante: COUNT/SUM OVER com frame RANGE em DATETIME.
HIGH_FREQUENCY = f"""
WITH sends AS (
    SELECT t.source_account_id AS account_id, t.created_at,
           COUNT(*) OVER w AS n, SUM(t.amount_cents) OVER w AS total
    FROM transfers t
    WHERE {ELIGIBLE} AND t.created_at >= :lookback AND t.created_at < :end
    WINDOW w AS (
        PARTITION BY t.source_account_id ORDER BY t.created_at
        RANGE BETWEEN INTERVAL :minutes MINUTE PRECEDING AND CURRENT ROW
    )
)
SELECT account_id, created_at, n, total FROM sends
WHERE created_at >= :start AND n >= :min_count
ORDER BY account_id, created_at
"""

HIGH_FREQUENCY_EVIDENCE = f"""
SELECT t.id FROM transfers t
WHERE {ELIGIBLE} AND t.source_account_id = :account_id
  AND t.created_at >= :at - INTERVAL :minutes MINUTE AND t.created_at <= :at
ORDER BY t.created_at, t.id
LIMIT {MAX_EVIDENCE}
"""

# O MySQL não tem COUNT(DISTINCT ...) OVER: as origens distintas da janela de cada transferência
# recebida vêm de uma subconsulta correlacionada, que usa o índice (destination, created_at).
CONCENTRATION = f"""
SELECT t.destination_account_id AS account_id, t.created_at,
       (SELECT COUNT(DISTINCT u.source_account_id) FROM transfers u
        WHERE u.destination_account_id = t.destination_account_id
          AND u.status = 'posted' AND u.source_account_id <> :sys
          AND u.created_at > t.created_at - INTERVAL :hours HOUR
          AND u.created_at <= t.created_at) AS n
FROM transfers t
WHERE {ELIGIBLE} AND t.created_at >= :start AND t.created_at < :end
HAVING n >= :min_sources
ORDER BY account_id, t.created_at
"""

CONCENTRATION_EVIDENCE = f"""
SELECT t.id, t.source_account_id, t.amount_cents FROM transfers t
WHERE {ELIGIBLE} AND t.destination_account_id = :account_id
  AND t.created_at > :at - INTERVAL :hours HOUR AND t.created_at <= :at
ORDER BY t.created_at, t.id
"""


def _first_and_peak(rows: Sequence[Row[Any]]) -> list[tuple[Row[Any], int]]:
    """Por (conta, dia): a primeira linha que atingiu o limite e o maior valor do dia."""
    chosen: dict[tuple[int, datetime], tuple[Row[Any], int]] = {}
    for row in rows:
        key = (row.account_id, day_window(row.created_at)[0])
        if key not in chosen:
            chosen[key] = (row, row.n)
        else:
            first, peak = chosen[key]
            chosen[key] = (first, max(peak, row.n))
    return list(chosen.values())


def high_frequency(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]:
    if period.is_empty:
        return []
    minutes, min_count = int(params["window_minutes"]), int(params["min_count"])
    rows = conn.execute(
        text(HIGH_FREQUENCY),
        {
            "sys": SYSTEM_ACCOUNT_ID,
            "lookback": period.start - timedelta(minutes=minutes),
            "start": period.start,
            "end": period.end,
            "minutes": minutes,
            "min_count": min_count,
        },
    ).all()
    hits = []
    for row, peak in _first_and_peak(rows):
        ids = conn.scalars(
            text(HIGH_FREQUENCY_EVIDENCE),
            {
                "sys": SYSTEM_ACCOUNT_ID,
                "account_id": row.account_id,
                "at": row.created_at,
                "minutes": minutes,
            },
        ).all()
        hits.append(
            Hit(
                account_id=row.account_id,
                trigger_at=row.created_at,
                severity=severity_by_ratio(peak, min_count),
                evidence=tuple(Evidence("transfer", i) for i in ids),
                details={"count": int(row.n), "sum_cents": int(row.total), "peak_count": peak},
            )
        )
    return hits


def destination_concentration(
    conn: Connection, params: Mapping[str, Any], period: Period
) -> list[Hit]:
    if period.is_empty:
        return []
    hours, min_sources = int(params["window_hours"]), int(params["min_sources"])
    rows = conn.execute(
        text(CONCENTRATION),
        {
            "sys": SYSTEM_ACCOUNT_ID,
            "start": period.start,
            "end": period.end,
            "hours": hours,
            "min_sources": min_sources,
        },
    ).all()
    hits = []
    for row, peak in _first_and_peak(rows):
        window = conn.execute(
            text(CONCENTRATION_EVIDENCE),
            {
                "sys": SYSTEM_ACCOUNT_ID,
                "account_id": row.account_id,
                "at": row.created_at,
                "hours": hours,
            },
        ).all()
        hits.append(
            Hit(
                account_id=row.account_id,
                trigger_at=row.created_at,
                severity=severity_by_ratio(peak, min_sources),
                evidence=tuple(Evidence("transfer", w.id) for w in window[:MAX_EVIDENCE]),
                details={
                    "distinct_sources": int(row.n),
                    "transfers": len(window),
                    "sum_cents": sum(int(w.amount_cents) for w in window),
                    "peak_sources": peak,
                },
            )
        )
    return hits
