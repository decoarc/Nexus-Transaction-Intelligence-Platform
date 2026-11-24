"""Visões e Property Graph contra o BigQuery real. Pulado sem NEXUS_BQ_PROJECT."""

import pytest
from sqlalchemy import text

from nexus.config import Settings
from nexus.graph.ddl import init_graph
from tests.integration.graph.conftest import BqGraphDataset

pytestmark = [
    pytest.mark.integration,
    pytest.mark.bigquery,
    pytest.mark.skipif(not Settings().bq_project, reason="sem NEXUS_BQ_PROJECT"),
]


def test_init_graph_idempotent(bq_graph_dataset: BqGraphDataset) -> None:
    d = bq_graph_dataset
    init_graph(d.gq, d.project, d.dataset)  # segunda vez: não falha
    init_graph(d.gq, d.project, d.dataset)
    rows = d.gq.run(
        f"SELECT property_graph_name FROM `{d.project}.{d.dataset}`"
        ".INFORMATION_SCHEMA.PROPERTY_GRAPHS",
        {},
    )
    assert rows.error is None, rows.error
    assert [r["property_graph_name"] for r in rows.rows] == ["nexus_graph"]
    for view in ("graph_transfer_pairs", "graph_shared_identifiers"):
        assert d.client.get_table(f"{d.project}.{d.dataset}.{view}").table_type == "VIEW"


def test_graph_is_queryable(bq_graph_dataset: BqGraphDataset) -> None:
    d = bq_graph_dataset
    result = d.gq.run(
        f"""GRAPH `{d.project}.{d.dataset}.nexus_graph`
MATCH (c:Customer)-[:Owns]->(a:Account)
RETURN COUNT(*) AS n""",
        {},
    )
    assert result.error is None, result.error
    with d.engine.connect() as c:
        expected = c.execute(
            text("SELECT COUNT(*) FROM accounts WHERE customer_id IS NOT NULL")
        ).scalar()
    assert result.rows[0]["n"] == expected
