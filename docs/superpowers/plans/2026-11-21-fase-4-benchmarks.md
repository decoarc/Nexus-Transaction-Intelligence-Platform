# Fase 4 — Benchmarks do MySQL, ADRs e README — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Benchmarks 1–4 da spec e o de particionamento, em 1M e 10M de transferências, com resultados versionados em `docs/results/`, carga por `LOAD DATA LOCAL INFILE`, ADR-005, ADR-009 e README de projeto apresentável.

**Architecture:** O dataset vira CSV (um arquivo por tabela) por um codificador puro em `nexus.generator.csvio`; o loader carrega esses arquivos por `executemany` ou `LOAD DATA`. Um pacote `benchmarks/` na raiz tem um núcleo (`core.py`: medição, `EXPLAIN ANALYZE`, ambiente, marca `bench_state`, relatório por perfil), um runner com registro de benchmarks e um módulo por benchmark; `nexus bench` importa o pacote sob demanda. Cada benchmark devolve o markdown da seção do perfil e desfaz no `finally` o que mudou no schema.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, Typer, pytest + Testcontainers, mypy strict, Ruff, poe.

**Spec:** [`docs/superpowers/specs/2026-11-20-fase-4-benchmarks-design.md`](../specs/2026-11-20-fase-4-benchmarks-design.md) (design desta fase) e [`spec.md`](../../../spec.md) §5.5, §9, §10, §12.

## Global Constraints

- Sem dependências novas (nem de dev).
- mypy strict, Ruff (`line-length = 100`); `benchmarks` entra em `[tool.mypy] files`.
- Verificação **sem `rtk`**: `uv run pytest ...`, `uv run poe check`; vale o exit code (`; echo "exit=$?"`). Git com `rtk git ...`.
- Toda verificação nova é vista falhando uma vez antes do verde.
- Testes de integração sempre contra MySQL real (fixtures `engine`/`clean_db` de `tests/conftest.py`), nunca SQLite.
- Perfis: `medium` = 50 000 clientes, 90 dias, 11 111 transf./dia (~1M); `large` = 300 000 clientes, 180 dias, 55 556/dia (~10M). Testes usam `tiny`.
- Medição padrão: 5 repetições após 1 aquecimento (`time.perf_counter`); carga completa 3× no `medium` e 1× no `large`; cópias particionadas montadas 1×; inserção de 100 000 transferências e `DROP PARTITION` × `DELETE` 3×. Com `runs = 1`, o relatório mostra só o valor.
- `EXPLAIN ANALYZE` no relatório em bloco de código, cortado nas primeiras 40 linhas.
- Buffer pool: `SET GLOBAL innodb_buffer_pool_size = 4 GiB` via `--admin-url`; sem ele, o relatório registra que ficou no valor atual.
- Relatórios: `docs/results/bench-<nome>.md`, uma seção por perfil entre `<!-- profile:X -->` e `<!-- /profile:X -->`; rodar um perfil reescreve só a seção dele.
- Tabelas criadas pelos benchmarks começam com `bench_` (`bench_state`, `bench_transfers_part`, `bench_transfers_flat`) e nunca entram no `metadata`. Isso troca o nome `transfers_part` do design por `bench_transfers_part`, para o filtro do Alembic ser um prefixo só.
- A CI não roda medium/large; roda os testes de corretude de cada benchmark em `tiny` com `quick=True`.
- Commits em português, no estilo do repositório (`feat:`, `test:`, `docs:`), na branch `fase-4-benchmarks`.

## Review Focus

1. **Texto com `\`, `"`, `,`, quebra de linha, emoji ou o literal `\N`** passa por CSV → `LOAD DATA` e volta idêntico, e o literal `\N` não vira NULL (teste na Task 2).
2. **Sobras de uma execução morta (SIGKILL)**: um `bench_transfers_part` antigo ou um índice ainda `INVISIBLE` não podem quebrar a próxima execução nem ficar para trás (testes nas Tasks 6 e 9).
3. **Banco com dados que não são do perfil, sem `--reset`**: o benchmark recusa e não toca em nada (teste na Task 3).
4. **Banco sujo pelo benchmark de concorrência**: a próxima execução recarrega em vez de reaproveitar (teste na Task 3).
5. **`alembic check` com tabelas `bench_*` presentes** continua limpo e o autogenerate não propõe apagá-las (teste na Task 3).

---

### Task 1: Codificação CSV do dataset

**Files:**
- Create: `src/nexus/generator/csvio.py`
- Test: `tests/unit/generator/test_csvio.py`

**Interfaces:**
- Produces:
  - `NULL: Final = "\\N"`
  - `encode_value(value: object) -> str`
  - `decode_value(raw: str, column: Column[Any]) -> object`
  - `write_csv(path: Path, columns: Sequence[str], rows: Iterable[Any]) -> int` — linhas são as dataclasses de `nexus.generator.rows` (lidas por `getattr`); escreve cabeçalho e devolve o número de linhas de dados.
  - `iter_csv_batches(path: Path, table: Table, batch_size: int) -> Iterator[list[dict[str, Any]]]` — lê o cabeçalho e decodifica cada valor pela coluna de `table`.
  - `load_data_sql(table: Table, columns: Sequence[str], path: Path) -> str`

Regras de codificação (o inverso exato vale em `decode_value`):

| Valor | CSV |
| --- | --- |
| `None` | `\N` (sem aspas) |
| `bytes` | hex minúsculo |
| `datetime` | `YYYY-MM-DD HH:MM:SS.ffffff` |
| `int` (não `bool`) | `str(v)` |
| `str` | cada `\` vira `\\` |
| outro tipo | `TypeError` |

O arquivo usa `csv.writer(lineterminator="\n")` com aspas mínimas, UTF-8 e `newline=""`. O SQL é `LOAD DATA LOCAL INFILE '<path posix>' INTO TABLE `t` CHARACTER SET utf8mb4 FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"' ESCAPED BY '\\' LINES TERMINATED BY '\n' IGNORE 1 LINES (...)`. Colunas `BINARY` entram como `@col` com `SET col = UNHEX(@col)`. O caminho sai com aspas simples escapadas: é literal, porque o `LOAD DATA` não aceita placeholder.

- [ ] **Step 1: Criar a branch e commitar o design**

```bash
rtk git checkout -b fase-4-benchmarks
rtk git add docs/superpowers/specs/2026-11-20-fase-4-benchmarks-design.md docs/superpowers/plans/2026-11-21-fase-4-benchmarks.md
rtk git commit -m "docs: design e plano da fase 4 (benchmarks)"
```

