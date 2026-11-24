import pytest
from typer.testing import CliRunner

from nexus.cli import app
from nexus.config import get_settings
from nexus.graph.ddl import graph_sql, views_sql


def test_ddl_uses_given_project_and_dataset() -> None:
    sql = graph_sql("proj-x", "ds_y")
    assert "`proj-x.ds_y.nexus_graph`" in sql
    assert "`proj-x.ds_y.graph_transfer_pairs`" in sql
    assert "`proj-x.ds_y.graph_shared_identifiers`" in sql
    for name in (
        "Customer",
        "Account",
        "Device",
        "Owns",
        "Uses",
        "Transfers",
        "TransfersTo",
        "SharesIdentifier",
    ):
        assert name in sql


def test_pairs_view_excludes_system_and_non_posted() -> None:
    pairs = views_sql("p", "d")[0]
    assert "graph_transfer_pairs" in pairs
    assert "status = 'posted'" in pairs and "<> 1" in pairs


def test_shared_identifiers_view_orders_pair() -> None:
    shared = views_sql("p", "d")[1]
    assert "graph_shared_identifiers" in shared
    assert "a.customer_id < b.customer_id" in shared
    assert "DISTINCT" in shared


def test_graph_init_without_project_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_BQ_PROJECT", "")
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["graph", "init"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 1
    assert "NEXUS_BQ_PROJECT" in result.output
    assert "Traceback" not in result.output
