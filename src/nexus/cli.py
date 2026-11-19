from enum import StrEnum
from typing import Annotated

import typer

from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.invariants import check_ledger
from nexus.generator.config import config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset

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
