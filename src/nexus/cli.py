from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.invariants import check_ledger
from nexus.generator.config import config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
from nexus.risk.report import build_report

app = typer.Typer(help="Nexus — Transaction Intelligence Platform", no_args_is_help=True)


class Profile(StrEnum):
    tiny = "tiny"
    small = "small"
    medium = "medium"
    large = "large"


@app.callback()
def main() -> None:
    """Comandos do Nexus."""


@app.command()
def seed(
    profile: Annotated[Profile, typer.Option(help="Volume de dados")] = Profile.small,
    seed: Annotated[int, typer.Option(help="Seed do gerador")] = 42,
    reset: Annotated[bool, typer.Option(help="Esvazia o banco antes de carregar")] = False,
) -> None:
    """Gera dados sintéticos com cenários de fraude e carrega no MySQL."""
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        cfg = config_for(profile.value, seed=seed, pepper=settings.pii_pepper.get_secret_value())
        report = load_dataset(engine, cfg, reset=reset)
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
        with engine.connect() as conn:
            default = data_period(conn)
        period = Period(
            default.start if start is None else _utc_naive(start),
            default.end if end is None else _utc_naive(end),
        )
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
