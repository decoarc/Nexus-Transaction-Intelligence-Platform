# Fase 5 — Pipeline incremental MySQL → BigQuery: plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** sincronizar oito tabelas do MySQL para um dataset do BigQuery de forma incremental, reexecutável sem duplicar nada e verificável por contagem e checksum, pelo comando `nexus sync` e por jobs da fila.

**Architecture:** o pacote `src/nexus/sync/` tem estas partes:
- catálogo das tabelas;
- estado da marca d'água em `sync_state`;
- extração em lotes para Parquet;
- interface `Warehouse`, com duas implementações: uma em memória, para os testes e a CI, e uma real com `google-cloud-bigquery`;
- orquestração por tabela, com `GET_LOCK`, staging, `MERGE` e avanço da marca só depois do sucesso;
- verificação.

A CLI e o job `sync` só chamam a orquestração. Tudo que depende do GCP fica depois de uma pausa (Task 9).

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, `pyarrow`, `google-cloud-bigquery`, Typer, pytest + Testcontainers, mypy strict, Ruff.

**Spec:** [`docs/superpowers/specs/2026-11-23-fase-5-pipeline-bigquery-design.md`](../specs/2026-11-23-fase-5-pipeline-bigquery-design.md). Leia o design inteiro antes da Task 1. Este plano decide nomes, assinaturas e testes; o *porquê* está lá.

## Global Constraints

- **Verificação:** sempre sem `rtk`, pelos scripts do projeto (`uv run poe check`, `uv run pytest ...`), e com o exit code lido por `; echo "exit=$?"`. Toda verificação nova precisa ser vista falhando uma vez antes de passar.
- **Schema:** mudança só por migration Alembic, e `test_migration_matches_metadata` tem de passar (é o `alembic check`).
- **Datas no MySQL:** `DATETIME(6)` em UTC, sem fuso. No BigQuery, `TIMESTAMP`.
- **Projeto GCP:** vem **só** de `NEXUS_BQ_PROJECT`. Nunca use o projeto padrão do `gcloud`, que nesta máquina é `dev-mapa-shared`. Sem a variável, o pipeline real se recusa a rodar.
- **CI e `poe check`:** passam sem credenciais GCP. Os testes contra o BigQuery real têm o marcador `bigquery` e são pulados sem `NEXUS_BQ_PROJECT`.
- **Toda consulta ao BigQuery** leva `maximum_bytes_billed` (padrão 10 GB, de `NEXUS_BQ_MAX_BYTES_BILLED`).
- **Valores padrão:**

  | Parâmetro | Valor |
  | --- | --- |
  | margem | 5 min |
  | lote | 100 000 linhas |
  | teto do job | 200 000 linhas |
  | dataset | `nexus` |
  | localização | `US` |
  | expiração da staging | 1 dia |
- **Nomes:** o tipo de job é `sync`, e o nome da trava é `nexus_sync:<tabela>`.
- **Commits:** em português, no estilo `feat:` / `fix:` / `docs:` / `test:`, com o prefixo `rtk` nos comandos git (CLAUDE.md).

## Review Focus

1. **Colunas anuláveis** (`accounts.customer_id` da conta `system`, `transfers.rejection_reason`): o `NULL` precisa chegar ao BigQuery como `NULL`, e não como `0` ou `""`. O teste fica na Task 2.
2. **Execução sem linhas novas:** não cria staging, não roda `MERGE` nem load job, atualiza `last_run_at`, devolve 0 linhas e não dá erro. O teste fica na Task 4.
3. **Empate de `updated_at` na fronteira de um lote** (várias contas atualizadas no mesmo statement): o keyset por tupla não pode perder nem repetir linhas. O teste usa lote de 2 e 5 linhas com o mesmo `updated_at` e fica na Task 2.
4. **Processo morto entre o `MERGE` e a gravação da marca:** a próxima execução relê o intervalo, e o destino continua sem duplicatas. Uma staging órfã não atrapalha, porque o nome é único por execução. O teste fica na Task 4.
5. **Texto não ASCII** (`full_name` com acentos e emoji) e hashes binários: chegam intactos. O teste fica na Task 2.

---

## Estrutura de arquivos

| Arquivo | Responsabilidade |
| --- | --- |
| `src/nexus/db/migrations/versions/0003_sync_state_watermark.py` | Colunas novas em `sync_state` |
| `src/nexus/db/schema.py` (modificar) | As mesmas colunas em `sync_state` |
| `src/nexus/config.py` (modificar) | Configurações `bq_*` |
| `src/nexus/sync/__init__.py` | Vazio |
| `src/nexus/sync/catalog.py` | `SyncTable`: as 8 tabelas, tipo, chave, marca e colunas de checksum; mapeamento de tipos |
| `src/nexus/sync/state.py` | Leitura e gravação de `sync_state` (`Watermark`, `Snapshot`) |
| `src/nexus/sync/extract.py` | Leitura em lotes por keyset → arquivos Parquet |
| `src/nexus/sync/warehouse.py` | `Warehouse` (Protocol), `MergeStats`, `Checksum` e o SQL de `MERGE` e de checksum |
| `src/nexus/sync/memory.py` | `InMemoryWarehouse` (testes e CI) |
| `src/nexus/sync/bigquery.py` | `BigQueryWarehouse` (real) e `make_warehouse(settings)` |
| `src/nexus/sync/pipeline.py` | `sync_table`: trava, marca, extração, staging, `MERGE` e estado |
| `src/nexus/sync/verify.py` | `verify_table`: checksum no MySQL × no warehouse |
| `src/nexus/cli.py` (modificar) | `nexus sync init/run/verify/status` e `nexus jobs enqueue sync` |
| `src/nexus/jobs/handlers.py` (modificar) | Handler `sync` |
| `tests/unit/sync/`, `tests/integration/sync/` | Testes |
| `docs/adr/007-sync-incremental-por-marca-dagua.md`, `docs/gcp-setup.md`, `docs/results/sync.md` | Documentação |

