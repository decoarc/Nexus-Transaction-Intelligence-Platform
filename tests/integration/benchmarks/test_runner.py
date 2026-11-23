from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from benchmarks import runner
from benchmarks.core import BenchContext, read_bench_state
from benchmarks.runner import BenchSpec, run_benchmarks
from nexus.cli import app
from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _drop_bench_state(mysql_url: str) -> Iterator[None]:
    """Os testes de CLI criam bench_state sem a fixture bench_ctx; não pode sobrar tabela."""
    yield
    engine = make_engine(mysql_url)
    try:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS bench_state"))
    finally:
        engine.dispose()


def test_run_benchmarks_writes_section_and_marks_dirty(
    bench_ctx: BenchContext, tmp_path: Path
) -> None:
    fake = {"fake": BenchSpec("fake", "Falso", lambda ctx: "corpo-falso", dirties=True)}
    [path] = run_benchmarks(
        ["fake"], bench_ctx, output_dir=tmp_path, reset=False, admin_url=None, registry=fake
    )
    text = path.read_text(encoding="utf-8")
    assert path.name == "bench-fake.md"
    assert "<!-- profile:tiny -->" in text
    assert "corpo-falso" in text
    assert "buffer pool" in text.lower()
    with bench_ctx.engine.connect() as c:
        state = read_bench_state(c)
    assert state is not None
    assert state.dirty is True


def test_run_benchmarks_marks_dirty_even_if_spec_raises(
    bench_ctx: BenchContext, tmp_path: Path
) -> None:
    def boom(ctx: BenchContext) -> str:
        raise RuntimeError("falhou no meio")

    fake = {"fake": BenchSpec("fake", "Falso", boom, dirties=True)}
    with pytest.raises(RuntimeError, match="falhou no meio"):
        run_benchmarks(
            ["fake"], bench_ctx, output_dir=tmp_path, reset=False, admin_url=None, registry=fake
        )
    with bench_ctx.engine.connect() as c:
        state = read_bench_state(c)
    assert state is not None
    assert state.dirty is True


def test_run_benchmarks_header_after_run_when_spec_loads_its_own_data(
    bench_ctx: BenchContext, tmp_path: Path
) -> None:
    """Um benchmark sem perfil (o de carga) deixa o banco carregado: o cabeçalho é lido depois."""

    def wipe(ctx: BenchContext) -> str:
        with ctx.engine.begin() as c:
            c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            c.execute(text("DELETE FROM ledger_entries"))
            c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        return "corpo"

    fake = {"fake": BenchSpec("fake", "Falso", wipe, needs_profile=False)}
    [path] = run_benchmarks(
        ["fake"], bench_ctx, output_dir=tmp_path, reset=False, admin_url=None, registry=fake
    )
    assert "| ledger_entries | 0 |" in path.read_text(encoding="utf-8")


def test_run_benchmarks_all_skips_unregistered(bench_ctx: BenchContext, tmp_path: Path) -> None:
    fake = {"index": BenchSpec("index", "Falso", lambda ctx: "x")}
    paths = run_benchmarks(
        ["all"], bench_ctx, output_dir=tmp_path, reset=False, admin_url=None, registry=fake
    )
    assert [p.name for p in paths] == ["bench-index.md"]


def _invoke(mysql_url: str, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> tuple[int, str]:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["bench", *args])
    finally:
        get_settings.cache_clear()
    return result.exit_code, result.output


def test_cli_bench_unknown_name_exits_1(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code, output = _invoke(
        mysql_url, monkeypatch, ["nao-existe", "--profile", "tiny", "--output", str(tmp_path)]
    )
    assert code == 1
    assert "desconhecido" in output
    assert "Traceback" not in output


def test_cli_bench_refuses_foreign_data(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = config_for("tiny", seed=1, pepper="pepper-de-teste-0123456789")
    load_dataset(clean_db, cfg, reset=False)
    fake = {"fake": BenchSpec("fake", "Falso", lambda ctx: "corpo")}
    monkeypatch.setattr(runner, "REGISTRY", fake)
    code, output = _invoke(
        mysql_url,
        monkeypatch,
        ["fake", "--profile", "tiny", "--seed", "7", "--output", str(tmp_path)],
    )
    assert code == 1
    assert "--reset" in output
    assert not list(tmp_path.iterdir())