- [ ] **Step 2: Escrever os testes que falham**

```python
from datetime import datetime
from nexus.db.schema import accounts, customers, transfers
from nexus.generator import csvio

def test_encode_values() -> None:
    assert csvio.encode_value(None) == "\\N"
    assert csvio.encode_value(b"\x00\xab") == "00ab"
    assert csvio.encode_value(datetime(2026, 1, 2, 3, 4, 5, 6)) == "2026-01-02 03:04:05.000006"
    assert csvio.encode_value(-15) == "-15"
    assert csvio.encode_value("a\\b") == "a\\\\b"
    assert csvio.encode_value("\\N") == "\\\\N"

def test_encode_rejects_unknown_types() -> None:
    for bad in (1.5, True, object()):
        with pytest.raises(TypeError):
            csvio.encode_value(bad)

@pytest.mark.parametrize("value, column", [
    (None, accounts.c.customer_id), (b"\x01" * 16, customers.c.public_id),
    (datetime(2026, 1, 1, 0, 0, 0, 1), transfers.c.created_at), (2**62, transfers.c.amount_cents),
    ('x,"y"\\z\n😀', customers.c.full_name), ("\\N", customers.c.full_name),
])
def test_decode_inverts_encode(value: object, column: Column[Any]) -> None:
    assert csvio.decode_value(csvio.encode_value(value), column) == value

def test_write_then_iter_roundtrip(tmp_path: Path) -> None:
    # 3 CustomerRow, um com nome 'a,"b"\nc\\d'; batch_size=2 → lotes de 2 e 1, com os mesmos dicts
    ...

def test_load_data_sql_unhexes_binary_columns(tmp_path: Path) -> None:
    sql = csvio.load_data_sql(customers, ["id", "public_id", "full_name", "created_at"], tmp_path / "c.csv")
    assert "LOCAL INFILE" in sql and "IGNORE 1 LINES" in sql
    assert "(`id`, @public_id, `full_name`, `created_at`)" in sql
    assert "SET `public_id` = UNHEX(@public_id)" in sql
```

- [ ] **Step 3: Rodar e ver falhar**

Run: `uv run pytest tests/unit/generator/test_csvio.py -v; echo "exit=$?"`
Expected: FAIL (`ModuleNotFoundError: nexus.generator.csvio`), exit≠0

- [ ] **Step 4: Implementar `csvio.py`** com as interfaces e regras acima. `decode_value` usa o tipo da coluna: `BINARY` → `bytes.fromhex`; tipos inteiros (`isinstance(col.type, sqltypes.Integer)`) → `int`; `DATETIME` → `datetime.fromisoformat`; texto → `raw.replace("\\\\", "\\")`.

- [ ] **Step 5: Rodar e ver passar**

Run: `uv run pytest tests/unit/generator/test_csvio.py -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 6: Commit**

```bash
rtk git add src/nexus/generator/csvio.py tests/unit/generator/test_csvio.py
rtk git commit -m "feat: codificação CSV do dataset para LOAD DATA"
```

---

### Task 2: Estratégia `load-data` no loader e `nexus seed --strategy`

**Files:**
- Modify: `src/nexus/db/engine.py`, `src/nexus/generator/loader.py`, `src/nexus/cli.py` (comando `seed`)
- Test: `tests/integration/test_seed.py` (acrescentar), `tests/integration/test_load_strategies.py` (novo)

**Interfaces:**
- Consumes: `csvio.*` (Task 1).
- Produces:
  - `make_engine(url: str, *, local_infile: bool = False, pool_size: int = 5, max_overflow: int = 10) -> Engine`. O `local_infile=True` entra em `connect_args`, ao lado do `init_command` atual.
  - `LoadStrategy = Literal["executemany", "load-data"]`
  - `LoadReport` ganha `table_seconds: dict[str, float]` (`field(default_factory=dict)`).
  - `truncate_all(conn: Connection) -> None` (o atual `_truncate_all`, agora público).
  - `dump_dataset_csv(cfg: GeneratorConfig, directory: Path) -> dict[str, int]` grava `<tabela>.csv` para todas as tabelas de `Dataset.rows()`, mais `transfers.csv` e `ledger_entries.csv` montados em fluxo a partir de `iter_transfer_batches`. Devolve as contagens.
  - `load_csv_dir(engine: Engine, directory: Path, *, strategy: LoadStrategy, batch_size: int = 5_000, tables: Sequence[str] | None = None, session_sql: Sequence[str] = ()) -> LoadReport`. Carrega as tabelas presentes em `directory` na ordem de `metadata.sorted_tables` (só as de `tables`, se dado) e roda `UPDATE_BALANCES` no fim, se `accounts` e `ledger_entries` estiverem entre elas. Usa **uma** conexão para a carga inteira, com um commit por lote (`executemany`, que lê lotes por `iter_csv_batches`) ou por arquivo (`load-data`). `session_sql` roda nessa conexão antes da carga, e `SET unique_checks = 1, foreign_key_checks = 1` roda no `finally`. Não verifica se o banco está vazio: isso cabe a quem chama.
  - `load_dataset(engine, cfg, *, reset, batch_size=5_000, strategy: LoadStrategy = "executemany") -> LoadReport`. Com `"executemany"`, faz exatamente o que faz hoje. Com `"load-data"`, valida a config, faz a mesma checagem de banco vazio/`reset` e então `dump_dataset_csv` num `TemporaryDirectory` seguido de `load_csv_dir`. O tempo inclui a geração, como na estratégia atual.
  - CLI: `nexus seed --strategy [executemany|load-data]` (padrão `executemany`). Com `load-data`, cria o engine com `local_infile=True`.

- [ ] **Step 1: Escrever os testes que falham** em `tests/integration/test_load_strategies.py` (`pytestmark = pytest.mark.integration`). Um helper `_digest(engine) -> dict[str, tuple[int, int]]` dá, por tabela de `metadata.sorted_tables`, `(COUNT(*), BIT_XOR(CRC32(CONCAT_WS('|', <colunas exceto updated_at, binárias via HEX()>))))`. O `updated_at` sai porque vem do `server_default` e muda a cada carga.

```python
@pytest.mark.parametrize("profile", ["tiny", "small"])
def test_load_data_matches_executemany(clean_db, mysql_url, profile) -> None:
    cfg = config_for(profile, seed=7, pepper=P)
    eng = make_engine(mysql_url, local_infile=True)
    load_dataset(eng, cfg, reset=True, strategy="executemany"); first = _digest(eng)
    load_dataset(eng, cfg, reset=True, strategy="load-data")
    assert _digest(eng) == first
    with eng.connect() as c: assert check_ledger(c) == []

