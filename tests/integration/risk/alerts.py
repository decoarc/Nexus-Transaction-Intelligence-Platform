"""Conteúdo dos alertas gravados, para comparar execuções diferentes da detecção."""

from sqlalchemy import Engine, text


def alert_contents(engine: Engine) -> set[tuple[object, ...]]:
    """Chave, severidade e evidências de cada alerta (sem ids gerados pelo banco)."""
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT r.code, a.account_id, a.window_start, a.severity,"
                " e.evidence_type, e.ref_id, CAST(e.details AS CHAR)"
                " FROM risk_alerts a JOIN risk_rules r ON r.id = a.rule_id"
                " LEFT JOIN alert_evidence e ON e.alert_id = a.id"
            )
        ).all()
    return {tuple(r) for r in rows}
