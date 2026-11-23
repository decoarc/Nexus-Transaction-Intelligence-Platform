"""Sincronização de uma tabela: trava, extração com margem de atraso, staging, MERGE e estado.

A marca só é gravada depois do MERGE. Uma falha antes disso faz a próxima execução reler o
mesmo intervalo, e o MERGE absorve a repetição (design da Fase 5, "Fluxo de uma execução").
"""

import logging
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, Engine, literal, select, text, tuple_

from nexus.db.schema import metadata
from nexus.sync.catalog import Kind, SyncTable
from nexus.sync.extract import Batch, extract
from nexus.sync.state import (
    Snapshot,
    SyncState,
    Watermark,
    claim_state,
    read_state,
    write_state,
)
from nexus.sync.warehouse import MergeStats, Warehouse

log = logging.getLogger("nexus.sync")


class SyncBusyError(Exception):
    """Outra sincronização da mesma tabela segura a trava (transitório na fila)."""


class UnsafeLagError(ValueError):
    """Margem zero só vale com o banco parado (`quiet_db`)."""


class SyncTargetNotEmptyError(Exception):
    """O MySQL não tem marca da tabela, mas o destino tem linhas (permanente na fila).

    Acontece depois de `nexus seed --reset`: o `sync_state` foi truncado e os ids recomeçam
    em 1. Um MERGE de append-only acharia os ids antigos e não faria nada, deixando no destino
    o conteúdo do dataset anterior.
    """


@dataclass(frozen=True)
class SyncResult:
    """Resultado de uma execução.

    `resume_at` diz quando vale rodar de novo, no relógio do MySQL (`NOW(6)`, UTC sem fuso):
    - `None`: terminou, sem linha restante ao alcance;
    - o `now` da execução: parou no `max_rows` e a marca avançou, pode seguir já;
    - `pending.at + lag`: parou no `max_rows` mas a marca não pôde avançar (append-only sem
      instantâneo maduro). Repetir antes disso só relê e refaz o MERGE das mesmas linhas.
    """

    table: str
    rows: int  # linhas extraídas nesta execução
    merge: MergeStats | None  # None quando não houve linha
    watermark: Watermark  # marca gravada
    resume_at: datetime | None
    seconds: float

    @property
    def has_more(self) -> bool:
        """Parou no max_rows com linhas restantes."""
        return self.resume_at is not None


@dataclass(frozen=True)
class _Plan:
    batches: list[Batch]
    watermark: Watermark
    pending: Snapshot | None
    resume_at: datetime | None


def lock_name(spec: SyncTable) -> str:
    return f"nexus_sync:{spec.name}"


def _append_plan(
    conn: Connection,
    spec: SyncTable,
    state: SyncState,
    now: datetime,
    lag: timedelta,
    *,
    batch_size: int,
    max_rows: int | None,
    out_dir: Path,
) -> _Plan:
    table = metadata.tables[spec.name]
    visible_max = int(
        conn.execute(text(f"SELECT COALESCE(MAX(id), 0) FROM `{spec.name}`")).scalar_one()
    )
    # Hora do instantâneo lida depois do MAX(id): todo id <= visible_max foi alocado antes dela.
    # O `now` do início segue valendo para decidir se o pendente amadureceu e para o resume_at.
    snapshot_at: datetime = conn.execute(text("SELECT NOW(6)")).scalar_one()
    old = state.watermark.id
    pending = state.pending
    ripe = pending if pending is not None and pending.at <= now - lag else None
    if lag == timedelta(0):
        ripe = Snapshot(visible_max, snapshot_at)  # banco parado: o instantâneo já está maduro
    batches = extract(
        conn,
        spec,
        after=state.watermark,
        until_id=visible_max,
        cutoff=None,
        batch_size=batch_size,
        max_rows=max_rows,
        out_dir=out_dir,
    )
    last_read = batches[-1].last.id if batches else old
    if ripe is not None:
        new_wm = min(ripe.max_id, max(last_read, old))
        pending = None if new_wm == ripe.max_id else ripe  # ainda falta ler até ripe.max_id
    else:
        new_wm = old  # um pending ainda não maduro é mantido; nunca é trocado por um mais novo
    if pending is None:
        pending = Snapshot(visible_max, snapshot_at) if visible_max > new_wm else None
    resume_at: datetime | None = None
    if _limited(batches, max_rows) and _exists(
        conn, spec, table.c.id > last_read, table.c.id <= visible_max
    ):
        # Se a marca não andou, só adianta voltar quando o instantâneo amadurecer.
        resume_at = now if new_wm > old or pending is None else pending.at + lag
    return _Plan(batches, Watermark(None, new_wm), pending, resume_at)


def _mutable_plan(
    conn: Connection,
    spec: SyncTable,
    state: SyncState,
    now: datetime,
    lag: timedelta,
    *,
    batch_size: int,
    max_rows: int | None,
    out_dir: Path,
) -> _Plan:
    cutoff = now - lag
    batches = extract(
        conn,
        spec,
        after=state.watermark,
        until_id=None,
        cutoff=cutoff,
        batch_size=batch_size,
        max_rows=max_rows,
        out_dir=out_dir,
    )
    new_wm = batches[-1].last if batches else state.watermark
    resume_at: datetime | None = None
    if _limited(batches, max_rows):
        table = metadata.tables[spec.name]
        cols = [table.c[c] for c in spec.watermark]
        values: list[Any] = [new_wm.updated_at, new_wm.id, new_wm.id2][: len(cols)]
        if _exists(conn, spec, tuple_(*cols) > tuple_(*values), table.c.updated_at <= cutoff):
            resume_at = now  # a mutável sempre avança quando lê linhas
    return _Plan(batches, new_wm, None, resume_at)


