from pathlib import Path

import pytest

from nexus.graph import queries
from nexus.graph.model import Engine, Question
from nexus.graph.queries import MAX_Q4_DEPTH, load_query, render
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


def test_gql_files_exist_for_every_question() -> None:
    for question in Question:
        assert load_query(question, Engine.BIGQUERY).text.lstrip().startswith("--")


def test_render_q4_inserts_edge_bound_from_depth() -> None:
    q = load_query(Question.Q4, Engine.BIGQUERY)
    out = render(q, {"account_id": 5, "depth": 4, "sys": 1})
    assert "{1, 12}" in out
    assert "{max_edges}" not in out


@pytest.mark.parametrize("depth", ["4", 4.0, True, 0, MAX_Q4_DEPTH + 1, "4} UNION ALL"])
def test_render_q4_rejects_non_int_or_out_of_range(depth: object) -> None:
    q = load_query(Question.Q4, Engine.BIGQUERY)
    with pytest.raises(ValueError, match="depth"):
        render(q, {"account_id": 5, "depth": depth, "sys": 1})


def test_render_leaves_other_texts_untouched() -> None:
    for question in Question:
        q = load_query(question, Engine.MYSQL)
        assert render(q, {}) == q.text
    for question in (Question.Q1, Question.Q2, Question.Q3):
        q = load_query(question, Engine.BIGQUERY)
        assert render(q, {}) == q.text