def test_load_data_refuses_non_empty_without_reset(...) -> None:  # DatabaseNotEmptyError, match="--reset"
def test_load_csv_dir_executemany_matches_load_data(tmp_path, ...) -> None:
    # dump_dataset_csv(tiny) uma vez; load_csv_dir com cada estratégia → mesmo _digest e check_ledger == []
def test_load_csv_dir_restores_session_checks(...) -> None:
    # session_sql=["SET unique_checks = 0, foreign_key_checks = 0"]; depois, numa conexão nova do pool:
    # SELECT @@unique_checks, @@foreign_key_checks == (1, 1)
def test_awkward_text_roundtrips_through_load_data(tmp_path, ...) -> None:   # Review Focus 1
    # dump_dataset_csv(tiny) e depois reescreve customers.csv com write_csv a partir de
    # build_dataset(cfg).customers, com full_name do cliente 1 trocado (dataclasses.replace) por
    # 'a,"b"\\c\nd 😀' e o do cliente 2 por '\\N'; após load_csv_dir(load-data): SELECT full_name
    # devolve exatamente os dois, e o segundo não é NULL
def test_cli_seed_load_data(clean_db, mysql_url, monkeypatch) -> None:
    # invoke ["seed", "--profile", "tiny", "--seed", "7", "--reset", "--strategy", "load-data"] → exit 0,
    # "ledger consistente" na saída
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `uv run pytest tests/integration/test_load_strategies.py -v; echo "exit=$?"`
Expected: FAIL (`ImportError`/`TypeError` em `strategy`), exit≠0

- [ ] **Step 3: Implementar** `make_engine`, `truncate_all`, `dump_dataset_csv`, `load_csv_dir`, `strategy` em `load_dataset` e a opção da CLI, conforme as interfaces. O `table_seconds` mede cada tabela dentro de `load_csv_dir`.

- [ ] **Step 4: Rodar os testes do loader e do seed**

Run: `uv run pytest tests/integration/test_load_strategies.py tests/integration/test_seed.py -v; echo "exit=$?"`
Expected: PASS, exit=0 (os testes antigos do seed continuam verdes)

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/db/engine.py src/nexus/generator/loader.py src/nexus/cli.py tests/integration/test_load_strategies.py
rtk git commit -m "feat: carga por LOAD DATA LOCAL INFILE equivalente ao executemany"
```

---

### Task 3: Núcleo dos benchmarks

**Files:**
- Create: `benchmarks/__init__.py`, `benchmarks/core.py`
- Modify: `pyproject.toml` (`[tool.mypy] files = ["src", "tests", "benchmarks"]`), `.gitignore` (`.bench-cache/`), `src/nexus/db/migrations/env.py`
- Test: `tests/unit/benchmarks/__init__.py`, `tests/unit/benchmarks/test_core.py`, `tests/integration/benchmarks/conftest.py`, `tests/integration/benchmarks/test_core.py`

**Interfaces:**
- Consumes: `load_dataset(..., strategy="load-data")`, `DatabaseNotEmptyError`, `config_for` (Task 2).
- Produces (em `benchmarks.core`):
  - `Timing(median: float, p95: float, min: float, max: float, runs: int)`, frozen, em segundos.
  - `measure(fn: Callable[[], object], *, repeat: int = 5, warmup: int = 1, setup: Callable[[], object] | None = None, clock: Callable[[], float] = time.perf_counter) -> Timing`. `setup` roda antes de cada chamada (aquecimentos inclusive), fora do tempo. O p95 é por posto mais próximo: `sorted[ceil(0.95·n) − 1]`.
  - `timing_cells(t: Timing) -> list[str]` devolve `[mediana, p95, mín, máx, execuções]` em ms com 1 casa. Com `runs == 1`: `[valor, "—", "—", "—", "1"]`.
  - `markdown_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str`
  - `capture_statements(conn: Connection, fn: Callable[[Connection], object]) -> list[tuple[str, Any]]`: statements e parâmetros do driver que `fn` executou, por `event.listen(conn, "before_cursor_execute", ...)`, removido no `finally`.
  - `main_statement(captured: Sequence[tuple[str, Any]]) -> tuple[str, Any]`: o statement mais longo.
  - `explain_analyze(conn: Connection, statement: str, parameters: Any = None, max_lines: int = 40) -> str` via `conn.exec_driver_sql("EXPLAIN ANALYZE " + statement, parameters)`.
  - `environment(conn: Connection) -> dict[str, str]` e `environment_markdown(env: Mapping[str, str], buffer_pool_note: str) -> str`. Chaves: `mysql`, `buffer_pool`, `transfers`, `ledger_entries`, `accounts`, `host`, `cpus`, `ram` (de `NEXUS_BENCH_HOST_RAM_GB`, ou `"não informada"`), `commit` (`git rev-parse --short HEAD`, ou `"desconhecido"`) e `date`.
  - `set_buffer_pool(admin_url: str | None, size_bytes: int = 4 * 1024**3) -> str`: devolve a nota para o relatório. Sem `admin_url`, a nota diz que ficou no valor atual. Com ele, faz `SET GLOBAL`, espera `Innodb_buffer_pool_resize_status_code` voltar a 0 (até 120 s) e cita o valor lido.
  - `BenchContext(engine: Engine, profile: str, seed: int, pepper: str, repeat: int, quick: bool, cache_dir: Path)`, frozen, com a property `cfg -> GeneratorConfig` (`config_for`).
  - `BenchMark(profile: str, seed: int, transfers: int, dirty: bool)`.
  - `read_bench_state(conn) -> BenchMark | None`, `write_bench_state(conn, profile, seed) -> None` (conta as transferências e grava `dirty = 0`), `mark_dirty(engine) -> None`. A tabela `bench_state` tem uma linha só (`id = 1`) e `CREATE TABLE IF NOT EXISTS`.
  - `ensure_profile(ctx: BenchContext, *, reset: bool) -> bool`. Reaproveita (devolve `False`) se a marca confere: perfil, seed, `dirty = 0` e a contagem de transferências igual. Senão, se alguma tabela do `metadata` tem dados e `reset` é falso, levanta `DatabaseNotEmptyError` sem tocar em nada. Senão, recarrega com `load_dataset(..., reset=True, strategy="load-data")`, grava a marca e devolve `True`.
  - `write_profile_section(path: Path, title: str, profile: str, body: str) -> None`. Arquivo novo começa com `# Benchmark — {title}\n`; a seção entre os marcadores é substituída, ou acrescentada no fim.
