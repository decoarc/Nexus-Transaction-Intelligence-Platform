"""Modelo de resultado compartilhado entre os motores (MySQL e BigQuery)."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Engine(StrEnum):
    MYSQL = "mysql"
    BIGQUERY = "bigquery"


class Question(StrEnum):
    Q1 = "q1"
    Q2 = "q2"
    Q3 = "q3"
    Q4 = "q4"


@dataclass(frozen=True)
class QueryResult:
    rows: list[dict[str, Any]]
    seconds: float  # parede, medido no cliente
    job_seconds: float | None  # BigQuery: ended - started; MySQL: None
    bytes_processed: int  # MySQL: 0
    bytes_billed: int  # MySQL: 0
    error: str | None  # "timeout" | "bytes_limit" | mensagem; None se ok

    @property
    def ok(self) -> bool:
        return self.error is None
