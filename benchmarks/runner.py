"""Runner dos benchmarks: carrega o perfil, roda cada benchmark e grava a seção do relatório."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from benchmarks import concurrency, graph, index, load, pagination, partition
from benchmarks.core import (
    BenchContext,
    ensure_profile,
    environment,
    environment_markdown,
    mark_dirty,
    set_buffer_pool,
    write_profile_section,
)

ORDER: tuple[str, ...] = ("load", "index", "pagination", "partition", "concurrency")


@dataclass(frozen=True)
class BenchSpec:
    name: str
    title: str
    run: Callable[[BenchContext], str]
    needs_profile: bool = True
    dirties: bool = False


# As tarefas seguintes registram aqui cada benchmark.
REGISTRY: dict[str, BenchSpec] = {
    "load": BenchSpec("load", "carga em massa", load.run, needs_profile=False),
    "index": BenchSpec("index", "índices", index.run),
    "pagination": BenchSpec("pagination", "keyset × OFFSET", pagination.run),  # noqa: RUF001
    "partition": BenchSpec(
        "partition",
        "particionamento × foreign keys",  # noqa: RUF001
        partition.run,
    ),
    "concurrency": BenchSpec("concurrency", "concorrência", concurrency.run, dirties=True),
    # Fora de ORDER: precisa de GCP e dos dados do medium já sincronizados (nexus bench graph).
    "graph": BenchSpec("graph", "CTE recursiva × GQL", graph.run, needs_profile=False),  # noqa: RUF001
}


def _environment(ctx: BenchContext) -> dict[str, str]:
    with ctx.engine.connect() as conn:
        return environment(conn)


def run_benchmarks(
    names: Sequence[str],
    ctx: BenchContext,
    *,
    output_dir: Path,
    reset: bool,
    admin_url: str | None,
    registry: Mapping[str, BenchSpec] | None = None,
) -> list[Path]:
    """Roda os benchmarks pedidos e devolve os relatórios escritos; "all" vira ORDER."""
    # Lido na chamada, não na definição, para que o REGISTRY possa ser trocado em testes.
    registry = REGISTRY if registry is None else registry
    selected = ORDER if list(names) == ["all"] else tuple(names)
    specs = [registry[n] for n in selected if n in registry]
    output_dir.mkdir(parents=True, exist_ok=True)
    note = set_buffer_pool(admin_url)
    first = True
    written: list[Path] = []
    for spec in specs:
        if spec.needs_profile:
            ensure_profile(ctx, reset=reset and first)
            first = False
        if spec.dirties:
            # Antes de rodar: se o benchmark cair no meio, o estado já fica sujo.
            mark_dirty(ctx.engine)
        # Com o perfil, o cabeçalho descreve os dados sobre os quais o benchmark mede (antes de
        # rodar: os que sujam o banco não podem inflar as contagens). Sem perfil (a carga), o
        # banco de antes é resto de outra execução; vale o que o benchmark deixou carregado.
        env = _environment(ctx) if spec.needs_profile else None
        result = spec.run(ctx)
        env = env or _environment(ctx)
        body = f"## Perfil {ctx.profile}\n\n{environment_markdown(env, note)}\n\n{result}"
        path = output_dir / f"bench-{spec.name}.md"
        write_profile_section(path, spec.title, ctx.profile, body)
        written.append(path)
    return written
