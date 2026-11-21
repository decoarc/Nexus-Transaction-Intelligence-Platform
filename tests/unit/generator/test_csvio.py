from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Column

from nexus.db.schema import accounts, customers, transfers
from nexus.generator import csvio
from nexus.generator.rows import CustomerRow


def test_encode_values() -> None:
    assert csvio.encode_value(None) == "\\N"
    assert csvio.encode_value(b"\x00\xab") == "00ab"
    assert csvio.encode_value(datetime(2026, 1, 2, 3, 4, 5, 6)) == "2026-01-02 03:04:05.000006"
    assert csvio.encode_value(-15) == "-15"
    assert csvio.encode_value("a\\b") == "a\\\\b"
    assert csvio.encode_value("\\N") == "\\\\N"


def test_encode_rejects_unknown_types() -> None:
    for bad in (1.5, True, object()):
        with pytest.raises(TypeError):
            csvio.encode_value(bad)


@pytest.mark.parametrize(
    ("value", "column"),
    [
        (None, accounts.c.customer_id),
        (b"\x01" * 16, customers.c.public_id),
        (datetime(2026, 1, 1, 0, 0, 0, 1), transfers.c.created_at),
        (2**62, transfers.c.amount_cents),
        ('x,"y"\\z\n😀', customers.c.full_name),
        ("\\N", customers.c.full_name),
    ],
)
def test_decode_inverts_encode(value: object, column: Column[Any]) -> None:
    assert csvio.decode_value(csvio.encode_value(value), column) == value


def test_write_then_iter_roundtrip(tmp_path: Path) -> None:
    created = datetime(2026, 3, 4, 5, 6, 7, 8)
    rows = [
        CustomerRow(1, b"\x01" * 16, 'a,"b"\nc\\d', created),
        CustomerRow(2, b"\x02" * 16, "Maria", created),
        CustomerRow(3, b"\x03" * 16, "\\N", created),
    ]
    columns = ["id", "public_id", "full_name", "created_at"]
    path = tmp_path / "c.csv"

    assert csvio.write_csv(path, columns, rows) == 3

    batches = list(csvio.iter_csv_batches(path, customers, batch_size=2))
    assert [len(b) for b in batches] == [2, 1]
    flat = [row for batch in batches for row in batch]
    assert flat == [{c: getattr(r, c) for c in columns} for r in rows]


def test_load_data_sql_unhexes_binary_columns(tmp_path: Path) -> None:
    sql = csvio.load_data_sql(
        customers, ["id", "public_id", "full_name", "created_at"], tmp_path / "c.csv"
    )
    assert "LOCAL INFILE" in sql and "IGNORE 1 LINES" in sql
    assert "(`id`, @public_id, `full_name`, `created_at`)" in sql
    assert "SET `public_id` = UNHEX(@public_id)" in sql
