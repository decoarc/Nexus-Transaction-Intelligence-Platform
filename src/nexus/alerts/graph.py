"""Vizinhança de um alerta como grafo, só do MySQL (nunca do BigQuery).

Sementes: o que a evidência aponta. Vizinhos: 1 salto a partir delas. As sementes sempre entram;
os vizinhos entram em ordem estável até `MAX_NODES`. As chaves internas (`NodeKey`) nunca saem:
a resposta usa `public_id`, `device #<id>` e o tipo do identificador, sem hash. Referências da
evidência que não resolvem são omitidas.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import Connection, and_, func, select
from sqlalchemy.orm import aliased

from nexus.alerts.evidence import EvidenceRow, load_evidence_rows
from nexus.alerts.models import (
    AlertGraph,
    AlertNotFoundError,
    EdgeType,
    GraphEdge,
    GraphNode,
    NodeType,
)
from nexus.db.schema import (
    account_devices,
    accounts,
    customer_identifiers,
    customers,
    devices,
    risk_alerts,
    transfers,
)

MAX_NODES = 150
SYSTEM_ACCOUNT_ID = 1

NodeKey = tuple[NodeType, int]
GroupKey = tuple[str, bytes]  # (tipo, value_hash): usado só para casar; nunca sai na resposta

_ORDER: dict[NodeType, int] = {"Account": 0, "Customer": 1, "Device": 2, "Identifier": 3}


def cap_nodes(
    seeds: list[NodeKey], neighbors: list[NodeKey], limit: int
) -> tuple[list[NodeKey], bool]:
    """Sementes primeiro; vizinhos por (tipo, id) até o teto. `True` se algum vizinho caiu."""
    room = max(limit - len(seeds), 0)
    ordered = sorted(neighbors, key=lambda k: (_ORDER[k[0]], k[1]))
    return [*seeds, *ordered[:room]], len(ordered) > room


def _ints(values: Any) -> list[int]:
    return [int(v) for v in values] if isinstance(values, list) else []


def _evidence_refs(
    rows: list[EvidenceRow], alert_account: int
) -> tuple[list[int], list[int], int | None, int | None]:
    """Contas, transferências, dispositivo e identificador que a evidência aponta (ainda sem
    confirmar no banco)."""
    account_ids, transfer_ids = [alert_account], []
    device_id = identifier_id = None
    for r in rows:
        if r.type == "path":
            account_ids += _ints(r.details.get("accounts"))
            transfer_ids += _ints(r.details.get("transfers"))
        elif r.type == "transfer" and r.ref_id is not None:
            transfer_ids.append(r.ref_id)
        elif r.type == "device":
            device_id = r.ref_id
            account_ids += _ints(r.details.get("other_accounts"))
        elif r.type == "identifier":
            identifier_id = r.ref_id
            account_ids += _ints(r.details.get("other_accounts"))
    return account_ids, transfer_ids, device_id, identifier_id


def _groups(conn: Connection, by: str, values: list[int]) -> dict[GroupKey, int]:
    """Grupos de identificador (mesmo tipo e hash, 2 clientes ou mais) dos identificadores cuja
    coluna `by` (`id` ou `customer_id`) está em `values`, com o menor id do grupo."""
    s, g = aliased(customer_identifiers), aliased(customer_identifiers)
    rows = conn.execute(
        select(g.c.type, g.c.value_hash, func.min(g.c.id).label("first"))
        .join(s, and_(g.c.type == s.c.type, g.c.value_hash == s.c.value_hash))
        .where(s.c[by].in_(values))
        .group_by(g.c.type, g.c.value_hash)
        .having(func.count(func.distinct(g.c.customer_id)) >= 2)
    ).all()
    return {(r.type, bytes(r.value_hash)): int(r.first) for r in rows}


def _seed_group(conn: Connection, identifier_id: int | None) -> tuple[GroupKey, int] | None:
    if identifier_id is None:
        return None
    found = _groups(conn, "id", [identifier_id])
    return next(iter(found.items()), None)


def _group_customers(conn: Connection, key: GroupKey) -> set[int]:
    c = customer_identifiers.c
    rows = conn.scalars(
        select(c.customer_id).where(c.type == key[0], c.value_hash == key[1]).distinct()
    )
    return {int(r) for r in rows}


def alert_graph(conn: Connection, alert_id: int) -> AlertGraph:
    alert_account = conn.scalar(
        select(risk_alerts.c.account_id).where(risk_alerts.c.id == alert_id)
    )
    if alert_account is None:
        raise AlertNotFoundError(alert_id)
    candidates, transfer_ids, device_ref, identifier_ref = _evidence_refs(
        load_evidence_rows(conn, alert_id), int(alert_account)
    )

    t = transfers.c
    seed_pairs: set[tuple[int, int]] = set()
    if transfer_ids:
        for r in conn.execute(
            select(t.source_account_id, t.destination_account_id).where(t.id.in_(transfer_ids))
        ):
            seed_pairs.add((r.source_account_id, r.destination_account_id))
            candidates += [r.source_account_id, r.destination_account_id]

    a = accounts.c
    owner: dict[int, int] = {
        int(r.id): int(r.customer_id)
        for r in conn.execute(
            select(a.id, a.customer_id).where(
                a.id.in_(set(candidates) - {SYSTEM_ACCOUNT_ID}), a.customer_id.is_not(None)
            )
        )
    }
    seed_accounts = [i for i in dict.fromkeys(candidates) if i in owner]
    seed_customers = sorted(set(owner.values()))
    seed_device = (
        conn.scalar(select(devices.c.id).where(devices.c.id == device_ref))
        if device_ref is not None
        else None
    )
    seed_group = _seed_group(conn, identifier_ref)

    seeds: list[NodeKey] = [("Account", i) for i in seed_accounts]
    seeds += [("Customer", i) for i in seed_customers]
    if seed_device is not None:
        seeds.append(("Device", int(seed_device)))
    if seed_group is not None:
        seeds.append(("Identifier", seed_group[1]))

    neighbors = _neighbors(conn, seed_accounts, seed_customers, seed_device, seed_group)
    neighbors -= set(seeds)
    kept, truncated = cap_nodes(seeds, sorted(neighbors), MAX_NODES)
    highlighted = {k for k in seeds if k[0] != "Customer"}
    nodes, edges = _render(conn, kept, highlighted, seed_pairs)
    return AlertGraph(
        nodes=nodes, edges=edges, truncated=truncated, total_nodes=len(seeds) + len(neighbors)
    )


def _neighbors(
    conn: Connection,
    seed_accounts: list[int],
    seed_customers: list[int],
    seed_device: int | None,
    seed_group: tuple[GroupKey, int] | None,
) -> set[NodeKey]:
    found: set[NodeKey] = set()
    t, ad = transfers.c, account_devices.c
    if seed_accounts:
        posted = (t.status == "posted") & (
            t.source_account_id.in_(seed_accounts) | t.destination_account_id.in_(seed_accounts)
        )
        for r in conn.execute(
            select(t.source_account_id, t.destination_account_id).where(posted).distinct()
        ):
            found |= {("Account", int(r[0])), ("Account", int(r[1]))}
        found -= {("Account", SYSTEM_ACCOUNT_ID)}
        found |= {
            ("Device", int(d))
            for d in conn.scalars(select(ad.device_id).where(ad.account_id.in_(seed_accounts)))
        }
    if seed_device is not None:
        found |= {
            ("Account", int(i))
            for i in conn.scalars(select(ad.account_id).where(ad.device_id == seed_device))
            if i != SYSTEM_ACCOUNT_ID
        }
    if seed_customers:
        groups = _groups(conn, "customer_id", seed_customers)
        found |= {("Identifier", first) for first in groups.values()}
    if seed_group is not None:
        found |= {("Customer", c) for c in _group_customers(conn, seed_group[0])}
    return found


def _render(
    conn: Connection,
    kept: list[NodeKey],
    highlighted: set[NodeKey],
    seed_pairs: set[tuple[int, int]],
) -> tuple[list[GraphNode], list[GraphEdge]]:
    ids: dict[NodeType, list[int]] = {kind: [i for k, i in kept if k == kind] for kind in _ORDER}
    public: dict[NodeKey, UUID] = {}
    owner: dict[int, int] = {}
    if ids["Account"]:
        a = accounts.c
        for r in conn.execute(
            select(a.id, a.public_id, a.customer_id).where(a.id.in_(ids["Account"]))
        ):
            public[("Account", r.id)] = UUID(bytes=r.public_id)
            owner[r.id] = r.customer_id
    if ids["Customer"]:
        for cust in conn.execute(
            select(customers.c.id, customers.c.public_id).where(customers.c.id.in_(ids["Customer"]))
        ):
            public[("Customer", cust.id)] = UUID(bytes=cust.public_id)
    idents: dict[int, GroupKey] = {}
    if ids["Identifier"]:
        c = customer_identifiers.c
        for r in conn.execute(
            select(c.id, c.type, c.value_hash).where(c.id.in_(ids["Identifier"]))
        ):
            idents[r.id] = (r.type, bytes(r.value_hash))

    def name(key: NodeKey) -> str:
        kind, i = key
        prefix = {"Account": "a", "Customer": "c", "Device": "d", "Identifier": "i"}[kind]
        return f"{prefix}:{public.get(key, i)}"

    def label(key: NodeKey) -> str:
        kind, i = key
        if kind == "Device":
            return f"device #{i}"
        if kind == "Identifier":
            return idents[i][0]
        return str(public[key])[:8]

    nodes = [
        GraphNode(id=name(k), type=k[0], label=label(k), highlight=k in highlighted) for k in kept
    ]
    kept_set = set(kept)
    edges = _transfer_edges(conn, ids["Account"], public, seed_pairs)
    edges += [
        _edge("Owns", name(("Customer", cust)), name(("Account", acc)), False)
        for acc, cust in owner.items()
        if ("Customer", cust) in kept_set
    ]
    edges += _uses_edges(conn, ids, name, highlighted)
    edges += _identifier_edges(conn, ids["Customer"], idents, name, highlighted)
    return nodes, edges


def _edge(kind: EdgeType, source: str, target: str, highlight: bool) -> GraphEdge:
    return GraphEdge(source=source, target=target, type=kind, highlight=highlight)


def _transfer_edges(
    conn: Connection,
    account_ids: list[int],
    public: dict[NodeKey, UUID],
    seed_pairs: set[tuple[int, int]],
) -> list[GraphEdge]:
    if not account_ids:
        return []
    t = transfers.c
    rows = conn.execute(
        select(
            t.source_account_id,
            t.destination_account_id,
            func.count().label("n"),
            func.sum(t.amount_cents).label("total"),
        )
        .where(
            t.status == "posted",
            t.source_account_id.in_(account_ids),
            t.destination_account_id.in_(account_ids),
        )
        .group_by(t.source_account_id, t.destination_account_id)
    )
    return [
        GraphEdge(
            source=f"a:{public[('Account', r.source_account_id)]}",
            target=f"a:{public[('Account', r.destination_account_id)]}",
            type="Transfers",
            highlight=(r.source_account_id, r.destination_account_id) in seed_pairs,
            count=int(r.n),
            sum_cents=int(r.total),
        )
        for r in rows
    ]


def _uses_edges(
    conn: Connection, ids: dict[NodeType, list[int]], name: Any, highlighted: set[NodeKey]
) -> list[GraphEdge]:
    if not ids["Account"] or not ids["Device"]:
        return []
    ad = account_devices.c
    return [
        _edge(
            "Uses",
            name(("Account", r.account_id)),
            name(("Device", r.device_id)),
            ("Device", r.device_id) in highlighted and ("Account", r.account_id) in highlighted,
        )
        for r in conn.execute(
            select(ad.account_id, ad.device_id).where(
                ad.account_id.in_(ids["Account"]), ad.device_id.in_(ids["Device"])
            )
        )
    ]


def _identifier_edges(
    conn: Connection,
    customer_ids: list[int],
    idents: dict[int, GroupKey],
    name: Any,
    highlighted: set[NodeKey],
) -> list[GraphEdge]:
    if not customer_ids or not idents:
        return []
    node_of = {group: i for i, group in idents.items()}
    c = customer_identifiers.c
    edges: list[GraphEdge] = []
    for r in conn.execute(
        select(c.customer_id, c.type, c.value_hash).where(c.customer_id.in_(customer_ids))
    ):
        node = node_of.get((r.type, bytes(r.value_hash)))
        if node is not None:
            edges.append(
                _edge(
                    "HasIdentifier",
                    name(("Customer", r.customer_id)),
                    name(("Identifier", node)),
                    ("Identifier", node) in highlighted,
                )
            )
    return edges