- `env.py`: `include_name(name, type_, parent_names)` devolve `False` para tabelas cujo nome começa com `bench_`. É passado em `COMPARE`.
- Fixture compartilhada (`tests/integration/benchmarks/conftest.py`): `bench_ctx(clean_db, mysql_url, tmp_path) -> Iterator[BenchContext]` monta o contexto `tiny`, seed 7, `repeat=1`, `quick=True` e `cache_dir=tmp_path`, com engine `local_infile=True, pool_size=8`, e chama `ensure_profile(reset=True)`. No teardown, apaga todas as tabelas `bench_%` (consultando o `information_schema`) e devolve todo índice `INVISIBLE` do schema a `VISIBLE`.

- [ ] **Step 1: Testes unitários que falham** (`tests/unit/benchmarks/test_core.py`)

```python
def test_measure_median_and_p95_with_fake_clock() -> None:
    durations = iter([9.0, 3, 1, 2, 5, 4])           # o primeiro é o aquecimento
    clock = _fake_clock(durations)                     # cada par de leituras avança a duração seguinte
    calls: list[str] = []
    t = measure(lambda: calls.append("fn"), repeat=5, warmup=1, setup=lambda: calls.append("setup"), clock=clock)
    assert t == Timing(median=3, p95=5, min=1, max=5, runs=5)
    assert calls == ["setup", "fn"] * 6

def test_timing_cells_single_run() -> None:
    assert timing_cells(Timing(0.0123, 0.0123, 0.0123, 0.0123, 1)) == ["12.3", "—", "—", "—", "1"]

def test_write_profile_section_replaces_only_that_profile(tmp_path: Path) -> None:
    p = tmp_path / "bench-x.md"
    write_profile_section(p, "X", "medium", "m1"); write_profile_section(p, "X", "large", "l1")
    write_profile_section(p, "X", "medium", "m2")
    text = p.read_text(encoding="utf-8")
    assert text.startswith("# Benchmark — X\n") and "m2" in text and "m1" not in text and "l1" in text
    assert text.index("profile:medium") < text.index("profile:large")
```

- [ ] **Step 2: Testes de integração que falham** (`tests/integration/benchmarks/test_core.py`)

```python
def test_ensure_profile_reuses_matching_mark(bench_ctx) -> None:
    assert ensure_profile(bench_ctx, reset=False) is False

def test_ensure_profile_reloads_when_dirty(bench_ctx) -> None:               # Review Focus 4
    mark_dirty(bench_ctx.engine)
    assert ensure_profile(bench_ctx, reset=True) is True
    with bench_ctx.engine.connect() as c: assert read_bench_state(c).dirty is False

def test_ensure_profile_refuses_foreign_data_without_reset(clean_db, mysql_url, tmp_path) -> None:  # RF 3
    # load_dataset(tiny, seed=1) sem bench_state; ctx com seed 7 → DatabaseNotEmptyError;
    # CHECKSUM TABLE transfers igual antes e depois

def test_explain_analyze_of_captured_api_query(bench_ctx) -> None:
    # capture_statements(conn, lambda c: list_transfers(c, account_id=None, status=None, created_from=None,
    #   created_to=None, limit=50, cursor=None)); explain_analyze(conn, *main_statement(...)) contém "actual time"

def test_alembic_check_ignores_bench_tables(bench_ctx, alembic_config) -> None:  # Review Focus 5
    with bench_ctx.engine.begin() as c:
        c.execute(text("CREATE TABLE bench_transfers_part (id INT PRIMARY KEY)"))
    command.check(alembic_config)  # não levanta

def test_environment_has_versions_and_counts(bench_ctx) -> None:
    # env["mysql"].startswith("8.4"), int(env["transfers"]) > 0, chaves da interface presentes

def test_set_buffer_pool_without_admin_reports_current() -> None:
    assert "valor atual" in set_buffer_pool(None)
```

- [ ] **Step 3: Rodar e ver falhar**

Run: `uv run pytest tests/unit/benchmarks tests/integration/benchmarks -v; echo "exit=$?"`
Expected: FAIL (`ModuleNotFoundError: benchmarks`), exit≠0

- [ ] **Step 4: Implementar** `benchmarks/core.py`, o `include_name` no `env.py`, o `mypy files` e o `.gitignore`.

- [ ] **Step 5: Rodar e ver passar, mais o schema**

Run: `uv run pytest tests/unit/benchmarks tests/integration/benchmarks tests/integration/test_schema.py -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 6: Commit**

```bash
rtk git add benchmarks pyproject.toml .gitignore src/nexus/db/migrations/env.py tests/unit/benchmarks tests/integration/benchmarks
rtk git commit -m "feat: núcleo dos benchmarks com medição, EXPLAIN ANALYZE e marca do perfil"
```

---

### Task 4: Runner, comando `nexus bench` e tarefas poe

**Files:**
- Create: `benchmarks/runner.py`
- Modify: `src/nexus/cli.py`, `pyproject.toml` (`[tool.poe.tasks]`)
- Test: `tests/integration/benchmarks/test_runner.py`

**Interfaces:**
- Consumes: `BenchContext`, `ensure_profile`, `mark_dirty`, `environment`, `environment_markdown`, `set_buffer_pool`, `write_profile_section` (Task 3).
- Produces:
  - `BenchSpec(name: str, title: str, run: Callable[[BenchContext], str], needs_profile: bool = True, dirties: bool = False)`
  - `REGISTRY: dict[str, BenchSpec]` e `ORDER: tuple[str, ...] = ("load", "index", "pagination", "partition", "concurrency")`. As Tasks 5–9 acrescentam suas entradas; nomes ainda sem entrada são pulados no `all`.
  - `run_benchmarks(names: Sequence[str], ctx: BenchContext, *, output_dir: Path, reset: bool, admin_url: str | None, registry: Mapping[str, BenchSpec] = REGISTRY) -> list[Path]`. `"all"` vira `ORDER`. O buffer pool é ajustado uma vez. Para cada benchmark: `ensure_profile` (quando `needs_profile`; o `reset` vale só na primeira vez), depois `## Perfil <p>` + `environment_markdown` + `spec.run(ctx)`, e `write_profile_section(output_dir / f"bench-{name}.md", ...)`. Por fim, `mark_dirty` se `dirties`.
  - CLI: `nexus bench NAME --profile [tiny|small|medium|large] --seed 42 --repeat 5 --output docs/results --reset --admin-url URL --quick`. Importa `benchmarks.runner` dentro da função. Num `ImportError`, sai com código 1 e a mensagem `"pacote benchmarks/ não encontrado: rode a partir do repositório com uv run"`. Nome desconhecido e `DatabaseNotEmptyError` também saem com código 1, sem traceback. O engine é criado com `local_infile=True, pool_size=40`.
  - poe: `bench-medium = "nexus bench all --profile medium --reset"`, `bench-large = "nexus bench all --profile large --reset"`.

