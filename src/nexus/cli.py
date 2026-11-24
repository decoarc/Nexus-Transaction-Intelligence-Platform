import signal
import sys
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import Engine, func, select, text

from nexus.api.logging import configure_logging
from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.invariants import check_ledger
from nexus.db.schema import analysis_jobs
from nexus.generator.config import config_for
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset
from nexus.graph.bq import GraphBigQuery
from nexus.graph.compare import compare
from nexus.graph.ddl import init_graph
from nexus.graph.model import Engine as GraphEngine
from nexus.graph.model import QueryResult, Question
from nexus.graph.mysql import run_mysql
from nexus.graph.params import build_params
from nexus.graph.queries import load_query, render
from nexus.jobs.handlers import HANDLERS, PURGE_IDEMPOTENCY_KEYS, enqueue_detection, sync_jobs
from nexus.jobs.queue import enqueue, enqueue_many, utc_now
from nexus.jobs.worker import Worker, install_signal_handlers
from nexus.risk.detect import data_period, run_detection
from nexus.risk.model import Period
from nexus.risk.report import build_report
from nexus.sync.bigquery import MissingProjectError, make_bq_client, make_warehouse
from nexus.sync.catalog import TABLES, SyncTable
from nexus.sync.pipeline import (
    SyncBusyError,
    SyncTargetNotEmptyError,
    UnsafeLagError,
    sync_table,
)
from nexus.sync.state import Watermark, clear_state, read_state
from nexus.sync.verify import verify_table
from nexus.sync.warehouse import Checksum, Warehouse

app = typer.Typer(help="Nexus — Transaction Intelligence Platform", no_args_is_help=True)
jobs_app = typer.Typer(help="Fila de jobs em analysis_jobs.", no_args_is_help=True)
enqueue_app = typer.Typer(help="Cria jobs na fila.", no_args_is_help=True)
jobs_app.add_typer(enqueue_app, name="enqueue")
app.add_typer(jobs_app, name="jobs")
sync_app = typer.Typer(help="Sincroniza o MySQL com o BigQuery.", no_args_is_help=True)
app.add_typer(sync_app, name="sync")
graph_app = typer.Typer(help="Grafo de transações no BigQuery.", no_args_is_help=True)
app.add_typer(graph_app, name="graph")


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


TableOpt = Annotated[list[str] | None, typer.Option("--table", help="Só esta tabela (repetível)")]


def _selected(names: list[str] | None) -> list[SyncTable]:
    """Tabelas pedidas, na ordem do catálogo; desconhecida dá exit 1."""
    unknown = [n for n in names or [] if n not in TABLES]
    if unknown:
        typer.echo(f"erro: tabela não sincronizada: {', '.join(unknown)}", err=True)
        raise typer.Exit(1)
    return [t for t in TABLES.values() if not names or t.name in names]


@enqueue_app.command("sync")
def enqueue_sync(table: TableOpt = None) -> None:
    """Cria um job `sync` por tabela (todas, se nenhuma for indicada)."""
    specs = _selected(table)
    engine = make_engine(get_settings().database_url)
    try:
        with engine.begin() as conn:
            created = enqueue_many(conn, sync_jobs([t.name for t in specs]), run_after=utc_now())
    finally:
        engine.dispose()
    typer.echo(f"{created} jobs criados")


_LAG_UNITS = {"s": 1, "m": 60, "h": 3600}


def _parse_lag(value: str) -> timedelta:
    text_ = value.strip().lower()
    if text_ == "0":
        return timedelta(0)
    if len(text_) > 1 and text_[-1] in _LAG_UNITS and text_[:-1].isdecimal():
        return timedelta(seconds=int(text_[:-1]) * _LAG_UNITS[text_[-1]])
    raise typer.BadParameter(f"use 0, <n>s, <n>m ou <n>h (recebido: {value!r})", param_hint="--lag")


def _warehouse_or_exit() -> Warehouse:
    try:
        return make_warehouse(get_settings())
    except MissingProjectError as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc


def _mark(wm: Watermark) -> str:
    parts = [f"id={wm.id}"]
    if wm.id2:
        parts.append(f"id2={wm.id2}")
    if wm.updated_at is not None:
        parts.insert(0, wm.updated_at.isoformat())
    return " ".join(parts)


def _numbers(c: Checksum) -> str:
    return f"{c.count}/{c.key_sum}/{c.money_sum}/{c.content_sum}"


