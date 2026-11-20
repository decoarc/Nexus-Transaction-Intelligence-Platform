"""Compartilhamento: o mesmo dispositivo, ou o mesmo telefone/e-mail/endereço, em clientes
diferentes.

Estas regras olham o estado acumulado até `period.end` (vínculos antigos contam) e ignoram
`period.start`. O gatilho de cada conta é estável quando o grupo cresce:
`max(instante em que o grupo atingiu min_customers clientes, vínculo da própria conta)`,
então um membro novo não recria os alertas dos antigos.
"""

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from nexus.risk.model import (
    Evidence,
    EvidenceType,
    Hit,
    Period,
    Severity,
    first_per_account_day,
)

MAX_OTHERS = 20

# `links` traz um vínculo por (grupo, conta): grupo = dispositivo ou (tipo, hash).
# `reach` é o instante em que o grupo chegou a :min_customers clientes distintos.
GROUPS = """
WITH links AS ({links}),
customers_first AS (
    SELECT group_key, customer_id, MIN(linked_at) AS first_at
    FROM links GROUP BY group_key, customer_id
),
ranked AS (
    SELECT group_key, first_at,
           ROW_NUMBER() OVER (PARTITION BY group_key ORDER BY first_at, customer_id) AS rn,
           COUNT(*) OVER (PARTITION BY group_key) AS n
    FROM customers_first
),
reach AS (
    SELECT group_key, first_at AS reach_at, n FROM ranked WHERE rn = :min_customers
)
SELECT l.group_key, l.ref_id, l.kind, l.account_id, l.customer_id, l.linked_at,
       GREATEST(r.reach_at, l.linked_at) AS trigger_at
FROM links l JOIN reach r ON r.group_key = l.group_key
ORDER BY l.group_key, l.account_id
"""

DEVICE_LINKS = """
SELECT CAST(ad.device_id AS CHAR) AS group_key, ad.device_id AS ref_id, NULL AS kind,
       ad.account_id, a.customer_id, ad.first_seen_at AS linked_at
FROM account_devices ad
JOIN accounts a ON a.id = ad.account_id
WHERE a.kind = 'customer' AND ad.first_seen_at < :end
"""

# Um vínculo de identificador pertence ao cliente: as contas dele entram no grupo, cada uma a
# partir do momento em que existe (conta aberta depois do identificador entra quando é aberta).
IDENTIFIER_LINKS = """
SELECT CONCAT(ci.type, ':', HEX(ci.value_hash)) AS group_key, ci.id AS ref_id, ci.type AS kind,
       a.id AS account_id, ci.customer_id, GREATEST(ci.created_at, a.created_at) AS linked_at
FROM customer_identifiers ci
JOIN accounts a ON a.customer_id = ci.customer_id AND a.kind = 'customer'
WHERE ci.created_at < :end AND a.created_at < :end
"""


def _severity(customers: int) -> Severity:
    if customers >= 5:
        return "high"
    return "medium" if customers == 4 else "low"


def _shared(
    conn: Connection,
    links_sql: str,
    evidence_type: EvidenceType,
    params: Mapping[str, Any],
    period: Period,
) -> list[Hit]:
    if period.is_empty:  # como nas outras regras: período vazio não dispara nada
        return []
    rows = conn.execute(
        text(GROUPS.format(links=links_sql)),
        {"end": period.end, "min_customers": int(params["min_customers"])},
    ).all()
    # Tudo é calculado no instante do gatilho de cada conta (sem olhar vínculos posteriores):
    # o alerta é o mesmo qualquer que seja o fim do período.
    customer_first: dict[str, dict[int, datetime]] = defaultdict(dict)
    account_links: dict[str, list[tuple[int, datetime]]] = defaultdict(list)
    for row in rows:
        firsts = customer_first[row.group_key]
        if row.customer_id not in firsts or row.linked_at < firsts[row.customer_id]:
            firsts[row.customer_id] = row.linked_at
        account_links[row.group_key].append((row.account_id, row.linked_at))
    hits = []
    for row in rows:
        at = row.trigger_at
        n = sum(1 for first in customer_first[row.group_key].values() if first <= at)
        others = sorted(
            a for a, linked in account_links[row.group_key] if linked <= at and a != row.account_id
        )[:MAX_OTHERS]
        details: dict[str, Any] = {"other_accounts": others, "group_customers": n}
        if row.kind is not None:
            details["type"] = row.kind
        hits.append(
            Hit(
                account_id=row.account_id,
                trigger_at=at,
                severity=_severity(n),
                evidence=(Evidence(evidence_type, int(row.ref_id), details),),
                details={"group_customers": n},
            )
        )
    return first_per_account_day(hits)


def shared_device(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]:
    return _shared(conn, DEVICE_LINKS, "device", params, period)


def shared_identifier(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]:
    return _shared(conn, IDENTIFIER_LINKS, "identifier", params, period)
