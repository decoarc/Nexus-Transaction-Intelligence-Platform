"""Consultas das quatro perguntas, uma por arquivo: `.sql` (MySQL) e `.gql` (BigQuery)."""

from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from nexus.graph.model import Engine, Question

_NAMES = {
    Question.Q1: "q1_cycles_temporal",
    Question.Q2: "q2_cycles_structural",
    Question.Q3: "q3_neighborhood",
    Question.Q4: "q4_component",
}
_EXTENSIONS = {Engine.MYSQL: "sql", Engine.BIGQUERY: "gql"}


@dataclass(frozen=True)
class QueryText:
    question: Question
    engine: Engine
    text: str
    path: Path


def load_query(question: Question, engine: Engine) -> QueryText:
    filename = f"{_NAMES[question]}.{_EXTENSIONS[engine]}"
    resource = files(__package__).joinpath(filename)
    if not resource.is_file():
        raise FileNotFoundError(f"arquivo de consulta ausente: {filename}")
    return QueryText(question, engine, resource.read_text(encoding="utf-8"), Path(str(resource)))


# O BigQuery aceita `@parâmetro` como limite de quantificador, mas não uma expressão
# (`{1, 3 * @depth}` é erro de sintaxe). Q4 conta profundidade em ligações conta-conta e o
# padrão GQL percorre arestas (até 3 por ligação), então o limite em arestas entra no texto
# por `str.format` de um inteiro validado, nunca de string livre.
MAX_Q4_DEPTH = 10


def _bounded_int(params: Mapping[str, Any], name: str, low: int, high: int) -> int:
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"parâmetro {name!r} deve ser inteiro entre {low} e {high}")
    return value


def render(query: QueryText, params: Mapping[str, Any]) -> str:
    """Texto pronto para o executor: só o GQL de Q4 recebe um limite literal."""
    if query.engine is Engine.BIGQUERY and query.question is Question.Q4:
        depth = _bounded_int(params, "depth", 1, MAX_Q4_DEPTH)
        return query.text.format(max_edges=3 * depth)
    return query.text