---

### Task 1: Dependências, configurações e `sync_state` com marca de três colunas e instantâneo

**Files:**
- Modify: `pyproject.toml`, `uv.lock`
- Modify: `src/nexus/config.py`, `src/nexus/db/schema.py:274-283`
- Create: `src/nexus/db/migrations/versions/0003_sync_state_watermark.py`, `src/nexus/sync/__init__.py`, `src/nexus/sync/state.py`
- Test: `tests/unit/test_config.py` (modificar), `tests/integration/sync/__init__.py`, `tests/integration/sync/test_state.py`

**Interfaces:**
- Produces:
  ```python
  # nexus.config.Settings (campos novos)
  bq_project: str | None = None
  bq_dataset: str = "nexus"
  bq_location: str = "US"
  bq_max_bytes_billed: int = 10_000_000_000

  # nexus.sync.state
  @dataclass(frozen=True)
  class Watermark:
      updated_at: datetime | None   # None nas append-only
      id: int                       # 0 = nada sincronizado; em account_devices é o account_id
      id2: int = 0                  # só account_devices: device_id
      # a comparação por tupla é montada a partir de spec.watermark:
      # ("id",) → (id,); ("updated_at","id") → (updated_at, id); três colunas → (updated_at, id, id2)

  @dataclass(frozen=True)
  class Snapshot:
      max_id: int
      at: datetime                  # NOW(6) do MySQL

  @dataclass(frozen=True)
  class SyncState:
      watermark: Watermark
      pending: Snapshot | None
      last_run_at: datetime | None
      rows_synced: int

  def read_state(conn: Connection, table: str) -> SyncState      # sem linha → marca zero, pending None
  def write_state(conn: Connection, table: str, *, watermark: Watermark,
                  pending: Snapshot | None, rows: int, now: datetime) -> None
      # upsert; rows_synced acumula (+= rows); last_run_at = now
  ```
- Colunas novas em `sync_state` (migration 0003 e `schema.py`):
  - `watermark_id2 BIGINT UNSIGNED NOT NULL DEFAULT 0`;
  - `pending_max_id BIGINT UNSIGNED NULL`;
  - `pending_at DATETIME(6) NULL`.

- [ ] **Step 1: Dependências.** `uv add google-cloud-bigquery pyarrow`. Se o mypy reclamar da falta de stubs do `pyarrow`, acrescente um override `ignore_missing_imports` para `pyarrow.*`, no mesmo formato do de `testcontainers.*`.
- [ ] **Step 2: Testes que falham.**
  - `tests/unit/test_config.py::test_bq_defaults` confere `bq_project is None`, `bq_dataset == "nexus"`, `bq_location == "US"` e `bq_max_bytes_billed == 10_000_000_000`.
  - Em `tests/integration/sync/test_state.py` (marcador `integration`, fixture `clean_db`):
    - `test_read_state_without_row_is_zero`: `read_state(conn, "transfers")` devolve `Watermark(None, 0, 0)`, `pending is None` e `rows_synced == 0`.
    - `test_write_then_read_roundtrip`: grava `Watermark(datetime(2026,1,2,3,4,5,678901), 7, 9)` com `Snapshot(42, datetime(2026,1,3))`; a leitura devolve exatamente o mesmo.
    - `test_rows_synced_accumulates`: duas gravações com `rows=10` e `rows=5` resultam em `rows_synced == 15`.
    - `test_pending_can_be_cleared`: gravar `pending=None` deixa `pending_max_id` e `pending_at` nulos.
- [ ] **Step 3: Rodar e ver falhar.** `uv run pytest tests/unit/test_config.py tests/integration/sync/test_state.py; echo "exit=$?"` → exit=1, com `ImportError` ou atributo ausente.
- [ ] **Step 4: Implementar.** Configurações em `Settings`, colunas em `schema.py`, migration 0003 (`down_revision = "0002"`, com `downgrade` que remove as 3 colunas) e `state.py` (upsert com `INSERT ... ON DUPLICATE KEY UPDATE`).
- [ ] **Step 5: Rodar e ver passar**, junto com o schema: `uv run pytest tests/unit/test_config.py tests/integration/sync tests/integration/test_schema.py; echo "exit=$?"` → exit=0.
- [ ] **Step 6: Commit.** `feat: sync_state com marca de três colunas e instantâneo pendente`

---

### Task 2: Catálogo das tabelas e extração em lotes para Parquet

**Files:**
- Create: `src/nexus/sync/catalog.py`, `src/nexus/sync/extract.py`
- Test: `tests/unit/sync/__init__.py`, `tests/unit/sync/test_catalog.py`, `tests/integration/sync/test_extract.py`

**Interfaces:**
- Consumes: `Watermark` (Task 1) e `nexus.db.schema.metadata`.
- Produces:
  ```python
  # nexus.sync.catalog
  class Kind(StrEnum): APPEND = "append"; MUTABLE = "mutable"

  @dataclass(frozen=True)
  class SyncTable:
      name: str
      kind: Kind
      key: tuple[str, ...]          # chave do MERGE
      watermark: tuple[str, ...]    # ("id",) | ("updated_at","id") | ("updated_at","account_id","device_id")
      money: tuple[str, ...]        # colunas somadas no checksum
      partition: str | None         # coluna de partição diária no BigQuery
      cluster: tuple[str, ...]
      columns: tuple[str, ...]      # todas, na ordem do metadata

  TABLES: dict[str, SyncTable]      # as 8 tabelas do design, nesta ordem:
      # customers, accounts, devices, customer_identifiers, account_devices,
      # transfers, ledger_entries, risk_alerts
  def get_table(name: str) -> SyncTable                  # nome desconhecido → ValueError
  def bq_type(column: sqlalchemy.Column[Any]) -> str     # "INT64" | "STRING" | "BYTES" | "TIMESTAMP"
  def arrow_schema(spec: SyncTable) -> pyarrow.Schema

  # nexus.sync.extract
  @dataclass(frozen=True)
  class Batch:
      path: Path
      rows: int
      last: Watermark               # marca da última linha do lote

  def extract(conn: Connection, spec: SyncTable, *, after: Watermark,
              until_id: int | None, cutoff: datetime | None,
              batch_size: int, max_rows: int | None, out_dir: Path) -> list[Batch]
  ```