@sync_app.command("init")
def sync_init(
    table: TableOpt = None,
    recreate: Annotated[
        bool,
        typer.Option(
            "--recreate",
            help="Apaga e recria as tabelas de destino e zera a marca delas (após seed --reset)",
        ),
    ] = False,
) -> None:
    """Cria o dataset e as tabelas de destino, se faltarem (todas, se nenhuma for indicada)."""
    specs = _selected(table)
    warehouse = _warehouse_or_exit()
    if recreate:
        # Marca primeiro: se o recreate falhar no meio, o destino sem marca é recusado pelo sync
        # (destino não vazio) ou recomeça do zero; nunca fica marca apontando para destino vazio.
        engine = make_engine(get_settings().database_url)
        try:
            with engine.begin() as conn:
                clear_state(conn, [s.name for s in specs])
        finally:
            engine.dispose()
        warehouse.recreate_tables(specs)
        verb = "recriadas"
    else:
        warehouse.ensure_tables(specs)
        verb = "prontas"
    typer.echo(f"dataset {get_settings().bq_dataset}: {len(specs)} tabelas {verb}")


@sync_app.command("run")
def sync_run(
    table: TableOpt = None,
    lag: Annotated[str, typer.Option(help="Margem de atraso: 0, <n>s, <n>m ou <n>h")] = "5m",
    quiet_db: Annotated[
        bool, typer.Option("--quiet-db", help="Nenhuma escrita em andamento (permite --lag 0)")
    ] = False,
    batch_size: Annotated[int, typer.Option(help="Linhas por arquivo Parquet", min=1)] = 100_000,
) -> None:
    """Sincroniza as tabelas, na ordem do catálogo, uma linha por tabela."""
    margin = _parse_lag(lag)
    specs = _selected(table)
    warehouse = _warehouse_or_exit()
    engine = make_engine(get_settings().database_url)
    try:
        for spec in specs:
            try:
                result = sync_table(
                    engine, warehouse, spec, lag=margin, quiet_db=quiet_db, batch_size=batch_size
                )
            except SyncBusyError:
                typer.echo(f"{spec.name}: ocupada, pulada")
                continue
            except SyncTargetNotEmptyError as exc:
                typer.echo(f"erro: {exc}", err=True)
                raise typer.Exit(1) from exc
            except UnsafeLagError as exc:
                msg = (
                    "--lag 0 exige --quiet-db (nenhuma escrita em andamento)"
                    if margin == timedelta(0)
                    else str(exc)
                )
                typer.echo(f"erro: {msg}", err=True)
                raise typer.Exit(1) from exc
            processed = result.merge.bytes_processed if result.merge else 0
            typer.echo(
                f"{spec.name}: {result.rows} linhas, marca {_mark(result.watermark)}, "
                f"{processed} bytes, {result.seconds:.1f} s"
            )
    finally:
        engine.dispose()


@sync_app.command("verify")
def sync_verify(table: TableOpt = None) -> None:
    """Compara contagem e somas entre o MySQL e o destino; exit 1 se algo divergir."""
    specs = _selected(table)
    warehouse = _warehouse_or_exit()
    engine = make_engine(get_settings().database_url)
    failed = False
    try:
        for spec in specs:
            with engine.connect() as conn:
                state = read_state(conn, spec.name)
                has_rows = (
                    conn.execute(text(f"SELECT 1 FROM `{spec.name}` LIMIT 1")).first() is not None
                )
            wm = state.watermark
            if wm.id == 0 and wm.updated_at is None and has_rows:
                # Com margem, a 1ª execução copia as append-only mas a marca só anda quando o
                # instantâneo amadurecer: não dá para verificar ainda, mas não é "nunca".
                why = (
                    "marca ainda não avançou (instantâneo pendente)"
                    if state.pending is not None
                    else "nunca sincronizada"
                )
                typer.echo(f"{spec.name}: {why}")
                failed = True
                continue
            result = verify_table(engine, warehouse, spec)
            failed = failed or not result.ok
            typer.echo(
                f"{spec.name}: {'ok' if result.ok else 'DIVERGENTE'} "
                f"(mysql {_numbers(result.mysql)}, destino {_numbers(result.warehouse)}; "
                "contagem/chave/valor/conteúdo)"
            )
    finally:
        engine.dispose()
    if failed:
        raise typer.Exit(1)