- [ ] **Step 1: Testes que falham**

```python
def test_run_benchmarks_writes_section_and_marks_dirty(bench_ctx, tmp_path) -> None:
    fake = {"fake": BenchSpec("fake", "Falso", lambda ctx: "corpo-falso", dirties=True)}
    [path] = run_benchmarks(["fake"], bench_ctx, output_dir=tmp_path, reset=False, admin_url=None, registry=fake)
    text = path.read_text(encoding="utf-8")
    assert path.name == "bench-fake.md" and "<!-- profile:tiny -->" in text and "corpo-falso" in text
    assert "buffer pool" in text.lower()
    with bench_ctx.engine.connect() as c: assert read_bench_state(c).dirty is True

def test_cli_bench_unknown_name_exits_1(...) -> None: ...      # "desconhecido" na saída, sem exceção
def test_cli_bench_refuses_foreign_data(...) -> None: ...        # banco com seed 1, sem --reset → exit 1, "--reset"
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `uv run pytest tests/integration/benchmarks/test_runner.py -v; echo "exit=$?"`
Expected: FAIL (`ModuleNotFoundError: benchmarks.runner`)

- [ ] **Step 3: Implementar** `runner.py`, o comando `bench` e as tarefas poe.

- [ ] **Step 4: Rodar e ver passar**

Run: `uv run pytest tests/integration/benchmarks -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 5: Commit**

```bash
rtk git add benchmarks/runner.py src/nexus/cli.py pyproject.toml tests/integration/benchmarks/test_runner.py
rtk git commit -m "feat: comando nexus bench e runner dos benchmarks"
```

---

### Task 5: Benchmark 3 — carga em massa (`load`)

**Files:**
- Create: `benchmarks/load.py`
- Modify: `benchmarks/runner.py` (registro: `BenchSpec("load", "carga em massa", run, needs_profile=False)`)
- Test: `tests/integration/benchmarks/test_load.py`

**Interfaces:**
- Consumes: `dump_dataset_csv`, `load_csv_dir`, `truncate_all`, `iter_csv_batches` (Tasks 1–2); `measure`, `timing_cells`, `markdown_table`, `write_bench_state` (Task 3).
- Produces: `run(ctx: BenchContext) -> str`.

O que o `run` faz:
1. **Cache.** Usa `ctx.cache_dir / f"{profile}-{seed}"`. Sem o arquivo `_done` (JSON com as contagens), roda `dump_dataset_csv`, mede o tempo uma vez e grava o `_done`. O relatório diz "gerado em X s" ou "reaproveitado do cache".
2. **Carga completa** com `executemany` (lotes de 5 000), `load-data`, e `load-data` com `session_sql=["SET unique_checks = 0, foreign_key_checks = 0"]`. Cada uma roda `measure(..., repeat=reps, warmup=0, setup=truncate_all)`, com `reps = 1` se `quick` ou `large`, senão 3. Linha da tabela: estratégia, linhas/s de `transfers` e de `ledger_entries` (pela mediana de `table_seconds`), `timing_cells` do total. A variante sem checagens leva a ressalva "só para carga inicial confiável".
3. **Inserts individuais.** Primeiro trunca e carrega as tabelas exceto `transfers` e `ledger_entries`. Depois insere uma linha por `INSERT` + commit: as primeiras `n` transferências (`n = 100_000`, ou 200 com `quick`) e as partidas com `transfer_id <= n`, lidas do CSV. Mede uma vez e extrapola: `tempo × (transfers + partidas do perfil) / (linhas da amostra)`. A linha leva `"extrapolado de N linhas"`.
4. **Estado final.** Trunca, carrega por `load-data`, verifica `check_ledger == []` (senão `RuntimeError`) e chama `write_bench_state`.

- [ ] **Step 1: Teste que falha**

```python
def test_load_benchmark_tiny(bench_ctx) -> None:
    md = load.run(bench_ctx)
    for label in ("executemany", "LOAD DATA", "unique_checks", "extrapolado de"):
        assert label in md
    with bench_ctx.engine.connect() as c:
        assert check_ledger(c) == []
        assert read_bench_state(c) == BenchMark("tiny", 7, _count_transfers(c), False)
    assert load.run(bench_ctx).count("reaproveitado do cache") == 1   # segunda vez usa o cache
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `uv run pytest tests/integration/benchmarks/test_load.py -v; echo "exit=$?"`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: Implementar `benchmarks/load.py` e registrar.**

- [ ] **Step 4: Rodar e ver passar**

Run: `uv run pytest tests/integration/benchmarks/test_load.py -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 5: Commit**

```bash
rtk git add benchmarks/load.py benchmarks/runner.py tests/integration/benchmarks/test_load.py
rtk git commit -m "feat: benchmark de carga em massa (inserts, executemany, LOAD DATA)"
```

---

### Task 6: Benchmark 1 — índices (`index`)

**Files:**
- Create: `benchmarks/index.py`
- Modify: `benchmarks/runner.py` (registro `"index"`, título "índices")
- Test: `tests/integration/benchmarks/test_index.py`

**Interfaces:**
- Consumes: `capture_statements`, `main_statement`, `explain_analyze`, `measure` (Task 3); `list_entries`, `list_transfers` (`nexus.transfers.queries`); `high_frequency`, `shared_device` com os `params` do `CATALOG` (`nexus.risk.catalog`).
- Produces: `run(ctx) -> str`; `IndexCase(name: str, table: str, indexes: tuple[str, ...], call: Callable[[Connection, Picks], object])`; `CASES: tuple[IndexCase, ...]`; `hide_indexes(conn, table, indexes) -> str`, um context manager que devolve o mecanismo usado (`"INVISIBLE"` ou `"IGNORE INDEX"`).

| `name` | Chamada | Índices escondidos |
| --- | --- | --- |
| `extrato` | `list_entries(conn, uuid, limit=50, cursor=None)` | `ledger_entries.ix_ledger_entries_account_id_id` |
| `transferencias_conta_periodo` | `list_transfers(account_id=uuid, created_from, created_to, limit=50)` | `ix_transfers_source_account_id_created_at` e `ix_transfers_destination_account_id_created_at` |
| `transferencias_periodo` | `list_transfers(account_id=None, created_from, created_to, limit=50)` | `ix_transfers_created_at` |
| `janela_envios` | `high_frequency(conn, params, Period(dia))` | `ix_transfers_source_account_id_created_at` |
| `contas_por_dispositivo` | `shared_device(conn, params, Period(dados))` | `ix_account_devices_device_id_account_id` |