- **Valores fixados pelo design:**

  | Tabela | `partition` | `cluster` |
  | --- | --- | --- |
  | `transfers` | `created_at` | `("source_account_id", "destination_account_id")` |
  | `ledger_entries` | `created_at` | `("account_id",)` |
  | demais | `None` | a própria chave |

  `money`:
  - `transfers` e `ledger_entries`: `("amount_cents",)`;
  - `accounts`: `("balance_cents",)`;
  - demais: `()`.
- **Mapeamento de tipos:**

  | Tipo MySQL | BigQuery | Arrow |
  | --- | --- | --- |
  | `BIGINT` / `INTEGER` | `INT64` | `int64` |
  | `VARCHAR` | `STRING` | `string` |
  | `DATETIME(6)` | `TIMESTAMP` | `timestamp("us", tz="UTC")` |
  | `BINARY(16)` | `STRING` (UUID canônico, `str(uuid.UUID(bytes=...))`) | `string` |
  | `BINARY(32)` | `BYTES` | `binary` |

  Qualquer outro tipo → `TypeError`, para que uma coluna nova não passe calada.
- **Regras do `extract`:**
  - append-only: `id > after.id` e, se `until_id` for dado, `id <= until_id`;
  - mutáveis: comparação por tupla `(colunas de spec.watermark) > (valores de after)` e `updated_at <= cutoff`;
  - ordena pela tupla da marca e lê lotes por keyset (nunca `OFFSET`);
  - para quando acaba ou ao atingir `max_rows`;
  - grava cada lote como `out_dir/<tabela>-<n>.parquet`;
  - sem linhas, devolve `[]`.

- [ ] **Step 1: Testes unitários que falham** (`test_catalog.py`):
  - `test_catalog_has_the_eight_tables_in_order`: `list(TABLES)` igual à ordem acima.
  - `test_kinds_and_watermarks`:
    - `transfers`, `ledger_entries`, `devices` e `customer_identifiers` são `APPEND` com `watermark == ("id",)`;
    - `account_devices` é `MUTABLE` com `("updated_at","account_id","device_id")` e `key == ("account_id","device_id")`.
  - `test_columns_match_metadata`: para cada tabela, `spec.columns` é igual às colunas de `metadata.tables[name]`.
  - `test_bq_types`: `transfers.public_id` → `STRING`, `devices.fingerprint_hash` → `BYTES`, `transfers.created_at` → `TIMESTAMP`, `accounts.balance_cents` → `INT64`.
  - `test_unknown_type_raises`: uma `Column("x", mysql.JSON())` gera `TypeError`.
  - `test_get_table_unknown`: `get_table("idempotency_keys")` gera `ValueError`.
- [ ] **Step 2: Testes de integração que falham** (`test_extract.py`, com `clean_db` e as factories existentes, `funded_account`):
  - `test_extract_append_in_batches`: 5 transferências e `batch_size=2` dão 3 lotes com 2, 2 e 1 linhas; os ids lidos dos Parquet são `[1..5]` em ordem; `batches[-1].last.id == 5`.
  - `test_extract_respects_after_and_until`: `after=Watermark(None, 2)` e `until_id=4` → ids `[3, 4]`.
  - `test_extract_max_rows_stops_early`: `max_rows=3` → 3 linhas, e `last.id == 3`.
  - `test_extract_mutable_ties_at_batch_boundary` (Review Focus 3): 5 contas com o **mesmo** `updated_at` (`UPDATE accounts SET status=status, updated_at='2026-01-01 00:00:00'` nas 5) e `batch_size=2` → as 5 contas exatamente uma vez cada.
  - `test_extract_mutable_cutoff`: uma conta com `updated_at` depois do `cutoff` fica de fora.
  - `test_extract_preserves_nulls_text_and_bytes` (Review Focus 1 e 5):
    - a conta `system` tem `customer_id` nulo no Parquet;
    - `rejection_reason` nulo continua nulo;
    - um cliente com `full_name = "Zoë Ångström 🚀"` volta igual;
    - `fingerprint_hash` volta com os mesmos 32 bytes;
    - `public_id` é a string UUID canônica.
  - `test_extract_empty_returns_no_batches`.
- [ ] **Step 3: Rodar e ver falhar.** `uv run pytest tests/unit/sync tests/integration/sync/test_extract.py; echo "exit=$?"` → exit=1.
- [ ] **Step 4: Implementar** `catalog.py` (derivado de `metadata`, com os valores fixados acima explícitos) e `extract.py` (`pyarrow.Table.from_pylist(rows, schema=arrow_schema(spec))` + `pyarrow.parquet.write_table`). As datas do MySQL chegam sem fuso e recebem `tzinfo=UTC` antes de virar Arrow.
- [ ] **Step 5: Rodar e ver passar** (mesmo comando, exit=0) e `uv run poe types; echo "exit=$?"` → exit=0.
- [ ] **Step 6: Commit.** `feat: catálogo das tabelas sincronizadas e extração em lotes para Parquet`

---

### Task 3: Interface `Warehouse`, SQL do `MERGE` e warehouse em memória

