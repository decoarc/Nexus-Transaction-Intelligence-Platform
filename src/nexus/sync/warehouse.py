"""Interface do destino (BigQuery) e o SQL que ele executa."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from nexus.db.schema import metadata
from nexus.sync.catalog import Kind, SyncTable, bq_type
from nexus.sync.state import Watermark


@dataclass(frozen=True)
class MergeStats:
    inserted: int
    updated: int
    bytes_processed: int
    bytes_billed: int


@dataclass(frozen=True)
class Checksum:
    count: int
    key_sum: int  # soma de cada coluna da chave, somadas
    money_sum: int  # soma das colunas de `money` (0 se não houver)
    content_sum: int  # soma das colunas de `content` (datas em microssegundos desde a época)


class Warehouse(Protocol):
    def ensure_tables(self, specs: Sequence[SyncTable]) -> None: ...

    def recreate_tables(self, specs: Sequence[SyncTable]) -> None:
        """Apaga as tabelas de destino (se existirem) e as cria vazias."""
        ...

    def is_empty(self, spec: SyncTable) -> bool:
        """A tabela de destino não tem linha (ou não existe)."""
        ...

    def load_staging(self, spec: SyncTable, run_id: str, files: Sequence[Path]) -> str:
        """Carrega os Parquet numa staging e devolve o nome dela."""
        ...

    def merge(self, spec: SyncTable, staging: str) -> MergeStats: ...

    def drop_staging(self, staging: str) -> None: ...

    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        """Append-only: id <= upto.id; mutáveis: tupla da marca <= upto; None: tudo."""
        ...


def staging_name(spec: SyncTable, run_id: str) -> str:
    return f"_staging_{spec.name}_{run_id}"


def upto_values(spec: SyncTable, upto: Watermark) -> list[datetime | int]:
    """Valores de `upto` na ordem de `spec.watermark`."""
    if spec.kind is Kind.APPEND:
        return [upto.id]
    if upto.updated_at is None:
        raise ValueError(f"marca sem updated_at para a tabela mutável {spec.name}")
    values: list[datetime | int] = [upto.updated_at, upto.id, upto.id2]
    return values[: len(spec.watermark)]


def _literal(value: datetime | int) -> str:
    if isinstance(value, datetime):
        naive_utc = value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value
        return f"TIMESTAMP '{naive_utc:%Y-%m-%d %H:%M:%S.%f}+00'"
    return str(value)


def _upto_condition(spec: SyncTable, upto: Watermark) -> str:
    """`(colunas da marca) <= upto`, expandido: o BigQuery não compara tuplas."""
    columns = spec.watermark
    values = [_literal(v) for v in upto_values(spec, upto)]
    expr = f"{columns[-1]} <= {values[-1]}"
    for col, val in zip(reversed(columns[:-1]), reversed(values[:-1]), strict=True):
        expr = f"{col} < {val} OR ({col} = {val} AND ({expr}))"
    return expr


def merge_sql(spec: SyncTable, dataset: str, staging: str) -> str:
    key = ", ".join(spec.key)
    order = "updated_at DESC" if spec.kind is Kind.MUTABLE else key
    on = " AND ".join(f"T.{c} = S.{c}" for c in spec.key)
    sql = (
        f"MERGE `{dataset}.{spec.name}` T\n"
        f"USING (SELECT * FROM `{dataset}.{staging}` WHERE TRUE "
        f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {key} ORDER BY {order}) = 1) S\n"
        f"ON {on}\n"
        "WHEN NOT MATCHED THEN INSERT ROW"
    )
    if spec.kind is Kind.MUTABLE:
        sets = ", ".join(f"{c} = S.{c}" for c in spec.columns if c not in spec.key)
        sql += f"\nWHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE SET {sets}"
    return sql


def _sum(expr: str) -> str:
    return f"IFNULL(SUM(CAST({expr} AS BIGNUMERIC)), CAST(0 AS BIGNUMERIC))"


def _total(columns: Sequence[str]) -> str:
    """Soma das colunas da linha; NULL conta como 0, como no warehouse em memória."""
    return " + ".join(f"IFNULL({c}, 0)" for c in columns)


def _content(spec: SyncTable) -> list[str]:
    """Colunas de `content` como inteiros: TIMESTAMP vira microssegundos desde a época."""
    table = metadata.tables[spec.name]
    return [f"UNIX_MICROS({c})" if bq_type(table.c[c]) == "TIMESTAMP" else c for c in spec.content]


def checksum_sql(spec: SyncTable, dataset: str, upto: Watermark | None) -> str:
    key_sum = _sum(_total(spec.key))
    money_sum = _sum(_total(spec.money)) if spec.money else "CAST(0 AS BIGNUMERIC)"
    content_sum = _sum(_total(_content(spec)))
    sql = (
        f"SELECT COUNT(*) AS n, {key_sum} AS key_sum, {money_sum} AS money_sum, "
        f"{content_sum} AS content_sum\n"
        f"FROM `{dataset}.{spec.name}`"
    )
    if upto is not None:
        sql += f"\nWHERE {_upto_condition(spec, upto)}"
    return sql
