from pathlib import Path

import pytest

from nexus.graph import queries
from nexus.graph.model import Engine, Question
from nexus.graph.queries import load_query
from nexus.risk.rules import cycles


def test_rule_uses_q1_file_text() -> None:
    q = load_query(Question.Q1, Engine.MYSQL)
    assert q.text == cycles.RINGS
    assert q.path.name == "q1_cycles_temporal.sql"
    assert ":lookback" in q.text


def test_missing_query_file_names_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(queries, "files", lambda _pkg: tmp_path)
    with pytest.raises(FileNotFoundError, match=r"q2_cycles_structural\.gql"):
        load_query(Question.Q2, Engine.BIGQUERY)
