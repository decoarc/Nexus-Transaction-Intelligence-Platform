"""Catálogo versionado das regras. Mudar um parâmetro padrão exige nova versão."""

from collections.abc import Sequence

from sqlalchemy import Connection, insert, select, update

from nexus.db.schema import risk_rules
from nexus.risk.model import RuleSpec

CATALOG: tuple[RuleSpec, ...] = (
    RuleSpec(
        "high_frequency",
        1,
        "Muitos envios da mesma conta em pouco tempo",
        {"min_count": 20, "window_minutes": 60},
    ),
    RuleSpec(
        "destination_concentration",
        1,
        "Muitas origens distintas enviando para a mesma conta numa janela",
        {"min_sources": 8, "window_hours": 24},
    ),
    RuleSpec(
        "circular_transfer",
        1,
        "Dinheiro que volta à conta de origem passando por outras contas",
        {"min_length": 3, "max_length": 6, "max_hours": 72},
    ),
    RuleSpec(
        "shared_device",
        1,
        "Mesmo dispositivo usado por clientes diferentes",
        {"min_customers": 3},
    ),
    RuleSpec(
        "shared_identifier",
        1,
        "Mesmo telefone, e-mail ou endereço em clientes diferentes",
        {"min_customers": 3},
    ),
)


def sync_catalog(conn: Connection, catalog: Sequence[RuleSpec] = CATALOG) -> dict[str, int]:
    """Garante cada versão do catálogo em `risk_rules`, desativa as anteriores do mesmo código
    e devolve código → id da versão ativa."""
    ids: dict[str, int] = {}
    for spec in catalog:
        rule_id = conn.scalar(
            select(risk_rules.c.id).where(
                risk_rules.c.code == spec.code, risk_rules.c.version == spec.version
            )
        )
        if rule_id is None:
            rule_id = conn.execute(
                insert(risk_rules).values(
                    code=spec.code,
                    version=spec.version,
                    description=spec.description,
                    params=spec.params,
                    is_active=1,
                )
            ).lastrowid
        conn.execute(
            update(risk_rules)
            .where(risk_rules.c.code == spec.code)
            .values(is_active=(risk_rules.c.version == spec.version))
        )
        ids[spec.code] = int(rule_id)
    return ids