- **Picks.** Com `Random(f"{seed}:bench-index")`, sorteia uma conta `customer` em cada tercil de número de transferências (pesada, média, leve). O período curto é de 7 dias a partir do meio do período dos dados (`data_period`); o dia é o do meio.
- **Medição.** A SQL medida é o `main_statement` capturado da chamada real, executado por `exec_driver_sql`, com e sem índice. `EXPLAIN ANALYZE` com e sem índice só para a conta pesada.
- **Esconder índices.** Primeiro tenta `ALTER TABLE ... ALTER INDEX ... INVISIBLE` e devolve `VISIBLE` no `finally`. Se o MySQL recusar (índice exigido por FK), o fallback insere `IGNORE INDEX (...)` depois de cada referência à tabela (`FROM <t>`/`JOIN <t>`, com o alias, se houver) no statement medido. O relatório nomeia o mecanismo de cada caso.
- **Sobras.** No início do `run`, todos os índices de `CASES` voltam a `VISIBLE`, para limpar o que uma execução morta deixou.

- [ ] **Step 1: Testes que falham**

```python
def test_index_benchmark_tiny_restores_schema(bench_ctx) -> None:
    md = index.run(bench_ctx)
    for case in index.CASES: assert case.name in md
    assert "actual time" in md and _invisible_indexes(bench_ctx.engine) == []

def test_without_index_plan_does_not_use_it(bench_ctx) -> None:
    # para cada caso: dentro de hide_indexes, o EXPLAIN ANALYZE do statement não cita nenhum nome de case.indexes

def test_restores_visibility_when_measurement_fails(bench_ctx, monkeypatch) -> None:   # RF 2
    # monkeypatch index.measure para levantar RuntimeError → pytest.raises; depois _invisible_indexes == []

def test_stale_invisible_index_is_fixed_at_start(bench_ctx) -> None:                   # RF 2
    # ALTER INDEX ix_transfers_created_at INVISIBLE antes; index.run roda e termina com _invisible_indexes == []
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `uv run pytest tests/integration/benchmarks/test_index.py -v; echo "exit=$?"`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: Implementar e registrar.** Se o fallback for necessário para algum índice, deixe um comentário no código citando o erro do MySQL.

- [ ] **Step 4: Rodar e ver passar**

Run: `uv run pytest tests/integration/benchmarks/test_index.py -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 5: Commit**

```bash
rtk git add benchmarks/index.py benchmarks/runner.py tests/integration/benchmarks/test_index.py
rtk git commit -m "feat: benchmark de índices com EXPLAIN ANALYZE antes e depois"
```

---

### Task 7: Benchmark 2 — keyset × OFFSET (`pagination`)

**Files:**
- Create: `benchmarks/pagination.py`
- Modify: `benchmarks/runner.py` (registro `"pagination"`, título "keyset × OFFSET")
- Test: `tests/integration/benchmarks/test_pagination.py`

**Interfaces:**
- Consumes: `build_transfers_query` (`nexus.transfers.queries`), `measure`, `explain_analyze` (Task 3).
- Produces:
  - `run(ctx) -> str`
  - `depths(profile: str, quick: bool) -> list[int]`: `[0, 10_000, 100_000, 1_000_000]`, mais `5_000_000` no `large`; `[0, 100]` com `quick`.
  - `transfer_page(conn, depth: int, *, mode: Literal["keyset", "offset"]) -> list[int]`: ids da página de 50.

Lista global: `build_transfers_query(account_pk=None, status=None, created_from=None, created_to=None, limit=50, cursor=...)`. No keyset, o cursor é o `(created_at, id)` da linha `depth − 1`, obtido fora da medição (com `depth = 0`, cursor `None`). No OFFSET, o mesmo builder com `cursor=None` e `.offset(depth)`. Antes de medir cada profundidade, as duas páginas precisam ser iguais; senão, `AssertionError` (o benchmark falha). A lista do builder tem `limit + 1` linhas: compare as 50 primeiras.

Profundidades com `depth + 50 > total` são puladas e aparecem no relatório como "sem linhas suficientes".

Extrato: conta com mais partidas, `SELECT id FROM ledger_entries WHERE account_id = :a ORDER BY id DESC LIMIT 51` com `OFFSET :n` ou com `AND id < :c`, nas profundidades `[0, 100, 1000]` limitadas pelo total da conta. O relatório diz que essa é a forma da consulta do extrato sem os joins.

`EXPLAIN ANALYZE` das duas formas na maior profundidade medida.

- [ ] **Step 1: Testes que falham**

```python
def test_keyset_and_offset_return_same_pages(bench_ctx) -> None:
    with bench_ctx.engine.connect() as c:
        for d in (0, 1, 100):
            assert pagination.transfer_page(c, d, mode="keyset") == pagination.transfer_page(c, d, mode="offset")

def test_depths() -> None:
    assert pagination.depths("medium", False) == [0, 10_000, 100_000, 1_000_000]
    assert pagination.depths("large", False)[-1] == 5_000_000

def test_pagination_benchmark_tiny(bench_ctx) -> None:
    md = pagination.run(bench_ctx)
    assert "keyset" in md and "OFFSET" in md and "actual time" in md
```

- [ ] **Step 2: Rodar e ver falhar** — `uv run pytest tests/integration/benchmarks/test_pagination.py -v; echo "exit=$?"` → FAIL (`ImportError`)
- [ ] **Step 3: Implementar e registrar.**
- [ ] **Step 4: Rodar e ver passar** — o mesmo comando → PASS, exit=0
- [ ] **Step 5: Commit**

```bash
rtk git add benchmarks/pagination.py benchmarks/runner.py tests/integration/benchmarks/test_pagination.py
rtk git commit -m "feat: benchmark de paginação keyset contra OFFSET"
```

---

### Task 8: Contador de retries e benchmark 4 — concorrência (`concurrency`)

**Files:**
- Modify: `src/nexus/db/retry.py`, `benchmarks/runner.py` (registro `"concurrency"`, título "concorrência", `dirties=True`)
- Create: `benchmarks/concurrency.py`
- Test: `tests/integration/test_retry.py` (acrescentar), `tests/integration/benchmarks/test_concurrency.py`

