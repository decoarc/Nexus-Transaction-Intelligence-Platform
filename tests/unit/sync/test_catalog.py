from typing import Any

import pytest
from sqlalchemy import Column
from sqlalchemy.dialects import mysql

from nexus.db.schema import metadata
from nexus.sync.catalog import TABLES, Kind, bq_type, get_table


def test_catalog_has_the_eight_tables_in_order() -> None:
    assert list(TABLES) == [
        "customers",
        "accounts",
        "devices",
        "customer_identifiers",
        "account_devices",
        "transfers",
        "ledger_entries",
        "risk_alerts",
    ]


def test_kinds_and_watermarks() -> None:
    for name in ("transfers", "ledger_entries", "devices", "customer_identifiers"):
        assert TABLES[name].kind is Kind.APPEND
        assert TABLES[name].watermark == ("id",)
    ad = TABLES["account_devices"]
    assert ad.kind is Kind.MUTABLE
    assert ad.watermark == ("updated_at", "account_id", "device_id")
    assert ad.key == ("account_id", "device_id")


def test_columns_match_metadata() -> None:
    for name, spec in TABLES.items():
        assert spec.columns == tuple(c.name for c in metadata.tables[name].columns)


def test_bq_types() -> None:
    t = metadata.tables
    assert bq_type(t["transfers"].c.public_id) == "STRING"
    assert bq_type(t["devices"].c.fingerprint_hash) == "BYTES"
    assert bq_type(t["transfers"].c.created_at) == "TIMESTAMP"
    assert bq_type(t["accounts"].c.balance_cents) == "INT64"


def test_unknown_type_raises() -> None:
    column: Column[Any] = Column("x", mysql.JSON())
    with pytest.raises(TypeError):
        bq_type(column)


def test_get_table_unknown() -> None:
    with pytest.raises(ValueError):
        get_table("idempotency_keys")
