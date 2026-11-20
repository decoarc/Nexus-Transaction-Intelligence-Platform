"""Transferência circular: dinheiro que volta à origem passando por outras contas.

Uma CTE recursiva expande caminhos no tempo (cada transferência posterior à anterior, todo o
anel dentro de `max_hours`), sem repetir conta, até `max_length` transferências. O gatilho é a
transferência que fecha o anel e precisa estar em `[start, end)`; o início do anel pode ser
anterior a `start`, então rodar em fatias dá o mesmo resultado que rodar o período inteiro.
"""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import Connection, text

from nexus.risk.model import Evidence, Hit, Period, Severity, first_per_account_day

SYSTEM_ACCOUNT_ID = 1


def _eligible(alias: str) -> str:
    return (
        f"{alias}.status = 'posted' AND {alias}.source_account_id <> :sys"
        f" AND {alias}.destination_account_id <> :sys"
    )


# Caminhos guardam as contas como ",a,b,c," para o teste de "conta já visitada" (LOCATE).
# No último passo possível só se aceita a transferência que fecha o anel, o que poda o nível
# mais largo da árvore de caminhos.
RINGS = f"""
WITH RECURSIVE paths (origin, current, started_at, last_at, depth, accounts, transfer_ids, closed)
AS (
    SELECT t.source_account_id, t.destination_account_id, t.created_at, t.created_at, 1,
           CAST(CONCAT(',', t.source_account_id, ',', t.destination_account_id, ',') AS CHAR(512)),
           CAST(t.id AS CHAR(512)), 0
    FROM transfers t
    WHERE {_eligible("t")} AND t.created_at >= :lookback AND t.created_at < :end
    UNION ALL
    SELECT p.origin, t.destination_account_id, p.started_at, t.created_at, p.depth + 1,
           CONCAT(p.accounts, t.destination_account_id, ','),
           CONCAT(p.transfer_ids, ',', t.id),
           t.destination_account_id = p.origin
    FROM paths p
    JOIN transfers t ON t.source_account_id = p.current
    WHERE p.closed = 0 AND p.depth < :max_length
      AND {_eligible("t")}
      AND t.created_at > p.last_at
      AND t.created_at <= p.started_at + INTERVAL :hours HOUR
      AND t.created_at < :end
      AND (
          t.destination_account_id = p.origin
          OR (p.depth + 1 < :max_length
              AND LOCATE(CONCAT(',', t.destination_account_id, ','), p.accounts) = 0)
      )
)
SELECT origin, last_at AS closed_at, depth, accounts, transfer_ids
FROM paths
WHERE closed = 1 AND depth >= :min_length AND last_at >= :start
ORDER BY closed_at, origin
"""


def _severity(length: int) -> Severity:
    if length >= 5:
        return "high"
    return "medium" if length == 4 else "low"


def circular_transfer(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]:
    if period.is_empty:
        return []
    hours = int(params["max_hours"])
    rows = conn.execute(
        text(RINGS),
        {
            "sys": SYSTEM_ACCOUNT_ID,
            "lookback": period.start - timedelta(hours=hours),
            "start": period.start,
            "end": period.end,
            "hours": hours,
            "min_length": int(params["min_length"]),
            "max_length": int(params["max_length"]),
        },
    ).all()
    hits = []
    for row in rows:
        accounts = [int(a) for a in row.accounts.strip(",").split(",")][:-1]  # sem a volta à origem
        transfers = [int(t) for t in row.transfer_ids.split(",")]
        path = Evidence("path", None, {"accounts": accounts, "transfers": transfers})
        hits += [
            Hit(
                account_id=account_id,
                trigger_at=row.closed_at,
                severity=_severity(len(accounts)),
                evidence=(path,),
                details={"ring_length": len(accounts)},
            )
            for account_id in accounts
        ]
    return first_per_account_day(hits)
