"""Consultas das quatro perguntas, uma por arquivo: `.sql` (MySQL) e `.gql` (BigQuery)."""

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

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