**Interfaces:**
- Produces (em `nexus.db.retry`):
  - `RetryStats`, uma dataclass com `retries: Counter[int]` e `exhausted: Counter[int]` (código MySQL → vezes) e um `threading.Lock` interno.
  - `collect_retries() -> Iterator[RetryStats]`, um context manager que registra o coletor numa lista global protegida por lock. Funciona entre threads (não é `ContextVar`, que não passa para threads novas).
  - `run_transaction` registra em todo coletor ativo cada repetição (código) e cada esgotamento de erro repetível. Sem coletor, o custo é uma checagem de lista vazia.
- Produces (em `benchmarks.concurrency`): `run(ctx) -> str`; `drive(engine, pairs: Callable[[Random], tuple[UUID, UUID]], threads: int, seconds: float, seed: int) -> Throughput`; `Throughput(posted: int, rejected: int, exhausted: int, seconds: float, latencies: list[float], retries: Counter[int])`.

Detalhes:
- Threads `(1, 4, 8, 16, 32)` por 20 s cada; com `quick`, `(1, 4)` por 1 s. O engine do contexto já tem `pool_size=40`.
- Dois cenários. **Espalhadas:** pares aleatórios entre contas `customer` ativas com saldo ≥ 10 000. **Quentes:** pares entre as 10 contas `customer` de maior saldo.
- Valor de 1 a 500 centavos, chave `bench-{uuid4()}`.
- Cada thread tem seu `Random(f"{seed}:{threads}:{i}")` e roda `post_transfer` até o prazo. `DBAPIError` repetível conta como `exhausted` (o 503 da API); qualquer outra exceção sobe.
- Tabela: cenário, threads, transferências/s, posted, rejected, latência mediana e p95 (ms), retries 1213 e 1205 por 100 transferências, esgotadas.
- No fim, se `check_ledger` não for `[]`, levanta `RuntimeError`.

- [ ] **Step 1: Testes que falham.** Em `test_retry.py`, extraia a coreografia do deadlock real de `test_retries_real_deadlock_and_succeeds` para um helper `_deadlock_once(probe) -> tuple[str, int]`, usado pelo teste antigo e pelos novos:

```python
def test_collect_retries_counts_real_deadlock(probe: Engine) -> None:
    with collect_retries() as stats:
        _deadlock_once(probe)
    assert stats.retries == Counter({1213: 1}) and stats.exhausted == Counter()

def test_collect_retries_counts_exhaustion(clean_db: Engine) -> None:
    # fn que sempre levanta _db_error(1205), max_retries=2 → retries {1205: 2}, exhausted {1205: 1}

def test_no_collector_outside_context(probe: Engine) -> None:
    with collect_retries() as stats: pass
    _deadlock_once(probe)
    assert stats.retries == Counter()
```

E em `tests/integration/benchmarks/test_concurrency.py`:

```python
def test_concurrency_benchmark_tiny(bench_ctx) -> None:
    md = concurrency.run(bench_ctx)
    assert "espalhadas" in md and "quentes" in md
    with bench_ctx.engine.connect() as c: assert check_ledger(c) == []

def test_drive_hot_accounts_counts_every_attempt(bench_ctx) -> None:
    # drive com 4 threads por 1 s nas contas quentes: posted + rejected + exhausted == len(latencies) > 0
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `uv run pytest tests/integration/test_retry.py tests/integration/benchmarks/test_concurrency.py -v; echo "exit=$?"`
Expected: FAIL (`ImportError: collect_retries`)

- [ ] **Step 3: Implementar** `RetryStats`/`collect_retries` e `benchmarks/concurrency.py`; registrar.

- [ ] **Step 4: Rodar e ver passar, com os testes de transferência**

Run: `uv run pytest tests/integration/test_retry.py tests/integration/test_transfer_concurrency.py tests/integration/benchmarks/test_concurrency.py -v; echo "exit=$?"`
Expected: PASS, exit=0

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/db/retry.py benchmarks/concurrency.py benchmarks/runner.py tests/integration/test_retry.py tests/integration/benchmarks/test_concurrency.py
rtk git commit -m "feat: contador de retries e benchmark de concorrência"
```

---

### Task 9: Particionamento × foreign keys (`partition`)

**Files:**
- Create: `benchmarks/partition.py`
- Modify: `benchmarks/runner.py` (registro `"partition"`, título "particionamento × foreign keys")
- Test: `tests/integration/benchmarks/test_partition.py`

**Interfaces:**
- Consumes: `measure`, `explain_analyze`, `timing_cells` (Task 3).
- Produces:
  - `run(ctx) -> str`
  - `month_bounds(conn) -> list[date]`: o primeiro dia de cada mês com transferências, mais o mês seguinte ao último.
  - `build_copies(conn, months: Sequence[date]) -> None` e `drop_copies(conn) -> None`
  - `TABLES = ("bench_transfers_part", "bench_transfers_flat")`

**Cópias.** O `run` começa com `drop_copies` (sobras de execução morta) e termina com `drop_copies` no `finally`.
- `bench_transfers_flat`: `CREATE TABLE ... LIKE transfers`. O `LIKE` não copia FKs; é o controle "sem FK e sem partição".
- `bench_transfers_part`: `LIKE transfers`, depois `DROP PRIMARY KEY, ADD PRIMARY KEY (id, created_at)`, `DROP INDEX uq_transfers_public_id, ADD UNIQUE KEY uq_bench_part_public_id (public_id, created_at)` e `PARTITION BY RANGE COLUMNS(created_at)`, uma partição `pYYYYMM` por mês de `month_bounds`, mais `pmax VALUES LESS THAN (MAXVALUE)`.
- As duas são preenchidas por `INSERT ... SELECT * FROM transfers`. A montagem é medida uma vez.

**Medições** (consultas com `repeat=ctx.repeat`), comparando `transfers` (FK), `bench_transfers_flat` e `bench_transfers_part`:
- Soma do mês de referência (o mês com mais transferências), `status = 'posted'`.
- Últimas 50 transferências da conta com mais envios, sem filtro de data.
- A mesma conta num período de 7 dias.
- Para cada consulta: `EXPLAIN ANALYZE` na tabela particionada, e a coluna `partitions` do `EXPLAIN` tradicional, para mostrar a poda.
- **Inserção** de `n` transferências novas (`n = 100_000`, ou 500 com `quick`): cópias das primeiras `n` com `id = id + max_id` e `public_id` de `Random(seed)`, montadas fora da medição, inseridas por `executemany` em lotes de 5 000. São 3 repetições (1 com `quick`); o `setup` apaga `id > max_id`.
- **Descarte do mês mais antigo:** `ALTER TABLE bench_transfers_part DROP PARTITION p<mais antigo>` contra `DELETE FROM bench_transfers_flat WHERE created_at < :fim LIMIT 10000` em laço até afetar 0 linhas. São 3 repetições (1 com `quick`). O `setup` recompõe o mês nas duas cópias: na particionada, `REORGANIZE PARTITION` do mês seguinte (ou `pmax`, se só houver um mês) em duas partições, depois `INSERT ... SELECT` do mês a partir de `transfers`.

