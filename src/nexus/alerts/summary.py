"""Totais e catálogo de regras (versões ativas) com precisão e recall contra o gabarito."""

from sqlalchemy import Connection, text

from nexus.alerts.models import RuleOut, StatsOut
from nexus.risk.catalog import CATALOG
from nexus.risk.report import CUSTOMER_ACCOUNTS, rule_metrics
from nexus.risk.truth import TARGETS, has_ground_truth


def get_stats(conn: Connection) -> StatsOut:
    return StatsOut(
        customer_accounts=int(conn.scalar(text(CUSTOMER_ACCOUNTS)) or 0),
        transfers=int(conn.scalar(text("SELECT COUNT(*) FROM transfers")) or 0),
        alerts=int(
            conn.scalar(
                text(
                    "SELECT COUNT(*) FROM risk_alerts a"
                    " JOIN risk_rules r ON r.id = a.rule_id WHERE r.is_active = 1"
                )
            )
            or 0
        ),
    )


def list_rules(conn: Connection) -> list[RuleOut]:
    """Versões ativas na ordem do `CATALOG`; sem gabarito, precisão e recall saem nulos."""
    counts = {
        str(r.code): (int(r.version), int(r.n))
        for r in conn.execute(
            text(
                "SELECT r.code, r.version, COUNT(a.id) AS n FROM risk_rules r"
                " LEFT JOIN risk_alerts a ON a.rule_id = r.id"
                " WHERE r.is_active = 1 GROUP BY r.id, r.code, r.version"
            )
        )
    }
    graded = has_ground_truth(conn)
    rules = []
    for spec in CATALOG:
        version, alerts = counts.get(spec.code, (spec.version, 0))
        metrics = rule_metrics(conn, spec.code) if graded else None
        rules.append(
            RuleOut(
                code=spec.code,
                version=version,
                description=spec.description,
                params=dict(spec.params),
                alerts=alerts,
                unit=TARGETS[spec.code].unit,
                precision=metrics.precision if metrics else None,
                recall=metrics.recall if metrics else None,
            )
        )
    return rules
