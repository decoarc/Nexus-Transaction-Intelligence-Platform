import signal
import sys
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import Engine, func, select

from nexus.api.logging import configure_logging
from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.invariants import check_ledger
from nexus.db.schema import analysis_jobs
from nexus.generator.config import config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset
from nexus.jobs.handlers import HANDLERS, PURGE_IDEMPOTENCY_KEYS, enqueue_detection
from nexus.jobs.queue import enqueue, utc_now
from nexus.jobs.worker import Worker, install_signal_handlers
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
from nexus.risk.report import build_report

app = typer.Typer(help="Nexus — Transaction Intelligence Platform", no_args_is_help=True)
jobs_app = typer.Typer(help="Fila de jobs em analysis_jobs.", no_args_is_help=True)
enqueue_app = typer.Typer(help="Cria jobs na fila.", no_args_is_help=True)
jobs_app.add_typer(enqueue_app, name="enqueue")
app.add_typer(jobs_app, name="jobs")


class Profile(StrEnum):
    tiny = "tiny"
    small = "small"
    medium = "medium"
    large = "large"


class Strategy(StrEnum):
    executemany = "executemany"
    load_data = "load-data"


@app.callback()
def main() -> None:
    """Comandos do Nexus."""


@app.command()
def seed(
    profile: Annotated[Profile, typer.Option(help="Volume de dados")] = Profile.small,
    seed: Annotated[int, typer.Option(help="Seed do gerador")] = 42,
    reset: Annotated[bool, typer.Option(help="Esvazia o banco antes de carregar")] = False,
    strategy: Annotated[
        Strategy, typer.Option(help="Como carregar: executemany ou LOAD DATA LOCAL INFILE")
    ] = Strategy.executemany,
) -> None:
    """Gera dados sintéticos com cenários de fraude e carrega no MySQL."""
    settings = get_settings()
    engine = make_engine(settings.database_url, local_infile=strategy is Strategy.load_data)
    try:
        cfg = config_for(profile.value, seed=seed, pepper=settings.pii_pepper.get_secret_value())
        report = load_dataset(engine, cfg, reset=reset, strategy=strategy.value)
    except (DatabaseNotEmptyError, ValueError) as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc

    for table, n in report.counts.items():
        typer.echo(f"{table:<28}{n:>12,}")
    typer.echo(f"{'tempo':<28}{report.seconds:>11.1f}s")

    with engine.connect() as conn:
        violations = check_ledger(conn)
    engine.dispose()
    if violations:
        for v in violations:
            typer.echo(f"invariante violado: {v}", err=True)
        raise typer.Exit(1)
    typer.echo("ledger consistente")


