from typing import Any

from nexus.graph.compare import Comparison, compare, normalize
from nexus.graph.model import QueryResult, Question


def _ok(rows: list[dict[str, Any]]) -> QueryResult:
    return QueryResult(rows, 1.0, None, 0, 0, None)


def test_q2_rotation_and_dedup() -> None:
    rows: list[dict[str, Any]] = [{"accounts": ",5,9,7,"}, {"accounts": [7, 5, 9]}]
    assert normalize(Question.Q2, rows) == frozenset({(5, 9, 7)})


def test_q2_direction_matters() -> None:
    assert normalize(Question.Q2, [{"accounts": ",5,9,7,"}]) != normalize(
        Question.Q2, [{"accounts": ",5,7,9,"}]
    )


def test_q2_ignores_extra_columns() -> None:
    rows = [{"origin": 5, "depth": 3, "accounts": ",5,9,7,"}]
    assert normalize(Question.Q2, rows) == frozenset({(5, 9, 7)})


def test_q1_accepts_string_and_array() -> None:
    assert normalize(Question.Q1, [{"transfer_ids": "3,8,11"}]) == normalize(
        Question.Q1, [{"transfer_ids": [3, 8, 11]}]
    )


def test_q1_keeps_ring_order() -> None:
    assert normalize(Question.Q1, [{"transfer_ids": "11,3,8"}]) == frozenset({(11, 3, 8)})


def test_q3_tuple_of_type_id_distance() -> None:
    rows = [{"node_type": "Account", "node_id": "5", "distance": "2"}]
    assert normalize(Question.Q3, rows) == frozenset({("Account", 5, 2)})


def test_q4_account_id() -> None:
    rows: list[dict[str, Any]] = [{"account_id": "7"}, {"account_id": 7}, {"account_id": 9}]
    assert normalize(Question.Q4, rows) == frozenset({7, 9})


def test_compare_counts_differences() -> None:
    mysql = _ok([{"account_id": 1}, {"account_id": 2}, {"account_id": 3}])
    bigquery = _ok([{"account_id": 2}, {"account_id": 3}, {"account_id": 4}, {"account_id": 5}])
    result = compare(Question.Q4, mysql, bigquery)
    assert result == Comparison(status="diferente", only_mysql=1, only_bigquery=2, size=2)


def test_compare_equal() -> None:
    mysql = _ok([{"account_id": 1}, {"account_id": 2}])
    bigquery = _ok([{"account_id": 2}, {"account_id": 1}])
    assert compare(Question.Q4, mysql, bigquery) == Comparison(
        status="igual", only_mysql=0, only_bigquery=0, size=2
    )


def test_compare_not_ok_side() -> None:
    ok_result = _ok([{"account_id": 1}])
    failed = QueryResult([], 1.0, None, 0, 0, "timeout")
    assert compare(Question.Q4, ok_result, failed).status == "sem comparação"
    assert compare(Question.Q4, failed, ok_result).status == "sem comparação"
