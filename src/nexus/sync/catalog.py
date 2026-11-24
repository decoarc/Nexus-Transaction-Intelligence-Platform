"""Catálogo das tabelas sincronizadas com o BigQuery, derivado do `metadata` do MySQL."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import pyarrow as pa
from sqlalchemy import Column
from sqlalchemy.dialects import mysql

from nexus.db.schema import metadata


class Kind(StrEnum):
    APPEND = "append"
    MUTABLE = "mutable"


@dataclass(frozen=True)
class SyncTable:
    name: str
    kind: Kind
    key: tuple[str, ...]  # chave do MERGE
    watermark: tuple[str, ...]
    money: tuple[str, ...]  # colunas somadas no checksum
    # Colunas somadas no termo de conteúdo do checksum (datas em microssegundos desde a época).
    # Mutáveis: updated_at. Append-only: created_at e as FKs, para que um destino com o conteúdo
    # de outro dataset (re-seed com os mesmos ids) não passe na verificação.
    content: tuple[str, ...]
    partition: str | None  # coluna de partição diária no BigQuery
    cluster: tuple[str, ...]
    columns: tuple[str, ...]  # todas, na ordem do metadata


def _spec(
    name: str,
    kind: Kind,
    key: tuple[str, ...],
    watermark: tuple[str, ...],
    *,
    money: tuple[str, ...] = (),
    fks: tuple[str, ...] = (),
    partition: str | None = None,
    cluster: tuple[str, ...] | None = None,
) -> SyncTable:
    return SyncTable(
        name=name,
        kind=kind,
        key=key,
        watermark=watermark,
        money=money,
        content=("updated_at",) if kind is Kind.MUTABLE else ("created_at", *fks),
        partition=partition,
        cluster=key if cluster is None else cluster,
        columns=tuple(c.name for c in metadata.tables[name].columns),
    )


_ID = ("id",)
_UPDATED = ("updated_at", "id")

TABLES: dict[str, SyncTable] = {
    t.name: t
    for t in (
        _spec("customers", Kind.MUTABLE, _ID, _UPDATED),
        _spec("accounts", Kind.MUTABLE, _ID, _UPDATED, money=("balance_cents",)),
        _spec("devices", Kind.APPEND, _ID, _ID),
        _spec("customer_identifiers", Kind.APPEND, _ID, _ID, fks=("customer_id",)),
        _spec(
            "account_devices",
            Kind.MUTABLE,
            ("account_id", "device_id"),
            ("updated_at", "account_id", "device_id"),
        ),
        _spec(
            "transfers",
            Kind.APPEND,
            _ID,
            _ID,
            money=("amount_cents",),
            fks=("source_account_id", "destination_account_id"),
            partition="created_at",
            cluster=("source_account_id", "destination_account_id"),
        ),
        _spec(
            "ledger_entries",
            Kind.APPEND,
            _ID,
            _ID,
            money=("amount_cents",),
            fks=("transfer_id", "account_id"),
            partition="created_at",
            cluster=("account_id",),
        ),
        _spec("risk_alerts", Kind.MUTABLE, _ID, _UPDATED),
    )
}


def get_table(name: str) -> SyncTable:
    try:
        return TABLES[name]
    except KeyError:
        raise ValueError(f"tabela não sincronizada: {name}") from None


def bq_type(column: Column[Any]) -> str:
    t = column.type
    if isinstance(t, mysql.BINARY):
        if t.length == 16:
            return "STRING"
        if t.length == 32:
            return "BYTES"
    elif isinstance(t, mysql.DATETIME):
        return "TIMESTAMP"
    elif isinstance(t, mysql.BIGINT | mysql.INTEGER):
        return "INT64"
    elif isinstance(t, mysql.VARCHAR):
        return "STRING"
    raise TypeError(f"tipo sem mapeamento para o BigQuery: {column.name} {t!r}")


_ARROW = {
    "INT64": pa.int64(),
    "STRING": pa.string(),
    "BYTES": pa.binary(),
    "TIMESTAMP": pa.timestamp("us", tz="UTC"),
}


def arrow_schema(spec: SyncTable) -> pa.Schema:
    table = metadata.tables[spec.name]
    return pa.schema(
        [
            pa.field(c, _ARROW[bq_type(table.c[c])], nullable=table.c[c].nullable)
            for c in spec.columns
        ]
    )
