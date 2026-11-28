"""Detalhe de um alerta: a evidência gravada vira texto legível, sem hash nem id interno.

As referências (`ref_id`, contas e transferências dos detalhes) são ids internos; aqui são
resolvidas em lote, uma consulta por tipo, e o que não resolve é omitido.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Column, Connection, select
from sqlalchemy.orm import aliased

from nexus.alerts.models import AlertDetail, AlertNotFoundError, EvidenceOut, TransferRef
from nexus.alerts.queries import alert_out
from nexus.db.schema import (
    accounts,
    alert_evidence,
    customer_identifiers,
    devices,
    risk_alerts,
    risk_rules,
    transfers,
)
from nexus.pagination import aware_utc
from nexus.risk.truth import label_alerts


@dataclass(frozen=True, slots=True)
class EvidenceRow:
    type: str
    ref_id: int | None
    details: dict[str, Any]


def load_evidence_rows(conn: Connection, alert_id: int) -> list[EvidenceRow]:
    """Evidências gravadas do alerta, na ordem de gravação."""
    rows = conn.execute(
        select(alert_evidence.c.evidence_type, alert_evidence.c.ref_id, alert_evidence.c.details)
        .where(alert_evidence.c.alert_id == alert_id)
        .order_by(alert_evidence.c.id)
    ).all()
    return [EvidenceRow(r.evidence_type, r.ref_id, r.details or {}) for r in rows]


SUMMARY_KEYS = frozenset(
    {"ring_length", "group_customers", "count", "distinct_sources", "transfers", "sum_cents"}
)


def _ints(values: Any) -> list[int]:
    """Ids de uma lista dos detalhes; o que não for número é ignorado (nunca levanta)."""
    if not isinstance(values, list):
        return []
    out: list[int] = []
    for v in values:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


@dataclass(frozen=True, slots=True)
class EvidenceRefs:
    """Ids internos que a evidência aponta (ainda sem confirmar no banco)."""

    accounts: list[int]
    transfers: list[int]
    device: int | None
    identifier: int | None


def evidence_refs(rows: list[EvidenceRow]) -> EvidenceRefs:
    accounts_: list[int] = []
    transfers_: list[int] = []
    device_id = identifier_id = None
    for r in rows:
        if r.type == "path":
            accounts_ += _ints(r.details.get("accounts"))
            transfers_ += _ints(r.details.get("transfers"))
        elif r.type == "transfer" and r.ref_id is not None:
            transfers_.append(r.ref_id)
        elif r.type == "device":
            device_id = r.ref_id
            accounts_ += _ints(r.details.get("other_accounts"))
        elif r.type == "identifier":
            identifier_id = r.ref_id
            accounts_ += _ints(r.details.get("other_accounts"))
    return EvidenceRefs(accounts_, transfers_, device_id, identifier_id)


def _resolve_accounts(conn: Connection, ids: Iterable[int]) -> dict[int, UUID]:
    wanted = set(ids)
    if not wanted:
        return {}
    rows = conn.execute(
        select(accounts.c.id, accounts.c.public_id).where(accounts.c.id.in_(wanted))
    ).all()
    return {r.id: UUID(bytes=r.public_id) for r in rows}


def _resolve_transfers(conn: Connection, ids: Iterable[int]) -> dict[int, TransferRef]:
    wanted = set(ids)
    if not wanted:
        return {}
    src, dst = aliased(accounts), aliased(accounts)
    t = transfers
    rows = conn.execute(
        select(
            t.c.id,
            t.c.public_id,
            src.c.public_id.label("source"),
            dst.c.public_id.label("destination"),
            t.c.amount_cents,
            t.c.created_at,
        )
        .join(src, src.c.id == t.c.source_account_id)
        .join(dst, dst.c.id == t.c.destination_account_id)
        .where(t.c.id.in_(wanted))
    ).all()
    return {
        r.id: TransferRef(
            id=UUID(bytes=r.public_id),
            source_account_id=UUID(bytes=r.source),
            destination_account_id=UUID(bytes=r.destination),
            amount_cents=r.amount_cents,
            created_at=aware_utc(r.created_at),
        )
        for r in rows
    }


def _resolve_text(
    conn: Connection, column: Column[Any], ids: Iterable[int | None]
) -> dict[int, str]:
    """Valor de uma coluna de texto por `id` da tabela da coluna."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    table = column.table
    rows = conn.execute(select(table.c.id, column).where(table.c.id.in_(wanted))).all()
    return {int(r[0]): str(r[1]) for r in rows}


def build_evidence(conn: Connection, rows: list[EvidenceRow]) -> list[EvidenceOut]:
    wanted = evidence_refs(rows)
    transfer_refs = _resolve_transfers(conn, wanted.transfers)
    public = _resolve_accounts(conn, wanted.accounts)
    platforms = _resolve_text(
        conn, devices.c.platform, (r.ref_id for r in rows if r.type == "device")
    )
    kinds = _resolve_text(
        conn, customer_identifiers.c.type, (r.ref_id for r in rows if r.type == "identifier")
    )

    def refs(ids: list[int]) -> list[TransferRef]:
        return [transfer_refs[i] for i in ids if i in transfer_refs]

    def uuids(ids: list[int]) -> list[UUID]:
        return [public[i] for i in ids if i in public]

    out: list[EvidenceOut] = []
    plain = sorted(
        refs([r.ref_id for r in rows if r.type == "transfer" and r.ref_id is not None]),
        key=lambda t: t.created_at,
    )
    if plain:
        out.append(EvidenceOut(type="transfer", transfers=plain))
    for r in rows:
        d = r.details
        if r.type == "path":
            out.append(
                EvidenceOut(
                    type="path",
                    accounts=uuids(_ints(d.get("accounts"))),
                    transfers=refs(_ints(d.get("transfers"))),
                )
            )
        elif r.type == "device" and r.ref_id in platforms:
            out.append(
                EvidenceOut(
                    type="device",
                    device=f"device #{r.ref_id} ({platforms[r.ref_id]})",
                    accounts=uuids(_ints(d.get("other_accounts"))),
                    group_customers=d.get("group_customers"),
                )
            )
        elif r.type == "identifier" and r.ref_id in kinds:
            out.append(
                EvidenceOut(
                    type="identifier",
                    identifier_type=kinds[r.ref_id],
                    accounts=uuids(_ints(d.get("other_accounts"))),
                    group_customers=d.get("group_customers"),
                )
            )
        elif r.type == "account":
            out.append(
                EvidenceOut(
                    type="account",
                    summary={k: v for k, v in d.items() if k in SUMMARY_KEYS and type(v) is int},
                )
            )
    return out


def get_alert(conn: Connection, alert_id: int) -> AlertDetail:
    a, r = risk_alerts, risk_rules
    row = conn.execute(
        select(
            a.c.id,
            r.c.code,
            r.c.description,
            r.c.version,
            r.c.params,
            a.c.account_id,
            accounts.c.public_id,
            a.c.window_start,
            a.c.window_end,
            a.c.severity,
            a.c.status,
        )
        .join(r, r.c.id == a.c.rule_id)
        .join(accounts, accounts.c.id == a.c.account_id)
        .where(a.c.id == alert_id)
    ).first()
    if row is None:
        raise AlertNotFoundError(alert_id)
    (label,) = label_alerts(conn, [(str(row.code), int(row.account_id))])
    return AlertDetail(
        **alert_out(row, label).model_dump(),
        rule_description=row.description,
        rule_version=row.version,
        params=row.params,
        evidence=build_evidence(conn, load_evidence_rows(conn, alert_id)),
    )
