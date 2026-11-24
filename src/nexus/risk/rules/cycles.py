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

from nexus.graph.model import Engine, Question
from nexus.graph.queries import load_query
from nexus.risk.model import Evidence, Hit, Period, Severity, first_per_account_day

SYSTEM_ACCOUNT_ID = 1


# Caminhos guardam as contas como ",a,b,c," para o teste de "conta já visitada" (LOCATE).
# No último passo possível só se aceita a transferência que fecha o anel, o que poda o nível
# mais largo da árvore de caminhos.
RINGS = load_query(Question.Q1, Engine.MYSQL).text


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