**Files:**
- Create: `src/nexus/sync/warehouse.py`, `src/nexus/sync/memory.py`
- Test: `tests/unit/sync/test_merge_sql.py`, `tests/unit/sync/test_memory_warehouse.py`

**Interfaces:**
- Consumes: `SyncTable`, `TABLES` e `Watermark`.
- Produces:
  ```python
  # nexus.sync.warehouse
  @dataclass(frozen=True)
  class MergeStats:
      inserted: int
      updated: int
      bytes_processed: int
      bytes_billed: int

  @dataclass(frozen=True)
  class Checksum:
      count: int
      key_sum: int          # soma de cada coluna da chave, somadas
      money_sum: int        # soma das colunas de `money` (0 se não houver)
      updated_sum: int      # soma de updated_at em microssegundos desde a época (0 nas append-only)

  class Warehouse(Protocol):
      def ensure_tables(self, specs: Sequence[SyncTable]) -> None: ...
      def load_staging(self, spec: SyncTable, run_id: str, files: Sequence[Path]) -> str: ...  # nome da staging
      def merge(self, spec: SyncTable, staging: str) -> MergeStats: ...
      def drop_staging(self, staging: str) -> None: ...
      def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum: ...
          # upto: append-only → id <= upto.id; mutáveis → tupla da marca <= upto; None → tudo

  def staging_name(spec: SyncTable, run_id: str) -> str   # f"_staging_{spec.name}_{run_id}"
  def merge_sql(spec: SyncTable, dataset: str, staging: str) -> str
  def checksum_sql(spec: SyncTable, dataset: str, upto: Watermark | None) -> str

  # nexus.sync.memory
  class InMemoryWarehouse:  # implementa Warehouse
      rows: dict[str, dict[tuple[Any, ...], dict[str, Any]]]   # tabela → chave → linha
      stagings: dict[str, list[dict[str, Any]]]
      merges: int                                               # quantos MERGE rodaram
  ```
- **Forma do `MERGE`** (o design define a semântica):
  - `USING (SELECT * FROM staging QUALIFY ROW_NUMBER() OVER (PARTITION BY <chave> ORDER BY <updated_at DESC, se mutável; senão a chave>) = 1) S`;
  - `ON` com a igualdade de todas as colunas da chave;
  - `WHEN NOT MATCHED THEN INSERT ROW`;
  - nas mutáveis, mais `WHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE SET` em todas as colunas fora da chave.
- **`checksum_sql`:** as somas são feitas como `BIGNUMERIC`, porque a soma de microssegundos de 1M linhas estoura `INT64`. O `updated_sum` usa `UNIX_MICROS(updated_at)`.
- **`InMemoryWarehouse`:**
  - lê os Parquet com `pyarrow.parquet.read_table(...).to_pylist()`;
  - aplica exatamente a semântica acima: dedup por chave com o maior `updated_at`; insere se não existe; nas mutáveis, atualiza se `updated_at` for maior;
  - `bytes_*` são sempre 0.

- [ ] **Step 1: Testes que falham.**
  - Em `test_merge_sql.py`:
    - `test_merge_append_inserts_only`: `merge_sql(TABLES["transfers"], "nexus", "_staging_transfers_x")` contém `` `nexus._staging_transfers_x` ``, `ON T.id = S.id` e `WHEN NOT MATCHED THEN INSERT ROW`, e **não** contém `WHEN MATCHED`.
    - `test_merge_mutable_updates_newer`: para `accounts`, contém `WHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE SET` e `QUALIFY ROW_NUMBER() OVER (PARTITION BY id ORDER BY updated_at DESC) = 1`.
    - `test_merge_composite_key`: para `account_devices`, contém `T.account_id = S.account_id AND T.device_id = S.device_id`.
    - `test_checksum_sql_uses_bignumeric_and_upto`: para `transfers` com `upto=Watermark(None, 10)`, contém `CAST(` + `AS BIGNUMERIC` e `id <= 10`.
  - Em `test_memory_warehouse.py` (Parquet gerados no teste com `arrow_schema`):
    - `test_load_and_merge_inserts`.
    - `test_merge_twice_does_not_duplicate`: a mesma staging carregada e mesclada 2 vezes dá a mesma contagem.
    - `test_merge_mutable_keeps_newest`: uma versão mais velha não sobrescreve a mais nova.
    - `test_staging_with_duplicate_keys_takes_newest`.
    - `test_checksum_counts_and_sums`: conferido com 3 linhas de valores conhecidos.
- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/unit/sync; echo "exit=$?"` → exit=1.
- [ ] **Step 3: Implementar** `warehouse.py` e `memory.py`.
- [ ] **Step 4: Rodar e ver passar** (exit=0) e `uv run poe types; echo "exit=$?"` → exit=0.
- [ ] **Step 5: Commit.** `feat: interface Warehouse, SQL do MERGE e warehouse em memória`

---

### Task 4: Orquestração `sync_table`, com trava, margem, staging, `MERGE` e estado

**Files:**
- Create: `src/nexus/sync/pipeline.py`
- Test: `tests/integration/sync/test_pipeline.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  ```python
  class SyncBusyError(Exception): ...            # trava ocupada (transitório na fila)
  class UnsafeLagError(ValueError): ...          # lag == 0 sem quiet_db

  @dataclass(frozen=True)
  class SyncResult:
      table: str
      rows: int              # linhas extraídas nesta execução
      merge: MergeStats | None   # None quando não houve linha
      watermark: Watermark   # marca gravada
      has_more: bool         # parou no max_rows com linhas restantes
      seconds: float

  def sync_table(engine: Engine, warehouse: Warehouse, spec: SyncTable, *,
                 lag: timedelta = timedelta(minutes=5), quiet_db: bool = False,
                 batch_size: int = 100_000, max_rows: int | None = None,
                 work_dir: Path | None = None) -> SyncResult
  ```