def _utc_naive(value: str) -> datetime:
    """Data ISO 8601; sem fuso é tratada como UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


def _period(engine: Engine, start: str | None, end: str | None) -> Period:
    """Período pedido; o que faltar vem do período dos dados."""
    with engine.connect() as conn:
        default = data_period(conn)
    return Period(
        default.start if start is None else _utc_naive(start),
        default.end if end is None else _utc_naive(end),
    )


StartOpt = Annotated[str | None, typer.Option("--from", help="Início (ISO 8601, UTC se sem fuso)")]
EndOpt = Annotated[str | None, typer.Option("--to", help="Fim exclusivo (ISO 8601)")]
RuleOpt = Annotated[list[str] | None, typer.Option("--rule", help="Só esta regra (repetível)")]


@app.command()
def detect(
    start: Annotated[
        str | None, typer.Option("--from", help="Início (ISO 8601, UTC se sem fuso)")
    ] = None,
    end: Annotated[str | None, typer.Option("--to", help="Fim exclusivo (ISO 8601)")] = None,
    rule: Annotated[
        list[str] | None, typer.Option("--rule", help="Roda só esta regra (repetível)")
    ] = None,
) -> None:
    """Roda as regras de risco sobre um período e grava os alertas novos."""
    engine = make_engine(get_settings().database_url)
    try:
        period = _period(engine, start, end)
        report = run_detection(engine, period, codes=rule)
    except ValueError as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc
    finally:
        engine.dispose()

    typer.echo(f"período {period.start.isoformat()} até {period.end.isoformat()}")
    for code, n in report.new_alerts.items():
        typer.echo(f"{code:<28}{n:>8,} alertas novos")
    typer.echo(f"{'tempo':<28}{report.seconds:>9.1f}s")


@app.command()
def report(
    output: Annotated[Path, typer.Option(help="Arquivo markdown de saída")] = Path(
        "docs/results/precision-recall.md"
    ),
) -> None:
    """Gera o relatório de precisão e recall a partir do banco carregado (não apaga nada)."""
    engine = make_engine(get_settings().database_url)
    try:
        text = build_report(engine)
    finally:
        engine.dispose()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8", newline="\n")
    typer.echo(f"relatório escrito em {output}")


@enqueue_app.command("detect")
def enqueue_detect(start: StartOpt = None, end: EndOpt = None, rule: RuleOpt = None) -> None:
    """Cria jobs de detecção: um por regra de transferência e dia, um por regra de
    compartilhamento no período inteiro."""
    engine = make_engine(get_settings().database_url)
    try:
        period = _period(engine, start, end)
        created = enqueue_detection(engine, period, rule, now=utc_now())
    except ValueError as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc
    finally:
        engine.dispose()
    if period.is_empty:
        typer.echo("sem transferências no período: nenhum job criado")
        return
    typer.echo(f"período {period.start.isoformat()} até {period.end.isoformat()}")
    typer.echo(f"{created} jobs criados")


@enqueue_app.command("purge-idempotency")
def enqueue_purge() -> None:
    """Cria um job que apaga as chaves de idempotência vencidas."""
    engine = make_engine(get_settings().database_url)
    try:
        with engine.begin() as conn:
            job_id = enqueue(conn, PURGE_IDEMPOTENCY_KEYS, {}, run_after=utc_now())
    finally:
        engine.dispose()
    typer.echo(f"job {job_id} criado")


@jobs_app.command("status")
def jobs_status() -> None:
    """Quantos jobs há por tipo e status, e os últimos erros definitivos."""
    j = analysis_jobs
    engine = make_engine(get_settings().database_url)
    try:
        with engine.connect() as conn:
            counts = conn.execute(
                select(j.c.job_type, j.c.status, func.count())
                .group_by(j.c.job_type, j.c.status)
                .order_by(j.c.job_type, j.c.status)
            ).all()
            errors = conn.execute(
                select(j.c.id, j.c.job_type, j.c.status, j.c.last_error)
                .where(j.c.status.in_(["dead", "failed"]))
                .order_by(j.c.updated_at.desc(), j.c.id.desc())
                .limit(5)
            ).all()
    finally:
        engine.dispose()
    typer.echo(f"{'tipo':<26}{'status':<12}{'jobs':>8}")
    for job_type, status, n in counts:
        typer.echo(f"{job_type:<26}{status:<12}{n:>8,}")
    typer.echo(f"{'total':<38}{sum(n for _, _, n in counts):>8,}")
    if errors:
        typer.echo("")
        typer.echo("últimos erros definitivos:")
        for job_id, job_type, status, error in errors:
            typer.echo(f"  #{job_id} {job_type} {status}: {(error or '')[:120]}")


@app.command()
def worker(
    until_empty: Annotated[
        bool, typer.Option("--until-empty", help="Sai quando não houver job pronto nem rodando")
    ] = False,
    poll_interval: Annotated[
        float, typer.Option(help="Segundos entre consultas com a fila vazia", min=0)
    ] = 1.0,
    lock_timeout: Annotated[
        float, typer.Option(help="Segundos até um job running ser considerado órfão", min=1)
    ] = 600.0,
) -> None:
    """Processa a fila de jobs até receber SIGTERM/SIGINT (ou esvaziar, com --until-empty)."""
    configure_logging()
    engine = make_engine(get_settings().database_url)
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        w = Worker(
            engine,
            HANDLERS,
            poll_interval=poll_interval,
            lock_timeout=timedelta(seconds=lock_timeout),
        )
        install_signal_handlers(w)
        processed = w.run(until_empty=until_empty)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        engine.dispose()
    typer.echo(f"{processed} jobs processados")


@app.command()
def bench(
    name: Annotated[str, typer.Argument(help="Benchmark (load, index, ...) ou all")],
    profile: Annotated[Profile, typer.Option(help="Volume de dados")] = Profile.medium,
    seed: Annotated[int, typer.Option(help="Seed do gerador")] = 42,
    repeat: Annotated[int, typer.Option(help="Repetições medidas", min=1)] = 5,
    output: Annotated[Path, typer.Option(help="Diretório dos relatórios")] = Path("docs/results"),
    reset: Annotated[
        bool, typer.Option(help="Recarrega o perfil mesmo com dados no banco")
    ] = False,
    admin_url: Annotated[
        str | None, typer.Option(help="URL com privilégio de admin, para ajustar o buffer pool")
    ] = None,
    quick: Annotated[bool, typer.Option(help="Durações curtas (testes)")] = False,
) -> None:
    """Roda os benchmarks e grava docs/results/bench-<nome>.md (seção do perfil)."""
    # O entry point `nexus` não põe o diretório atual em sys.path (só `python -m`/`-c`);
    # benchmarks/ fica ao lado de src/ e não é instalado, então o adicionamos aqui.
    cwd = Path.cwd()
    if (cwd / "benchmarks" / "__init__.py").exists() and str(cwd) not in sys.path:
        sys.path.insert(0, str(cwd))
    try:
        from benchmarks import runner
        from benchmarks.core import BenchContext
    except ImportError as exc:
        if exc.name is None or not exc.name.startswith("benchmarks"):
            raise
        typer.echo(
            "erro: pacote benchmarks/ não encontrado: rode a partir do repositório com uv run",
            err=True,
        )
        raise typer.Exit(1) from exc

    if name != "all" and name not in runner.REGISTRY:
        known = ", ".join(["all", *runner.REGISTRY]) or "all"
        typer.echo(f"erro: benchmark desconhecido: {name} (disponíveis: {known})", err=True)
        raise typer.Exit(1)

    settings = get_settings()
    engine = make_engine(settings.database_url, local_infile=True, pool_size=40)
    ctx = BenchContext(
        engine=engine,
        profile=profile.value,
        seed=seed,
        pepper=settings.pii_pepper.get_secret_value(),
        repeat=repeat,
        quick=quick,
        cache_dir=Path(".bench-cache"),
    )
    try:
        paths = runner.run_benchmarks(
            [name], ctx, output_dir=output, reset=reset, admin_url=admin_url
        )
    except (DatabaseNotEmptyError, ValueError) as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc
    finally:
        engine.dispose()
    for path in paths:
        typer.echo(f"relatório escrito em {path}")
