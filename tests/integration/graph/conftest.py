"""Fixture com BigQuery real para os testes do grafo (Q1-Q4 e o benchmark reutilizam)."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from google.cloud import bigquery
from sqlalchemy import Engine as SqlEngine
from sqlalchemy import text

from nexus.config import Settings
from nexus.db.schema import metadata
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.graph.bq import GraphBigQuery
from nexus.graph.ddl import init_graph
from nexus.risk.detect import data_period, run_detection
from nexus.sync.bigquery import BigQueryWarehouse
from nexus.sync.catalog import TABLES
from nexus.sync.pipeline import sync_table

_QUIET: dict[str, Any] = {"lag": timedelta(0), "quiet_db": True}


@dataclass(frozen=True)
class BqGraphDataset:
    """O que os testes do grafo recebem: o MySQL com o perfil `tiny` e o espelho com o grafo."""

    engine: SqlEngine  # MySQL com os dados `tiny` (e os alertas já detectados)
    gq: GraphBigQuery  # executor ligado ao dataset temporário
    client: bigquery.Client
    project: str
    dataset: str


@pytest.fixture(scope="module")
def bq_graph_dataset(engine: SqlEngine) -> Iterator[BqGraphDataset]:
    settings = Settings()
    if not settings.bq_project:
        pytest.skip("sem NEXUS_BQ_PROJECT")
    # Escopo `module`: a carga e o sync são pagos uma vez por arquivo. Esvazia o MySQL aqui
    # porque `clean_db` é por função.
    with engine.begin() as c:
        c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in reversed(metadata.sorted_tables):
            c.execute(text(f"TRUNCATE TABLE `{table.name}`"))
        c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    load_dataset(
        engine, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    with engine.connect() as c:
        period = data_period(c)
    run_detection(engine, period)  # para risk_alerts ter linhas

    client = bigquery.Client(project=settings.bq_project, location=settings.bq_location)
    dataset = f"nexus_test_{uuid4().hex[:8]}"
    warehouse = BigQueryWarehouse(
        client, dataset, settings.bq_location, settings.bq_max_bytes_billed
    )
    try:
        specs = list(TABLES.values())
        warehouse.ensure_tables(specs)
        for spec in specs:
            sync_table(engine, warehouse, spec, **_QUIET)
        gq = GraphBigQuery(client, dataset, settings.bq_max_bytes_billed)
        init_graph(gq, client.project, dataset)
        yield BqGraphDataset(engine, gq, client, client.project, dataset)
    finally:
        client.delete_dataset(
            f"{client.project}.{dataset}", delete_contents=True, not_found_ok=True
        )
