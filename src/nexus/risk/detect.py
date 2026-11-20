"""Orquestração: sincroniza o catálogo, roda cada regra e grava os alertas novos."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, select, text

from nexus.db.retry import run_transaction
from nexus.db.schema import risk_rules
from nexus.risk.catalog import CATALOG, sync_catalog
from nexus.risk.model import Period, RuleFn
from nexus.risk.persist import persist_hits
from nexus.risk.rules.cycles import circular_transfer
from nexus.risk.rules.sharing import shared_device, shared_identifier
from nexus.risk.rules.velocity import destination_concentration, high_frequency

RULES: Mapping[str, RuleFn] = {
    "high_frequency": high_frequency,
    "destination_concentration": destination_concentration,
    "circular_transfer": circular_transfer,
    "shared_device": shared_device,
    "shared_identifier": shared_identifier,
}

# Regras que olham o estado acumulado até `period.end` e ignoram `period.start`: dividi-las
# por dia recalcularia todo o histórico a cada fatia.
STATE_RULES: frozenset[str] = frozenset({"shared_device", "shared_identifier"})

DATA_RANGE = """
SELECT MIN(created_at), MAX(created_at) FROM transfers
WHERE source_account_id <> 1 AND destination_account_id <> 1
"""


@dataclass(frozen=True, slots=True)
class DetectionReport:
    new_alerts: dict[str, int]
    seconds: float


def data_period(conn: Connection) -> Period:
    """Do primeiro ao último instante com transferências entre clientes (período vazio se não
    houver nenhuma)."""
    first, last = conn.execute(text(DATA_RANGE)).one()
    if first is None:
        epoch = datetime(1970, 1, 1)
        return Period(epoch, epoch)
    return Period(first, last + timedelta(microseconds=1))


def run_detection(
    engine: Engine, period: Period, *, codes: Sequence[str] | None = None
) -> DetectionReport:
    """Roda as regras ativas (ou só `codes`), uma transação por regra."""
    selected = list(RULES) if codes is None else list(codes)
    unknown = [c for c in selected if c not in RULES]
    if unknown:
        raise ValueError(f"regra desconhecida: {', '.join(unknown)}")
    known = {spec.code for spec in CATALOG}
    started = time.perf_counter()
    new_alerts: dict[str, int] = {}
    for code in selected:
        if code not in known:
            raise ValueError(f"regra sem versão no catálogo: {code}")

        def run_rule(conn: Connection, code: str = code) -> int:
            rule_id = sync_catalog(conn)[code]
            params: dict[str, Any] = conn.execute(
                select(risk_rules.c.params).where(risk_rules.c.id == rule_id)
            ).scalar_one()
            return persist_hits(conn, rule_id, RULES[code](conn, params, period))

        new_alerts[code] = run_transaction(engine, run_rule)
    return DetectionReport(new_alerts, time.perf_counter() - started)