O relatório também registra, como texto, o que a partição custou: a PK composta e a perda da unicidade global de `public_id`.

- [ ] **Step 1: Testes que falham**

```python
def test_partition_benchmark_tiny_cleans_up(bench_ctx) -> None:
    md = partition.run(bench_ctx)
    assert "DROP PARTITION" in md and "DELETE" in md and "partitions" in md
    assert _bench_tables(bench_ctx.engine) == []

def test_copies_match_transfers(bench_ctx) -> None:
    # build_copies; CHECKSUM ... não serve (estrutura diferente): COUNT e SUM(amount_cents) iguais nas três; drop_copies

def test_drops_stale_copy_at_start(bench_ctx) -> None:                     # RF 2
    # CREATE TABLE bench_transfers_part (id INT PRIMARY KEY) antes; run termina sem erro e sem tabelas bench_transfers_*

def test_cleans_up_when_measurement_fails(bench_ctx, monkeypatch) -> None:  # RF 2
    # monkeypatch partition.measure para levantar → pytest.raises; _bench_tables == []
```

- [ ] **Step 2: Rodar e ver falhar** — `uv run pytest tests/integration/benchmarks/test_partition.py -v; echo "exit=$?"` → FAIL (`ImportError`)
- [ ] **Step 3: Implementar e registrar.**
- [ ] **Step 4: Rodar a suíte inteira**

Run: `uv run poe check; echo "exit=$?"`
Expected: lint, formatação, tipos e testes verdes, exit=0

- [ ] **Step 5: Commit**

```bash
rtk git add benchmarks/partition.py benchmarks/runner.py tests/integration/benchmarks/test_partition.py
rtk git commit -m "feat: benchmark de particionamento contra foreign keys"
```

---

### Task 10: Rodar `medium` e `large` e versionar os resultados

Sem código novo; os números saem da máquina do autor (design, "Restrições").

**Files:**
- Create (gerados): `docs/results/bench-load.md`, `bench-index.md`, `bench-pagination.md`, `bench-partition.md`, `bench-concurrency.md`

- [ ] **Step 1: Banco limpo e migrado**

Run: `docker compose up -d mysql; uv run poe migrate; echo "exit=$?"` → exit=0

- [ ] **Step 2: Rodar o `medium`** em segundo plano (dura dezenas de minutos):

Run: `NEXUS_BENCH_HOST_RAM_GB=32 uv run nexus bench all --profile medium --reset --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus; echo "exit=$?"`
Expected: exit=0. Os 5 arquivos têm a seção `profile:medium`, com o buffer pool em 4 GiB no cabeçalho.

- [ ] **Step 3: Rodar o `large`** (horas; ~10M transferências e ~20M partidas; o volume Docker precisa de ~15 GB livres): o mesmo comando com `--profile large`. Expected: exit=0 e a seção `profile:large` nos 5 arquivos.

- [ ] **Step 4: Conferir os relatórios.** Cada linha tem execuções, mediana, p95, mín e máx; os extrapolados estão marcados; não há `EXPLAIN` acima de 40 linhas; e onde um índice ou a partição **não** ajudou, isso aparece nos números.

- [ ] **Step 5: Commit**

```bash
rtk git add docs/results/bench-*.md
rtk git commit -m "docs: resultados dos benchmarks em 1M e 10M de transferências"
```

---

### Task 11: ADR-005, ADR-009, revisão dos ADRs, índice dos resultados e README

**Files:**
- Create: `docs/adr/005-particionamento-x-foreign-keys.md`, `docs/adr/009-hash-de-dados-pessoais.md`, `docs/results/benchmarks.md`
- Modify: `docs/adr/003-ledger-partidas-dobradas.md`, `docs/adr/006-fila-em-mysql.md` (só onde citam desempenho sem número), `README.md`

Formato dos ADRs: igual ao de `docs/adr/006-fila-em-mysql.md` (título, `**Status:** aceito · **Data:** 2026-11-21`, Contexto, Decisão, Consequências, Alternativas consideradas).

- [ ] **Step 1: ADR-005.** A decisão é a que `bench-partition.md` mostrar, com os números citados e linkados. Ele pesa a perda das FKs e da unicidade global de `public_id`, a PK composta e o fato de `ledger_entries` não ser particionável por data sem desnormalizar (as partidas têm a data da carga). Se a partição vencer, a migração do schema fica registrada como trabalho futuro.
- [ ] **Step 2: ADR-009.** Descreve o que `src/nexus/pii.py` faz (HMAC-SHA256 com pepper de `NEXUS_PII_PEPPER` e a normalização aplicada; confira no código) e por que nem hash puro (dicionário de telefones e e-mails) nem criptografia reversível (o vínculo só precisa de igualdade). Consequência: trocar o pepper invalida todos os vínculos.
- [ ] **Step 3: ADRs 003 e 006.** Onde afirmam desempenho (vazão, custo de trava, "barato com o índice"), acrescente o link para o benchmark que sustenta ou corrige a afirmação.
- [ ] **Step 4: `docs/results/benchmarks.md`.** Uma linha por benchmark: pergunta, conclusão em uma frase com o número do `medium` e do `large`, e link para o relatório. Mais o comando para reproduzir.
- [ ] **Step 5: README.** Abertura com o que o projeto demonstra em 5 linhas; arquitetura (diagrama em texto de `spec.md` §4); como rodar (incluindo `nexus seed --strategy load-data` e `nexus bench`); a tabela-resumo dos benchmarks, linkando `docs/results/benchmarks.md`; precisão e recall; a lista de ADRs 001–006, 008 e 009; e o que fica para as fases opcionais (BigQuery, GQL, dashboard). A frase "A comparação de estratégias de carga fica para os benchmarks da Fase 4" sai.
- [ ] **Step 6: Verificação final**

Run: `uv run poe check; echo "exit=$?"`
Expected: exit=0

- [ ] **Step 7: Commit**

```bash
rtk git add docs/adr docs/results/benchmarks.md README.md
rtk git commit -m "docs: ADR-005, ADR-009, índice dos benchmarks e README da fase 4"
```