@sync_app.command("status")
def sync_status() -> None:
    """Marca, instantâneo pendente e última execução de cada tabela."""
    engine = make_engine(get_settings().database_url)
    try:
        with engine.connect() as conn:
            states = {name: read_state(conn, name) for name in TABLES}
    finally:
        engine.dispose()
    typer.echo(f"{'tabela':<22}{'marca':<40}{'pending':<16}{'last_run_at':<28}{'linhas':>10}")
    for name, st in states.items():
        pending = f"id<={st.pending.max_id}" if st.pending else "-"
        last = st.last_run_at.isoformat() if st.last_run_at else "-"
        typer.echo(
            f"{name:<22}{_mark(st.watermark):<40}{pending:<16}{last:<28}{st.rows_synced:>10}"
        )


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


@graph_app.command("init")
def graph_init() -> None:
    """Cria (ou recria) as visões e o Property Graph `nexus_graph` no dataset do sync."""
    settings = get_settings()
    try:
        client = make_bq_client(settings)
    except MissingProjectError as exc:
        typer.echo(f"erro: {exc}", err=True)
        raise typer.Exit(1) from exc
    gq = GraphBigQuery(client, settings.bq_dataset, settings.bq_max_bytes_billed)
    init_graph(gq, client.project, settings.bq_dataset)
    typer.echo(f"grafo {client.project}.{settings.bq_dataset}.nexus_graph pronto")


def _print_result(label: str, result: QueryResult) -> None:
    if not result.ok:
        typer.echo(f"{label}: erro: {result.error}")
        return
    line = f"{label}: linhas: {len(result.rows)}  segundos: {result.seconds:.3f}"
    if label == GraphEngine.BIGQUERY.value:
        line += (
            f"  bytes processados: {result.bytes_processed}  bytes cobrados: {result.bytes_billed}"
        )
    typer.echo(line)


@graph_app.command("query")
def graph_query(
    question: Annotated[Question, typer.Argument(help="Pergunta: q1, q2, q3 ou q4")],
    engine: Annotated[str, typer.Option(help="Base: mysql, bigquery ou both")] = "both",
    start: Annotated[datetime | None, typer.Option(help="Início da janela")] = None,
    end: Annotated[datetime | None, typer.Option(help="Fim da janela (exclusivo)")] = None,
    depth: Annotated[int | None, typer.Option(help="Comprimento/saltos/profundidade")] = None,
    seed: Annotated[list[int] | None, typer.Option(help="Conta-semente (q2); repetível")] = None,
    account: Annotated[int | None, typer.Option(help="Conta de partida (q3 e q4)")] = None,
) -> None:
    """Roda uma pergunta no MySQL, no BigQuery ou nos dois e compara os resultados."""
    if engine not in {"mysql", "bigquery", "both"}:
        typer.echo("erro: --engine deve ser mysql, bigquery ou both", err=True)
        raise typer.Exit(2)
    run_my = engine in {"mysql", "both"}
    run_bq = engine in {"bigquery", "both"}
    settings = get_settings()
    gq: GraphBigQuery | None = None
    if run_bq:
        try:
            client = make_bq_client(settings)
        except MissingProjectError as exc:
            typer.echo(f"erro: {exc}", err=True)
            raise typer.Exit(1) from exc
        gq = GraphBigQuery(client, settings.bq_dataset, settings.bq_max_bytes_billed)
    sql_engine = make_engine(settings.database_url)
    try:
        with sql_engine.connect() as conn:
            period = data_period(conn)
        try:
            params = build_params(
                question,
                start=start,
                end=end,
                depth=depth,
                seeds=seed,
                account_id=account,
                period=period,
            )
            gql_text = render(load_query(question, GraphEngine.BIGQUERY), params) if run_bq else ""
        except ValueError as exc:
            typer.echo(f"erro: {exc}", err=True)
            raise typer.Exit(1) from exc

        mysql_result: QueryResult | None = None
        bq_result: QueryResult | None = None
        if run_my:
            sql_text = render(load_query(question, GraphEngine.MYSQL), params)
            mysql_result = run_mysql(sql_engine, sql_text, params)
            _print_result("mysql", mysql_result)
        if gq is not None:
            bq_result = gq.run(gql_text, params)
            _print_result("bigquery", bq_result)
        if mysql_result is not None and bq_result is not None:
            cmp = compare(question, mysql_result, bq_result)
            if cmp.status == "diferente":
                only = f"só mysql {cmp.only_mysql}, só bigquery {cmp.only_bigquery}"
                typer.echo(f"comparação: diferente ({only})")
                raise typer.Exit(1)
            typer.echo(f"comparação: {cmp.status}")
    finally:
        sql_engine.dispose()