def _limited(batches: list[Batch], max_rows: int | None) -> bool:
    return max_rows is not None and sum(b.rows for b in batches) >= max_rows


def _exists(conn: Connection, spec: SyncTable, *conditions: Any) -> bool:
    """Há linha além do que foi lido? (só quando a execução parou no max_rows)"""
    stmt = select(literal(1)).select_from(metadata.tables[spec.name]).where(*conditions).limit(1)
    return conn.execute(stmt).first() is not None


def _wm_log(wm: Watermark) -> dict[str, Any]:
    return {
        "updated_at": wm.updated_at.isoformat() if wm.updated_at else None,
        "id": wm.id,
        "id2": wm.id2,
    }


def sync_table(
    engine: Engine,
    warehouse: Warehouse,
    spec: SyncTable,
    *,
    lag: timedelta = timedelta(minutes=5),
    quiet_db: bool = False,
    batch_size: int = 100_000,
    max_rows: int | None = None,
    work_dir: Path | None = None,
) -> SyncResult:
    """Sincroniza uma tabela do MySQL com o destino e grava a nova marca depois do MERGE."""
    if lag < timedelta(0):
        raise UnsafeLagError(f"margem negativa: {lag}")
    if lag == timedelta(0) and not quiet_db:
        raise UnsafeLagError("lag 0 só com quiet_db: sem margem, commits fora de ordem se perdem")
    started = time.monotonic()
    name = lock_name(spec)
    with engine.connect() as lock_conn:
        got = lock_conn.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": name}).scalar()
        if got != 1:
            raise SyncBusyError(f"trava ocupada: {name}")
        try:
            with tempfile.TemporaryDirectory(prefix=f"sync-{spec.name}-", dir=work_dir) as tmp:
                return _run(engine, warehouse, spec, lag, batch_size, max_rows, Path(tmp), started)
        finally:
            _release(lock_conn, name, spec)


def _release(lock_conn: Connection, name: str, spec: SyncTable) -> None:
    """Solta a trava sem mascarar o erro da execução nem derrubar uma execução que deu certo.

    Se a conexão da trava caiu, o MySQL já soltou a trava; se não, invalidar a conexão a fecha
    e solta a trava, em vez de devolvê-la ao pool ainda segurando.
    """
    try:
        lock_conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": name})
    except Exception:
        log.warning(
            "sync_release_lock_failed", extra={"table": spec.name, "lock": name}, exc_info=True
        )
        lock_conn.invalidate()


def _check_target(engine: Engine, warehouse: Warehouse, spec: SyncTable) -> None:
    """Sem marca no MySQL, o destino tem de estar vazio; depois grava a marca zerada."""
    with engine.connect() as conn:
        stored = read_state(conn, spec.name).stored
    if stored:
        return
    if not warehouse.is_empty(spec):
        raise SyncTargetNotEmptyError(
            f"o destino de {spec.name} tem linhas, mas o MySQL não tem marca dessa tabela "
            "(banco recarregado com `nexus seed --reset`?); rode `nexus sync init --recreate` "
            "para recriar o destino antes de sincronizar"
        )
    with engine.begin() as conn:
        claim_state(conn, spec.name)


def _run(
    engine: Engine,
    warehouse: Warehouse,
    spec: SyncTable,
    lag: timedelta,
    batch_size: int,
    max_rows: int | None,
    out_dir: Path,
    started: float,
) -> SyncResult:
    _check_target(engine, warehouse, spec)
    with engine.connect() as conn:
        now: datetime = conn.execute(text("SELECT NOW(6)")).scalar_one()
        state = read_state(conn, spec.name)
        plan_for = _append_plan if spec.kind is Kind.APPEND else _mutable_plan
        plan = plan_for(
            conn, spec, state, now, lag, batch_size=batch_size, max_rows=max_rows, out_dir=out_dir
        )
    rows = sum(b.rows for b in plan.batches)
    stats: MergeStats | None = None
    staging: str | None = None
    if plan.batches:
        run_id = uuid4().hex[:12]
        staging = warehouse.load_staging(spec, run_id, [b.path for b in plan.batches])
        stats = warehouse.merge(spec, staging)
    with engine.begin() as conn:
        write_state(
            conn, spec.name, watermark=plan.watermark, pending=plan.pending, rows=rows, now=now
        )
    if staging is not None:
        try:
            warehouse.drop_staging(staging)
        except Exception:
            log.warning(
                "sync_drop_staging_failed",
                extra={"table": spec.name, "staging": staging},
                exc_info=True,
            )
    seconds = time.monotonic() - started
    result = SyncResult(spec.name, rows, stats, plan.watermark, plan.resume_at, seconds)
    log.info(
        "sync_table",
        extra={
            "table": spec.name,
            "rows": rows,
            "batches": len(plan.batches),
            "inserted": stats.inserted if stats else 0,
            "updated": stats.updated if stats else 0,
            "bytes_processed": stats.bytes_processed if stats else 0,
            "bytes_billed": stats.bytes_billed if stats else 0,
            "seconds": round(seconds, 3),
            "watermark": _wm_log(plan.watermark),
            "has_more": result.has_more,
            "resume_at": plan.resume_at.isoformat() if plan.resume_at else None,
        },
    )
    return result