- **Algoritmo** (o design o determina, e aqui ele vira passos; o resto fica com o implementador):
  ```
  se lag == 0 e não quiet_db: UnsafeLagError
  numa conexão dedicada: SELECT GET_LOCK('nexus_sync:<tabela>', 0); se != 1 → SyncBusyError
  try:
    now = SELECT NOW(6);  state = read_state(...)
    APPEND:
      visible_max = SELECT COALESCE(MAX(id), 0)
      ripe = state.pending se pending.at <= now - lag, senão None
      se lag == 0: ripe = Snapshot(visible_max, now)     # banco parado: o instantâneo já está maduro
      batches = extract(after=state.watermark, until_id=visible_max, cutoff=None, max_rows=max_rows)
      last_read = batches[-1].last.id se batches, senão state.watermark.id
      se ripe: new_wm = min(ripe.max_id, max(last_read, state.watermark.id))
               pending = None se new_wm == ripe.max_id, senão ripe   # ainda falta ler até ripe.max_id
      senão:   new_wm = state.watermark.id
      se pending ficou None ou nunca houve: pending = Snapshot(visible_max, now) se visible_max > new_wm, senão None
      (um pending ainda não maduro é mantido; nunca é trocado por um mais novo)
    MUTABLE:
      cutoff = now - lag
      batches = extract(after=state.watermark, until_id=None, cutoff=cutoff, max_rows=max_rows)
      new_wm = batches[-1].last se batches, senão state.watermark;  pending = None
    se batches: staging = load_staging(...); stats = merge(...)
    write_state(watermark=new_wm, pending=pending, rows=len total, now=now)   # só depois do MERGE
    drop_staging(staging) (falha aqui só é registrada no log: a staging expira em 1 dia)
  finally: RELEASE_LOCK; apaga os Parquet temporários
  has_more = max_rows atingido com linhas restantes
  ```
  `run_id = uuid4().hex[:12]`.

- [ ] **Step 1: Testes que falham** (`test_pipeline.py`, com `clean_db`, `InMemoryWarehouse` e transferências por `post_transfer`, com `funded_account` da factory):
  - `test_first_sync_quiet_copies_everything`: `lag=0` e `quiet_db=True` copiam as 8 tabelas. O destino de cada tabela tem a mesma contagem que o MySQL, e a marca de `transfers` é igual ao `MAX(id)`.
  - `test_lag_zero_requires_quiet_db`: dá `UnsafeLagError` sem tocar no warehouse.
  - `test_rerun_without_changes_is_noop` (Review Focus 2): a 2ª execução tem `rows == 0` e `merge is None`, `warehouse.merges` não aumenta, `stagings` continua vazio e `last_run_at` avança.
  - `test_incremental_picks_new_rows_only`: depois da 1ª sincronização, 3 transferências novas, depois `lag=0`/`quiet_db`. A execução lê só as novas, e o destino fica com o total certo e sem duplicatas.
  - `test_out_of_order_commit_is_not_lost`: o cenário de `service.py`.
    - A conexão A abre uma transação e insere uma transferência (id N, mais as partidas), **sem commit**. A conexão B insere e confirma o id N+1.
    - Primeira execução, com `lag=timedelta(minutes=5)`: copia N+1. A marca **não** passa de `N-1`, e `pending.max_id == N+1`.
    - A confirma.
    - O teste "envelhece" o instantâneo com `UPDATE sync_state SET pending_at = pending_at - INTERVAL 10 MINUTE`.
    - Segunda execução: o destino tem N **e** N+1, e a marca é N+1.
  - `test_pending_is_not_replaced_by_newer_snapshot`: duas execuções seguidas com tráfego no meio e sem envelhecer mantêm o `pending.at` da primeira.
  - `test_failure_before_state_write_rereads_without_duplicates` (Review Focus 4): use `monkeypatch` em `nexus.sync.pipeline.write_state` para levantar `RuntimeError` uma vez.
    - A 1ª execução falha depois do `MERGE`, e a marca não mudou.
    - A 2ª execução passa, e o destino não tem duplicatas: contagem igual à do MySQL.
  - `test_lock_busy_raises`: com outra conexão segurando `GET_LOCK('nexus_sync:transfers', 0)`, dá `SyncBusyError`, e a marca não muda.
  - `test_max_rows_sets_has_more`: com 5 transferências e `max_rows=2`, `has_more is True`; após 3 execuções, tudo copiado e `has_more is False`.
  - `test_mutable_update_reaches_destination`: depois de sincronizar, uma transferência muda o `balance_cents` de 2 contas. Com `lag=0`/`quiet_db`, o destino tem o saldo novo.
- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/sync/test_pipeline.py; echo "exit=$?"` → exit=1.
- [ ] **Step 3: Implementar** `pipeline.py`. Log JSON por execução com `table`, `rows`, `batches`, `inserted`, `updated`, `bytes_processed`, `bytes_billed`, `seconds` e `watermark`, pelo logger `nexus.sync`.
- [ ] **Step 4: Rodar e ver passar** (exit=0) e `uv run poe types; echo "exit=$?"` → exit=0.
- [ ] **Step 5: Commit.** `feat: sincronização por tabela com margem de atraso, trava e MERGE idempotente`

---

### Task 5: Verificação `verify_table`

**Files:**
- Create: `src/nexus/sync/verify.py`
- Test: `tests/integration/sync/test_verify.py`

**Interfaces:**
- Consumes: `Checksum`, `Warehouse.checksum`, `read_state` e `SyncTable`.
- Produces:
  ```python
  @dataclass(frozen=True)
  class VerifyResult:
      table: str
      mysql: Checksum
      warehouse: Checksum
      @property
      def ok(self) -> bool       # mysql == warehouse

  def mysql_checksum(conn: Connection, spec: SyncTable, upto: Watermark) -> Checksum
  def verify_table(engine: Engine, warehouse: Warehouse, spec: SyncTable) -> VerifyResult
      # upto = marca gravada em sync_state; as duas pontas filtram até ela
  ```
- **`mysql_checksum`:**
  - somas com `SUM(...)` (o MySQL devolve `DECIMAL` para `BIGINT`), convertidas para `int` em Python;
  - `updated_sum` com `TIMESTAMPDIFF(MICROSECOND, '1970-01-01 00:00:00', updated_at)`;
  - mesmo filtro de marca do `Warehouse.checksum`.

- [ ] **Step 1: Testes que falham** (com `clean_db` e uma sincronização `lag=0`/`quiet_db` feita antes):
  - `test_verify_ok_after_sync`: as 8 tabelas dão `ok`.
  - `test_verify_detects_missing_row`: apagar uma linha de `warehouse.rows["transfers"]` faz `ok is False`, com `count` diferente.
  - `test_verify_detects_duplicate`: inserir no warehouse uma cópia com chave nova e o mesmo conteúdo faz `ok is False`.
  - `test_verify_detects_stale_update`: mudar no MySQL o `status` de um cliente, ajustando a marca para incluí-lo **sem** sincronizar (`write_state` com a marca nova), faz `ok is False`, com só `updated_sum` diferente.
  - `test_verify_append_ignores_rows_past_watermark`: transferências novas no MySQL depois da sincronização não fazem o `verify` de `transfers` falhar.
- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/sync/test_verify.py; echo "exit=$?"` → exit=1.
- [ ] **Step 3: Implementar** `verify.py`.
- [ ] **Step 4: Rodar e ver passar** (exit=0).
- [ ] **Step 5: Commit.** `feat: verificação por contagem e checksum entre MySQL e warehouse`

---

### Task 6: CLI `nexus sync` e job `sync` na fila

**Files:**
- Create: `src/nexus/sync/bigquery.py` (só `make_warehouse` e um esqueleto de `BigQueryWarehouse`, completado na Task 7)
- Modify: `src/nexus/cli.py`, `src/nexus/jobs/handlers.py`
- Test: `tests/integration/sync/test_cli.py`, `tests/integration/jobs/test_handlers.py` (acrescentar)

**Interfaces:**
- Consumes: `sync_table`, `verify_table`, `SyncBusyError`, `UnsafeLagError`, `TABLES`, `get_table`, `read_state`, `enqueue` e `enqueue_many`.
- Produces:
  ```python
  # nexus.sync.bigquery
  class MissingProjectError(RuntimeError): ...
  def make_warehouse(settings: Settings) -> Warehouse
      # sem settings.bq_project → MissingProjectError("defina NEXUS_BQ_PROJECT ...");
      # nunca lê o projeto padrão do gcloud

  # nexus.jobs.handlers
  SYNC = "sync"
  SYNC_JOB_MAX_ROWS = 200_000
  def sync_jobs(tables: Sequence[str]) -> list[tuple[str, dict[str, str]]]   # um por tabela
  ```
- **Comandos** (`sync_app = typer.Typer(...)`, registrado como `sync`):

  | Comando | O que faz |
  | --- | --- |
  | `nexus sync init` | `warehouse.ensure_tables(TABLES.values())`, e imprime o dataset |
  | `nexus sync run [--table T]... [--lag 5m] [--quiet-db] [--batch-size N]` | tabelas na ordem de `TABLES`; uma linha por tabela (`<tabela>: <rows> linhas, marca <...>, <bytes> bytes, <s> s`); `SyncBusyError` → `<tabela>: ocupada, pulada` e segue |
  | `nexus sync verify [--table T]...` | uma linha por tabela, `ok` ou `DIVERGENTE`, com os 4 números das duas pontas; exit 1 se alguma divergir |
  | `nexus sync status` | da `sync_state`: tabela, marca, pending, `last_run_at`, `rows_synced` |
  | `nexus jobs enqueue sync [--table T]...` | um job por tabela, e imprime quantos |

- **`--lag`:** aceita `0`, `<n>s`, `<n>m` e `<n>h`. Valor inválido dá exit 2 com a mensagem do Typer. `UnsafeLagError` dá exit 1 com `--lag 0 exige --quiet-db (nenhuma escrita em andamento)`. `MissingProjectError` dá exit 1 com a mensagem, sem traceback. Tabela desconhecida dá exit 1.
- **Handler `sync`:**
  - payload `{"table": <nome>}`; outra chave ou tabela desconhecida → `InvalidJobError`;
  - roda `sync_table(..., max_rows=SYNC_JOB_MAX_ROWS)`;
  - se `has_more`, enfileira outro job `sync` da mesma tabela com `run_after=utc_now()`;
  - `SyncBusyError` se propaga (transitório: a fila repete com backoff);
  - o warehouse vem de `make_warehouse(get_settings())`, por uma função de módulo `_warehouse()` que os testes trocam com `monkeypatch`.

- [ ] **Step 1: Testes que falham.**
  - `test_cli.py`, com `CliRunner`, `NEXUS_DATABASE_URL` apontando para o container e `monkeypatch` de `nexus.cli.make_warehouse` devolvendo um `InMemoryWarehouse` compartilhado:
    - `test_sync_run_quiet_then_verify_ok`;
    - `test_sync_run_lag_zero_without_quiet_exits_1`;
    - `test_sync_without_project_exits_1_without_traceback`: sem o `monkeypatch`, com `NEXUS_BQ_PROJECT=""` no ambiente (o `.env` local pode ter o valor depois da Task 10, e a variável de ambiente vence o `.env`). `make_warehouse` trata string vazia como ausente. A saída contém `NEXUS_BQ_PROJECT` e não contém `Traceback`;
    - `test_sync_run_reports_busy_table_and_continues`;
    - `test_sync_status_lists_watermarks`;
    - `test_verify_exits_1_on_divergence`;
    - `test_enqueue_sync_creates_one_job_per_table`: 8 jobs, ou 1 com `--table transfers`.
  - `test_handlers.py`:
    - `test_sync_handler_rejects_unknown_table`: `InvalidJobError`;
    - `test_sync_handler_reenqueues_when_has_more`: com `SYNC_JOB_MAX_ROWS` trocado por 2 via `monkeypatch` e 5 transferências, o handler deixa outro job `sync` de `transfers` na fila;
    - `test_worker_runs_sync_jobs_until_done`: `Worker(..., until_empty)` termina com o destino completo;
    - `test_sync_handler_busy_is_transient`: o job volta para `queued` com `attempts == 1`.
- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/sync/test_cli.py tests/integration/jobs/test_handlers.py; echo "exit=$?"` → exit=1.
- [ ] **Step 3: Implementar** a CLI, o handler e `make_warehouse`. Por enquanto, `BigQueryWarehouse` levanta `NotImplementedError` em cada método.

  **Atenção para não mudar o comportamento da fila:** nos jobs da fila, o lag padrão de 5 min vale sempre, e o handler nunca usa `quiet_db`.
- [ ] **Step 4: Rodar e ver passar.** O mesmo comando dá exit=0, e depois `uv run poe check; echo "exit=$?"` também.
- [ ] **Step 5: Commit.** `feat: comandos nexus sync e job sync na fila`

---

### Task 7: `BigQueryWarehouse` real e testes com o marcador `bigquery`

Escrita antes da pausa e **executada contra o BigQuery real só na Task 10**.

**Files:**
- Modify: `src/nexus/sync/bigquery.py`, `pyproject.toml` (marcador)
- Test: `tests/integration/sync/test_bigquery.py`

**Interfaces:**
- Consumes: `Warehouse`, `merge_sql`, `checksum_sql`, `arrow_schema`, `bq_type` e `Settings`.
- Produces: `BigQueryWarehouse(client: bigquery.Client, dataset: str, location: str, max_bytes_billed: int)`, que implementa `Warehouse`. `make_warehouse` passa a construí-lo com `bigquery.Client(project=settings.bq_project, location=settings.bq_location)`.
- **Regras:**
  - `ensure_tables` cria o dataset (`exists_ok=True`, com `location`) e cada tabela com schema `SchemaField(name, bq_type(col), mode="NULLABLE"|"REQUIRED")`, conforme a anulabilidade no `metadata`;
  - `TimePartitioning(DAY, field=spec.partition)` quando houver partição;
  - `clustering_fields=list(spec.cluster)`;
  - idempotente: uma tabela existente não é recriada;
  - `load_staging` usa `client.load_table_from_file(arquivo, staging, job_config=LoadJobConfig(source_format=PARQUET, write_disposition=WRITE_APPEND, schema=...))` para cada arquivo, e define `expires = agora + 1 dia` na staging;
  - `merge` e `checksum` usam `QueryJobConfig(maximum_bytes_billed=...)`;
  - `MergeStats` vem de `job.dml_stats` (`inserted_row_count`, `updated_row_count`), `job.total_bytes_processed` e `job.total_bytes_billed`;
  - `drop_staging` usa `delete_table(not_found_ok=True)`.
- **Marcador:** em `pyproject.toml`, `markers` ganha `"bigquery: precisa de NEXUS_BQ_PROJECT e credenciais GCP"`. O módulo de teste usa `pytestmark = [pytest.mark.integration, pytest.mark.bigquery, pytest.mark.skipif(not get_settings().bq_project, reason="sem NEXUS_BQ_PROJECT")]`. Assim o projeto pode vir do `.env`, igual ao resto da configuração.

- [ ] **Step 1: Testes** (`test_bigquery.py`, num dataset descartável `nexus_test_<uuid8>`, apagado no teardown com `delete_contents=True`):
  - `test_bq_end_to_end_tiny`: gera o perfil `tiny` com `load_dataset`, roda `ensure_tables` 2 vezes sem erro, `sync_table` das 8 tabelas com `lag=0`/`quiet_db` e `verify_table` das 8; todas `ok`.
  - `test_bq_rerun_no_duplicates`: uma 2ª sincronização com `quiet_db` e `verify` continua `ok`, com `rows == 0` em todas.
  - `test_bq_mutable_update`: muda o saldo por `post_transfer`, sincroniza e verifica.
  - `test_bq_merge_reports_bytes`: o `MergeStats.bytes_processed` do primeiro `MERGE` de `transfers` é maior que 0.
- [ ] **Step 2: Rodar sem projeto e ver pular.** `uv run pytest tests/integration/sync/test_bigquery.py -rs; echo "exit=$?"` → exit=0, com os 4 testes `SKIPPED` e o motivo `sem NEXUS_BQ_PROJECT`. Ainda não existe projeto. Ver esses testes falharem e passarem fica para a Task 10.
- [ ] **Step 3: Implementar** `BigQueryWarehouse`.
- [ ] **Step 4: Verificação.** `uv run poe check; echo "exit=$?"` → exit=0. A CI continua sem GCP.
- [ ] **Step 5: Commit.** `feat: BigQueryWarehouse com load jobs, MERGE e maximum_bytes_billed`

---

### Task 8: ADR-007 e guia de setup do GCP

**Files:**
- Create: `docs/adr/007-sync-incremental-por-marca-dagua.md`, `docs/gcp-setup.md`
- Modify: `docs/adr/003-ledger-partidas-dobradas.md` (a ressalva da marca d'água passa a apontar para o ADR-007), `.env.example`

- [ ] **Step 1: ADR-007** (formato do ADR-006: título, `**Status:** aceito · **Data:** 2026-11-23`, Contexto, Decisão, Consequências e Alternativas). Ele precisa cobrir:
  - marca por `id` e por `(updated_at, ...)`;
  - a margem sobre o `NOW(6)` do MySQL, com o instantâneo pendente, e por que o `created_at` de `transfers` não serve (relógio da aplicação, lido antes das travas);
  - a premissa da duração das transações e o que a quebra;
  - o `MERGE` idempotente e a marca só depois do sucesso;
  - a trava por tabela (e por que aqui `GET_LOCK` serve, ao contrário do ADR-006);
  - exclusões não propagadas;
  - o `verify` só com o banco parado;
  - alternativas: CDC por binlog (Debezium, Datastream) como evolução, streaming inserts, Cloud Storage e janela em ids.
- [ ] **Step 2: `docs/gcp-setup.md`**, com os comandos:
  - `gcloud config configurations create nexus`, `gcloud auth login`;
  - `gcloud projects create <id>` (ou pelo console);
  - vincular o faturamento (`gcloud billing projects link`);
  - `gcloud services enable bigquery.googleapis.com`;
  - o alerta de orçamento de US$ 5 (`gcloud billing budgets create --billing-account=... --display-name=nexus --budget-amount=5USD --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0`);
  - `gcloud auth application-default login`;
  - as variáveis `NEXUS_BQ_*`;
  - `uv run nexus sync init`.

  Um aviso no topo: nunca rodar sem `NEXUS_BQ_PROJECT` e conferir `gcloud config configurations list`. O arquivo também diz como apagar tudo (`bq rm -r -d <projeto>:nexus`, ou desligar o projeto).
- [ ] **Step 3: `.env.example`** ganha `NEXUS_BQ_PROJECT=` (vazio), `NEXUS_BQ_DATASET=nexus` e `NEXUS_BQ_LOCATION=US`, com um comentário apontando para `docs/gcp-setup.md`.
- [ ] **Step 4: Verificação.** `uv run poe check; echo "exit=$?"` → exit=0.
- [ ] **Step 5: Commit.** `docs: ADR-007 e guia de setup do GCP`

---

### Task 9: ⏸ Pausa — o usuário cria o projeto GCP

Não há código nesta task. Pare e peça ao usuário que siga `docs/gcp-setup.md` até "vincular o faturamento": criar o projeto e ligar o faturamento exigem a conta de cobrança dele. Peça o id do projeto e o id da conta de cobrança.

**Não continue sem a resposta.** Nada da Task 10 roda contra um projeto que não seja o informado.

---

### Task 10: Setup no projeto, testes contra o BigQuery real e sincronização do `medium`

**Files:**
- Create: `docs/results/sync.md`
- Modify: `README.md`; o código só muda se algum teste real falhar, e cada correção ganha um teste

- [ ] **Step 1: Setup com o usuário**, seguindo `docs/gcp-setup.md`:
  - configuração `nexus` do `gcloud`, API do BigQuery e alerta de orçamento;
  - ADC: o login no navegador o usuário faz com `! gcloud auth application-default login`;
  - `.env` local com `NEXUS_BQ_PROJECT=<id informado>`;
  - conferir com `gcloud config configurations list` que a configuração ativa é `nexus`.
- [ ] **Step 2: Ver um teste real falhar uma vez.** Rode `uv run pytest tests/integration/sync/test_bigquery.py -k end_to_end; echo "exit=$?"` com `NEXUS_BQ_MAX_BYTES_BILLED=1`. Deve dar exit=1 por limite de bytes, o que prova que o limite está ligado. Depois rode sem a variável: exit=0.
- [ ] **Step 3: Todos os testes reais.** `uv run pytest -m bigquery; echo "exit=$?"` → exit=0. Se algo do SQL real divergir do falso, corrija em `warehouse.py`/`bigquery.py`, com teste (o unitário do texto do SQL também é atualizado), e faça o commit `fix: ...`.
- [ ] **Step 4: Sincronização do `medium`** (banco local com o perfil `medium`: `uv run nexus seed --profile medium --strategy load-data --reset`):
  1. `nexus sync init`.
  2. Com a API e os workers parados, `nexus sync run --lag 0 --quiet-db`. Anote linhas, segundos e bytes por tabela.
  3. Suba a API, faça ~20 transferências pelo `POST /transfers` e pare a API. Rode `nexus sync run --lag 0 --quiet-db`: só as novas, e as contas afetadas.
  4. Rode `nexus sync run --lag 0 --quiet-db` de novo: 0 linhas em todas as tabelas.
  5. `nexus sync verify`: todas `ok`.
  6. `nexus jobs enqueue sync`, depois `nexus worker --until-empty`: os jobs terminam `succeeded`.
- [ ] **Step 5: `docs/results/sync.md`.**
  - Cabeçalho do ambiente: MySQL, perfil, região, data e commit.
  - Uma tabela por etapa (carga inicial, incremental e reexecução), com linhas, segundos, bytes processados e bytes cobrados por tabela.
  - A saída do `verify`.
  - O total de bytes cobrados da fase, comparado com o 1 TiB gratuito.
  - Uma nota honesta do que **não** foi medido: tráfego concorrente durante a sincronização, e o perfil `large` (se não rodar).
- [ ] **Step 6: README.**
  - Seção "Camada analítica (BigQuery)": o fluxo em 4 linhas, os comandos, o link para `docs/gcp-setup.md`, `docs/results/sync.md` e o ADR-007.
  - A tabela de ADRs ganha o 007.
  - "Próximas fases" perde a Fase 5.
- [ ] **Step 7: Verificação final.** `uv run poe check; echo "exit=$?"` → exit=0, e `uv run pytest -m bigquery; echo "exit=$?"` → exit=0.
- [ ] **Step 8: Commit.** `docs: resultados da sincronização com o BigQuery e README da fase 5`
