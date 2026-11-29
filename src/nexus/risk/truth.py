"""Réguas do gabarito do gerador: o que conta como acerto de cada regra e o selo por alerta.

O relatório de precisão e o dashboard usam as mesmas consultas, para que o selo de um alerta
concorde com o que o relatório conta.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Connection, text

Unit = Literal["account", "customer"]
TruthState = Literal["hit", "other_case", "family", "false_positive"]


@dataclass(frozen=True, slots=True)
class Target:
    case_type: str
    roles: frozenset[str]
    unit: Unit


TARGETS: Mapping[str, Target] = {
    "high_frequency": Target("burst", frozenset({"actor"}), "account"),
    "destination_concentration": Target("smurfing", frozenset({"collector"}), "account"),
    "circular_transfer": Target("cycle", frozenset({"member"}), "account"),
    "shared_device": Target("shared_device", frozenset({"member"}), "account"),
    "shared_identifier": Target("shared_identifier", frozenset({"member"}), "customer"),
}


@dataclass(frozen=True, slots=True)
class TruthLabel:
    state: TruthState
    case_type: str | None
    role: str | None


def to_unit(conn: Connection, accounts: Iterable[int], unit: Unit) -> set[int]:
    ids = set(accounts)
    if unit == "account" or not ids:
        return ids
    rows = conn.execute(
        text("SELECT DISTINCT customer_id FROM accounts WHERE id IN :ids").bindparams(
            ids=tuple(sorted(ids))
        )
    )
    return {int(r[0]) for r in rows}


def ground_truth(conn: Connection, case_type: str, roles: frozenset[str] | None) -> set[int]:
    sql = (
        "SELECT ca.account_id FROM ground_truth_case_accounts ca"
        " JOIN ground_truth_cases c ON c.id = ca.case_id WHERE c.case_type = :t"
    )
    params: dict[str, object] = {"t": case_type}
    if roles is not None:
        sql += " AND ca.role IN :roles"
        params["roles"] = tuple(sorted(roles))
    stmt = text(sql)
    if roles is not None:
        stmt = stmt.bindparams(roles=params["roles"])
    return {int(r[0]) for r in conn.execute(stmt, {"t": case_type})}


def family_accounts(conn: Connection) -> set[int]:
    """Contas de clientes que dividem o endereço com outro cliente (famílias legítimas)."""
    rows = conn.execute(
        text(
            "SELECT DISTINCT a.id FROM customer_identifiers ci"
            " JOIN customer_identifiers other ON other.type = 'address'"
            "  AND other.value_hash = ci.value_hash AND other.customer_id <> ci.customer_id"
            " JOIN accounts a ON a.customer_id = ci.customer_id AND a.kind = 'customer'"
            " WHERE ci.type = 'address'"
        )
    )
    return {int(r[0]) for r in rows}


def has_ground_truth(conn: Connection) -> bool:
    return conn.execute(text("SELECT 1 FROM ground_truth_cases LIMIT 1")).first() is not None


def _owners(conn: Connection, accounts: set[int]) -> dict[int, int]:
    rows = conn.execute(
        text("SELECT id, customer_id FROM accounts WHERE id IN :ids").bindparams(
            ids=tuple(sorted(accounts))
        )
    )
    return {int(r[0]): int(r[1]) for r in rows}


def _siblings(conn: Connection, customers: set[int]) -> dict[int, list[int]]:
    rows = conn.execute(
        text("SELECT customer_id, id FROM accounts WHERE customer_id IN :ids").bindparams(
            ids=tuple(sorted(customers))
        )
    )
    out: dict[int, list[int]] = defaultdict(list)
    for customer_id, account_id in rows:
        out[int(customer_id)].append(int(account_id))
    return out


def _participations(conn: Connection, accounts: set[int]) -> dict[int, list[tuple[str, str]]]:
    rows = conn.execute(
        text(
            "SELECT ca.account_id, c.case_type, ca.role FROM ground_truth_case_accounts ca"
            " JOIN ground_truth_cases c ON c.id = ca.case_id WHERE ca.account_id IN :ids"
        ).bindparams(ids=tuple(sorted(accounts)))
    )
    out: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for account_id, case_type, role in rows:
        out[int(account_id)].append((str(case_type), str(role)))
    return out


def label_alerts(conn: Connection, alerts: Sequence[tuple[str, int]]) -> list[TruthLabel | None]:
    """Selo de cada alerta `(rule_code, account_id)`, na mesma ordem. Sem gabarito: tudo `None`.

    Precedência: `hit` (cenário e papel que a regra persegue), `other_case` (qualquer outro
    cenário), `family`, `false_positive`. A unidade é a da regra: no cliente, vale qualquer
    conta do cliente.
    """
    if not alerts or not has_ground_truth(conn):
        return [None] * len(alerts)
    seeds = {account for _, account in alerts}
    owners = _owners(conn, seeds)
    customers = set(owners.values())
    siblings = _siblings(conn, customers) if customers else {}
    involved = seeds | {a for accounts in siblings.values() for a in accounts}
    parts = _participations(conn, involved)
    families = family_accounts(conn)

    labels: list[TruthLabel | None] = []
    for code, account in alerts:
        target = TARGETS[code]
        unit_accounts = (
            [account] if target.unit == "account" else siblings.get(owners.get(account, -1), [])
        )
        found = sorted({p for a in unit_accounts for p in parts.get(a, [])})
        hit = next(((t, r) for t, r in found if t == target.case_type and r in target.roles), None)
        if hit is not None:
            labels.append(TruthLabel("hit", *hit))
        elif found:
            labels.append(TruthLabel("other_case", *found[0]))
        elif families.intersection(unit_accounts):
            labels.append(TruthLabel("family", None, None))
        else:
            labels.append(TruthLabel("false_positive", None, None))
    return labels
