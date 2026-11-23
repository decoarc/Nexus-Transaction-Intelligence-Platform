"""Núcleo dos benchmarks: medição, EXPLAIN ANALYZE, ambiente, marca do perfil e relatórios."""

import math
import os
import platform
import re
import statistics
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, event, text

from nexus.db.engine import make_engine
from nexus.db.schema import metadata
from nexus.generator.config import GeneratorConfig, config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset

# ---------------------------------------------------------------- medição


@dataclass(frozen=True)
class Timing:
    """Tempos em segundos."""

    median: float
    p95: float
    min: float
    max: float
    runs: int


def measure(
    fn: Callable[[], object],
    *,
    repeat: int = 5,
    warmup: int = 1,
    setup: Callable[[], object] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> Timing:
    """Roda `fn` `warmup + repeat` vezes; `setup` (fora do tempo) precede cada chamada."""
    samples: list[float] = []
    for i in range(warmup + repeat):
        if setup is not None:
            setup()
        start = clock()
        fn()
        elapsed = clock() - start
        if i >= warmup:
            samples.append(elapsed)
    ordered = sorted(samples)
    p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    return Timing(statistics.median(ordered), p95, ordered[0], ordered[-1], len(ordered))


def timing_cells(t: Timing) -> list[str]:
    """[mediana, p95, mín, máx, execuções] em ms, com 1 casa."""

    def ms(v: float) -> str:
        return f"{v * 1000:.1f}"

    if t.runs == 1:
        return [ms(t.median), "—", "—", "—", "1"]
    return [ms(t.median), ms(t.p95), ms(t.min), ms(t.max), str(t.runs)]


def markdown_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- EXPLAIN ANALYZE


def capture_statements(
    conn: Connection, fn: Callable[[Connection], object]
) -> list[tuple[str, Any]]:
    """Statements e parâmetros do driver que `fn` executou em `conn`."""
    captured: list[tuple[str, Any]] = []

    def listener(_conn: Connection, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        captured.append((statement, parameters))

    event.listen(conn, "before_cursor_execute", listener)
    try:
        fn(conn)
    finally:
        event.remove(conn, "before_cursor_execute", listener)
    return captured


def main_statement(captured: Sequence[tuple[str, Any]]) -> tuple[str, Any]:
    """O statement mais longo: nas consultas da API, é a consulta principal."""
    return max(captured, key=lambda item: len(item[0]))


def explain_analyze(
    conn: Connection, statement: str, parameters: Any = None, max_lines: int = 40
) -> str:
    rows = conn.exec_driver_sql("EXPLAIN ANALYZE " + statement, parameters).all()
    lines = "\n".join(str(row[0]) for row in rows).splitlines()
    if len(lines) > max_lines:
        lines = [*lines[:max_lines], f"... ({len(lines) - max_lines} linhas omitidas)"]
    return "\n".join(lines)


# ---------------------------------------------------------------- ambiente


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return out.stdout.strip() or "desconhecido"
    except (OSError, subprocess.SubprocessError):
        return "desconhecido"


def environment(conn: Connection) -> dict[str, str]:
    def count(table: str) -> str:
        return str(conn.scalar(text(f"SELECT COUNT(*) FROM `{table}`")))

    pool = int(conn.scalar(text("SELECT @@innodb_buffer_pool_size")) or 0)
    return {
        "mysql": str(conn.scalar(text("SELECT VERSION()"))),
        "buffer_pool": f"{pool / 1024**3:.2f} GiB",
        "transfers": count("transfers"),
        "ledger_entries": count("ledger_entries"),
        "accounts": count("accounts"),
        "host": f"{platform.platform()} {platform.processor()}".strip(),
        "cpus": str(os.cpu_count() or "?"),
        "ram": os.environ.get("NEXUS_BENCH_HOST_RAM_GB", "não informada"),
        "commit": _git_commit(),
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
    }


def environment_markdown(env: Mapping[str, str], buffer_pool_note: str) -> str:
    rows = [
        ["MySQL", env["mysql"]],
        ["Buffer pool", f"{env['buffer_pool']} ({buffer_pool_note})"],
        ["transfers", env["transfers"]],
        ["ledger_entries", env["ledger_entries"]],
        ["accounts", env["accounts"]],
        ["Host", env["host"]],
        ["CPUs", env["cpus"]],
        ["RAM (GB)", env["ram"]],
        ["Commit", env["commit"]],
        ["Data", env["date"]],
    ]
    return markdown_table(["Item", "Valor"], rows)


_RESIZE_FAILED = 7  # códigos a partir daqui são estados terminais de falha


def _status_text(conn: Connection, name: str) -> str:
    row = conn.execute(text(f"SHOW STATUS LIKE '{name}'")).first()
    return "" if row is None else str(row[1])


def _status_value(conn: Connection, name: str) -> int:
    value = _status_text(conn, name)
    return int(value) if value.isdigit() else 0


def set_buffer_pool(admin_url: str | None, size_bytes: int = 4 * 1024**3) -> str:
    """Ajusta o buffer pool (precisa de admin) e devolve a nota para o relatório."""
    if admin_url is None:
        return "mantido no valor atual do servidor (sem --admin-url)"
    engine = make_engine(admin_url)
    try:
        with engine.connect() as conn:
            conn.execute(text(f"SET GLOBAL innodb_buffer_pool_size = {int(size_bytes)}"))
            deadline = time.monotonic() + 120
            idle_polls = 0
            while time.monotonic() < deadline:
                code = _status_value(conn, "Innodb_buffer_pool_resize_status_code")
                actual = int(conn.scalar(text("SELECT @@innodb_buffer_pool_size")) or 0)
                if code >= _RESIZE_FAILED:
                    break
                # O SET GLOBAL pode voltar antes de o redimensionamento começar: código 0 só
                # vale como "terminou" quando o tamanho bate ou se mantém ocioso por 3 leituras
                # (o MySQL arredonda o pedido a múltiplos do chunk, então pode nunca bater).
                idle_polls = idle_polls + 1 if code == 0 else 0
                if code == 0 and (actual == size_bytes or idle_polls >= 3):
                    break
                time.sleep(0.5)
            actual = int(conn.scalar(text("SELECT @@innodb_buffer_pool_size")) or 0)
            status = _status_text(conn, "Innodb_buffer_pool_resize_status")
    finally:
        engine.dispose()
    if actual == size_bytes:
        return f"ajustado para {actual} bytes ({actual / 1024**3:.2f} GiB)"
    return f"pedido {size_bytes} bytes, ficou em {actual} bytes ({actual / 1024**3:.2f} GiB)" + (
        f"; status do redimensionamento: {status}" if status else ""
    )


# ---------------------------------------------------------------- perfil carregado


@dataclass(frozen=True)
class BenchContext:
    engine: Engine
    profile: str
    seed: int
    pepper: str
    repeat: int
    quick: bool
    cache_dir: Path

    @property
    def cfg(self) -> GeneratorConfig:
        return config_for(self.profile, self.seed, self.pepper)


@dataclass(frozen=True)
class BenchMark:
    profile: str
    seed: int
    transfers: int
    dirty: bool


_CREATE_STATE = """
CREATE TABLE IF NOT EXISTS bench_state (
    id TINYINT PRIMARY KEY,
    profile VARCHAR(32) NOT NULL,
    seed BIGINT NOT NULL,
    transfers BIGINT NOT NULL,
    dirty TINYINT NOT NULL
)
"""


def read_bench_state(conn: Connection) -> BenchMark | None:
    conn.execute(text(_CREATE_STATE))
    row = conn.execute(
        text("SELECT profile, seed, transfers, dirty FROM bench_state WHERE id = 1")
    ).first()
    if row is None:
        return None
    return BenchMark(str(row[0]), int(row[1]), int(row[2]), bool(row[3]))


def write_bench_state(conn: Connection, profile: str, seed: int) -> None:
    conn.execute(text(_CREATE_STATE))
    conn.execute(
        text(
            "REPLACE INTO bench_state (id, profile, seed, transfers, dirty) "
            "SELECT 1, :profile, :seed, COUNT(*), 0 FROM transfers"
        ),
        {"profile": profile, "seed": seed},
    )


def mark_dirty(engine: Engine) -> None:
    """Os benchmarks que alteram dados chamam isto antes de mexer."""
    with engine.begin() as conn:
        conn.execute(text(_CREATE_STATE))
        conn.execute(
            text(
                "INSERT INTO bench_state (id, profile, seed, transfers, dirty) "
                "VALUES (1, '', 0, 0, 1) ON DUPLICATE KEY UPDATE dirty = 1"
            )
        )


def _has_data(conn: Connection) -> bool:
    return any(
        conn.scalar(text(f"SELECT EXISTS (SELECT 1 FROM `{t.name}`)"))
        for t in metadata.sorted_tables
    )


def ensure_profile(ctx: BenchContext, *, reset: bool) -> bool:
    """Garante o perfil carregado. Devolve True se recarregou, False se reaproveitou."""
    with ctx.engine.begin() as conn:
        state = read_bench_state(conn)
        current = int(conn.scalar(text("SELECT COUNT(*) FROM transfers")) or 0)
        if (
            state is not None
            and state.profile == ctx.profile
            and state.seed == ctx.seed
            and not state.dirty
            and state.transfers == current
        ):
            return False
        if not reset and _has_data(conn):
            raise DatabaseNotEmptyError(
                "o banco tem dados que não são deste perfil/seed (ou foram alterados); "
                "use --reset para recarregar"
            )
    load_dataset(ctx.engine, ctx.cfg, reset=True, strategy="load-data")
    with ctx.engine.begin() as conn:
        write_bench_state(conn, ctx.profile, ctx.seed)
    return True


# ---------------------------------------------------------------- relatório


def write_profile_section(path: Path, title: str, profile: str, body: str) -> None:
    """Substitui (ou acrescenta) a seção do perfil, entre marcadores."""
    start, end = f"<!-- profile:{profile} -->", f"<!-- /profile:{profile} -->"
    block = f"{start}\n{body.rstrip()}\n{end}"
    content = path.read_text(encoding="utf-8") if path.exists() else f"# Benchmark — {title}\n"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(content):
        content = pattern.sub(lambda _: block, content)
    else:
        content = content.rstrip("\n") + "\n\n" + block + "\n"
    path.write_text(content, encoding="utf-8")
