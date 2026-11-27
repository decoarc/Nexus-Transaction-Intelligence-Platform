"""`nexus graph query`: o caminho só-MySQL não precisa de GCP; sem projeto, `both` falha."""

from types import SimpleNamespace

import pytest
from sqlalchemy import Engine
from typer.testing import CliRunner, Result

from nexus import cli
from nexus.cli import app
from nexus.config import get_settings
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.graph.bq import GraphBigQuery
from nexus.graph.model import QueryResult

pytestmark = pytest.mark.integration


def _cli(mysql_url: str, monkeypatch: pytest.MonkeyPatch, *args: str) -> Result:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    monkeypatch.setenv("NEXUS_BQ_PROJECT", "")
    get_settings.cache_clear()
    try:
        return CliRunner().invoke(app, ["graph", "query", *args])
    finally:
        get_settings.cache_clear()


def test_cli_mysql_only_without_project(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    result = _cli(mysql_url, monkeypatch, "q1", "--engine", "mysql")
    assert result.exit_code == 0, result.output
    assert "linhas:" in result.output
    assert "comparação" not in result.output


def test_cli_both_without_project_fails(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _cli(mysql_url, monkeypatch, "q1")
    assert result.exit_code == 1
    assert "NEXUS_BQ_PROJECT" in result.output


def test_cli_missing_required_option_fails(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _cli(mysql_url, monkeypatch, "q2", "--engine", "mysql")
    assert result.exit_code == 1
    assert "--seed" in result.output


def test_cli_both_different_exits_1(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    monkeypatch.setattr(cli, "make_bq_client", lambda settings: SimpleNamespace(project="p"))
    monkeypatch.setattr(
        GraphBigQuery,
        "run",
        lambda self, text, params: QueryResult(
            [{"transfer_ids": [999999991, 999999992, 999999993], "closed_at": None}],
            0.1,
            0.1,
            0,
            0,
            None,
        ),
    )
    result = _cli(mysql_url, monkeypatch, "q1")
    assert result.exit_code == 1, result.output
    assert "comparação: diferente" in result.output
