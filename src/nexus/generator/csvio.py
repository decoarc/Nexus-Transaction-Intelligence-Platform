"""Codificação CSV do dataset, pensada para o LOAD DATA LOCAL INFILE do MySQL.

O arquivo usa ESCAPED BY '\\': por isso toda barra invertida em texto é dobrada e o NULL é o
`\\N` sem aspas. `decode_value` é o inverso exato de `encode_value`, dado o tipo da coluna.
"""

import csv
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Column, Table
from sqlalchemy import types as sqltypes
from sqlalchemy.dialects import mysql

NULL: Final = "\\N"


def encode_value(value: object) -> str:
    if value is None:
        return NULL
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="microseconds")
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return value.replace("\\", "\\\\")
    raise TypeError(f"tipo sem codificação CSV: {type(value).__name__}")


def _is_binary(column: Column[Any]) -> bool:
    return isinstance(column.type, mysql.BINARY | sqltypes._Binary)


def decode_value(raw: str, column: Column[Any]) -> object:
    if raw == NULL:
        return None
    if _is_binary(column):
        return bytes.fromhex(raw)
    if isinstance(column.type, sqltypes.Integer):
        return int(raw)
    if isinstance(column.type, sqltypes.DateTime):
        return datetime.fromisoformat(raw)
    return raw.replace("\\\\", "\\")


def write_csv(path: Path, columns: Sequence[str], rows: Iterable[Any]) -> int:
    count = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([encode_value(getattr(row, name)) for name in columns])
            count += 1
    return count


def iter_csv_batches(path: Path, table: Table, batch_size: int) -> Iterator[list[dict[str, Any]]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        cols = [table.c[name] for name in header]
        batch: list[dict[str, Any]] = []
        for record in reader:
            batch.append(
                {
                    name: decode_value(raw, col)
                    for name, raw, col in zip(header, record, cols, strict=True)
                }
            )
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch


def load_data_sql(table: Table, columns: Sequence[str], path: Path) -> str:
    targets: list[str] = []
    sets: list[str] = []
    for name in columns:
        if _is_binary(table.c[name]):
            targets.append(f"@{name}")
            sets.append(f"`{name}` = UNHEX(@{name})")
        else:
            targets.append(f"`{name}`")
    # LOAD DATA não aceita placeholder para o caminho: vai como literal, com aspas escapadas.
    literal = path.as_posix().replace("'", "''")
    sql = (
        f"LOAD DATA LOCAL INFILE '{literal}' INTO TABLE `{table.name}` CHARACTER SET utf8mb4 "
        "FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"' ESCAPED BY '\\\\' "
        "LINES TERMINATED BY '\\n' IGNORE 1 LINES "
        f"({', '.join(targets)})"
    )
    if sets:
        sql += f" SET {', '.join(sets)}"
    return sql
