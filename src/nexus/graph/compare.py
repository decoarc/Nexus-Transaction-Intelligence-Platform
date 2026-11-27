"""Normalização e comparação dos resultados de MySQL e BigQuery para as perguntas Q1..Q4."""

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from nexus.graph.model import QueryResult, Question


@dataclass(frozen=True)
class Comparison:
    status: Literal["igual", "diferente", "sem comparação"]
    only_mysql: int
    only_bigquery: int
    size: int  # tamanho do conjunto em comum entre os dois motores


def _split_ids(value: Any) -> list[int]:
    """Aceita string com vírgulas ("3,8,11" ou ",5,9,7,") ou lista de ids."""
    items: Iterable[Any] = value.split(",") if isinstance(value, str) else value
    return [int(item) for item in items if str(item).strip() != ""]


def _rotate_to_smallest(ids: list[int]) -> tuple[int, ...]:
    """Rotaciona o ciclo para começar pela menor conta, preservando a direção."""
    if not ids:
        return ()
    start = ids.index(min(ids))
    return tuple(ids[start:] + ids[:start])


def normalize(question: Question, rows: Sequence[Mapping[str, Any]]) -> frozenset[Hashable]:
    """Reduz as linhas de uma pergunta a um conjunto comparável entre motores.

    Lê apenas as colunas nomeadas para cada pergunta; colunas extras são ignoradas.
    """
    if question is Question.Q1:
        return frozenset(tuple(_split_ids(row["transfer_ids"])) for row in rows)
    if question is Question.Q2:
        return frozenset(_rotate_to_smallest(_split_ids(row["accounts"])) for row in rows)
    if question is Question.Q3:
        return frozenset(
            (str(row["node_type"]), int(row["node_id"]), int(row["distance"])) for row in rows
        )
    return frozenset(int(row["account_id"]) for row in rows)


def compare(question: Question, mysql: QueryResult, bigquery: QueryResult) -> Comparison:
    """Compara os conjuntos normalizados; sem comparação se algum lado falhou."""
    if not (mysql.ok and bigquery.ok):
        return Comparison(status="sem comparação", only_mysql=0, only_bigquery=0, size=0)
    left = normalize(question, mysql.rows)
    right = normalize(question, bigquery.rows)
    only_mysql = len(left - right)
    only_bigquery = len(right - left)
    status: Literal["igual", "diferente"] = (
        "igual" if only_mysql == 0 and only_bigquery == 0 else "diferente"
    )
    return Comparison(
        status=status,
        only_mysql=only_mysql,
        only_bigquery=only_bigquery,
        size=len(left & right),
    )
