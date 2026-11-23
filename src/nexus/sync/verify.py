"""Verificação por contagem e checksum entre o MySQL e o warehouse."""

from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text
from sqlalchemy.dialects import mysql

from nexus.db.schema import metadata
from nexus.sync.catalog import Kind, SyncTable
from nexus.sync.state import Watermark, read_state
from nexus.sync.warehouse import Checksum, Warehouse, upto_values

_EMPTY = Checksum(0, 0, 0, 0)


@dataclass(frozen=True)
class VerifyResult:
    table: str
    mysql: Checksum
    warehouse: Checksum

    @property
    def ok(self) -> bool:
        return self.mysql == self.warehouse


def _total(columns: tuple[str, ...]) -> str:
    """Soma das colunas da linha; NULL conta como 0."""
    return " + ".join(f"IFNULL(`{c}`, 0)" for c in columns)


def _content(spec: SyncTable) -> str:
    """Termo de conteúdo; DATETIME vira microssegundos desde a época, como `UNIX_MICROS`."""
    table = metadata.tables[spec.name]
    return " + ".join(
        f"IFNULL(TIMESTAMPDIFF(MICROSECOND, '1970-01-01 00:00:00', `{c}`), 0)"
        if isinstance(table.c[c].type, mysql.DATETIME)
        else f"IFNULL(`{c}`, 0)"
        for c in spec.content
    )


def mysql_checksum(conn: Connection, spec: SyncTable, upto: Watermark) -> Checksum:
    """Mesmo filtro de marca do `Warehouse.checksum`: tupla da marca <= upto."""
    money = _total(spec.money) if spec.money else "0"
    values = upto_values(spec, upto)
    cols = ", ".join(f"`{c}`" for c in spec.watermark)
    params = {f"v{i}": v for i, v in enumerate(values)}
    marks = ", ".join(f":v{i}" for i in range(len(values)))
    left = f"({cols})" if len(values) > 1 else cols
    right = f"({marks})" if len(values) > 1 else marks
    sql = (
        f"SELECT COUNT(*), SUM({_total(spec.key)}), SUM({money}), SUM({_content(spec)}) "
        f"FROM `{spec.name}` WHERE {left} <= {right}"
    )
    n, key_sum, money_sum, content_sum = conn.execute(text(sql), params).one()
    return Checksum(int(n), int(key_sum or 0), int(money_sum or 0), int(content_sum or 0))


def verify_table(engine: Engine, warehouse: Warehouse, spec: SyncTable) -> VerifyResult:
    with engine.connect() as conn:
        upto = read_state(conn, spec.name).watermark
        if spec.kind is Kind.MUTABLE and upto.updated_at is None:
            return VerifyResult(spec.name, _EMPTY, _EMPTY)  # nunca sincronizada
        mysql = mysql_checksum(conn, spec, upto)
    return VerifyResult(spec.name, mysql, warehouse.checksum(spec, upto))
