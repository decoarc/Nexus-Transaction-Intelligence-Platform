# Fase 1 — Fundação: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ambiente reproduzível (Docker + CI), schema MySQL completo com migrations e um gerador determinístico de dados sintéticos que carrega o banco com cenários de fraude registrados como *ground truth*.

**Architecture:** Pacote Python `nexus` em layout `src/`. O schema é declarado uma única vez em SQLAlchemy Core (`MetaData`) e materializado por uma migration Alembic escrita à mão; `alembic check` garante que os dois não divergem. O gerador é puro (seed → linhas em memória, dia a dia) e separado do loader (linhas → MySQL em lotes), o que permite testar o determinismo sem banco.

**Tech Stack:** Python 3.12, uv, SQLAlchemy 2.0 (Core), Alembic, PyMySQL + cryptography, pydantic-settings, Typer, poethepoet (tarefas), pytest, Testcontainers (MySQL), Hypothesis, Ruff, mypy (strict), MySQL 8.4, Docker Compose, GitHub Actions.

**Spec:** `spec.md` (v0.2) — seções 3, 4, 5, 6 (Módulo A), 7, 8 e 11 (Fase 1).

## Global Constraints

- Python `>=3.12`; MySQL `8.4` (imagem `mysql:8.4`), engine InnoDB, charset `utf8mb4`, collation `utf8mb4_0900_ai_ci`.
- Dinheiro sempre em `BIGINT` centavos (campos `*_cents`); nunca `FLOAT`/`DECIMAL` em Python — `int`.
- Timestamps `DATETIME(6)` em UTC; no Python, `datetime` *aware* em UTC na fronteira, *naive* UTC no banco.
- PKs `BIGINT UNSIGNED AUTO_INCREMENT`; IDs públicos `BINARY(16)` (UUID) só em `customers`, `accounts`, `transfers`.
- Dados pessoais de vínculo só como HMAC-SHA256 (`BINARY(32)`) com *pepper* vindo de `NEXUS_PII_PEPPER`.
- Testes de integração sempre contra MySQL real (Testcontainers), nunca SQLite.
- Sem Redis/Celery/Kafka. Sem `make` (o ambiente de desenvolvimento é Windows): tarefas via `poethepoet` → `uv run poe <tarefa>`.
- Verificação (regra do usuário): rodar `ruff`, `mypy`, `pytest` **sem** prefixo `rtk`; a verdade é o exit code (`cmd; echo "exit=$?"`). Toda verificação nova deve ser vista falhando uma vez.
- Commits com `rtk git ...`.

## Ajuste à spec decidido neste plano

`transfers` é *append-only* (a sync da Fase 5 usa `id` como marca d'água), portanto **não existe estado `pending` persistido**: a transferência é inserida já como `posted` ou `rejected`, na mesma transação das partidas. Atualizar a spec §5.2 e §6 (Módulo B) na Task 3.

## Review Focus

1. **Determinismo real entre processos:** mesma seed com `PYTHONHASHSEED` diferente deve gerar exatamente os mesmos dados (iteração sobre `set`/`dict` de hash quebraria isso) → teste na Task 5.
2. **Carregar sobre banco não vazio:** rodar o seed duas vezes não pode misturar/duplicar dados; sem `--reset` deve recusar com mensagem clara, inclusive após uma carga interrompida → teste na Task 8.
3. **Fuso horário e microssegundos:** um `datetime` UTC com microssegundos deve voltar idêntico do MySQL mesmo com `time_zone` de sessão diferente de UTC → teste na Task 3.
4. **Unicode de 4 bytes:** nomes com acentos e emoji (`"João Ñúñez 😀"`) devem fazer round-trip sem `?` nem erro → teste na Task 3.
5. **Configuração incoerente:** um perfil com menos clientes do que os cenários exigem deve falhar cedo com `ValueError` explicativo, não gerar ground truth incompleto → teste na Task 7.

---

## Estrutura de arquivos

```
pyproject.toml                      # deps, ruff, mypy, pytest, tarefas poe
docker-compose.yml                  # mysql:8.4 + healthcheck
docker/mysql/conf.d/nexus.cnf       # utf8mb4, local_infile, time_zone UTC
.env.example
alembic.ini
README.md
.github/workflows/ci.yml
docs/adr/001-mysql-fonte-da-verdade.md
docs/adr/002-dinheiro-em-centavos.md
docs/adr/003-ledger-partidas-dobradas.md
src/nexus/__init__.py
src/nexus/config.py                 # Settings
src/nexus/db/engine.py              # create_engine configurado
src/nexus/db/schema.py              # MetaData + todas as tabelas
src/nexus/db/invariants.py          # verificações do ledger (SQL)
src/nexus/db/migrations/env.py
src/nexus/db/migrations/versions/0001_initial_schema.py
src/nexus/pii.py                    # hash de identificadores
src/nexus/generator/__init__.py
src/nexus/generator/config.py       # GeneratorConfig + perfis
src/nexus/generator/rows.py         # dataclasses de linha (uma por tabela)
src/nexus/generator/entities.py     # clientes, contas, dispositivos
src/nexus/generator/scenarios.py    # cenários suspeitos plantados
src/nexus/generator/transfers.py    # funding, ruído legítimo, ledger
src/nexus/generator/dataset.py      # orquestra tudo → Dataset
src/nexus/generator/loader.py       # Dataset → MySQL em lotes
src/nexus/cli.py                    # `nexus seed`
tests/conftest.py                   # container MySQL, engine, limpeza
tests/unit/...
tests/integration/...
```

---

### Task 1: Esqueleto do projeto e configuração

**Files:**
- Create: `pyproject.toml`, `.env.example`, `README.md`, `src/nexus/__init__.py`, `src/nexus/config.py`
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Produces: `nexus.config.Settings` (pydantic-settings, prefixo `NEXUS_`) com `database_url: str` (default `mysql+pymysql://nexus:nexus@127.0.0.1:3306/nexus`) e `pii_pepper: SecretStr` (obrigatório, mínimo 16 caracteres); `get_settings() -> Settings` (cacheado com `functools.lru_cache`).

- [ ] **Step 1: Criar `pyproject.toml` com uv**

`uv init --package --name nexus --python 3.12`, depois `uv add sqlalchemy>=2.0 alembic pymysql cryptography pydantic-settings typer` e `uv add --dev pytest testcontainers[mysql] hypothesis ruff mypy poethepoet`. Configurar:
- `[tool.ruff]` `line-length = 100`, `target-version = "py312"`, regras `E,F,I,UP,B,SIM,RUF`.
- `[tool.mypy]` `strict = true`, `files = ["src", "tests"]`.
- `[tool.pytest.ini_options]` `testpaths = ["tests"]`, `markers = ["integration: precisa de Docker"]`, `addopts = "-ra --strict-markers"`.
- `[tool.poe.tasks]`: `lint = "ruff check ."`, `fmt-check = "ruff format --check ."`, `types = "mypy"`, `test = "pytest"`, `test-unit = "pytest -m 'not integration'"`, `migrate = "alembic upgrade head"`, `seed = "nexus seed --profile small --reset"`, `check = ["lint", "fmt-check", "types", "test"]`.
- `[project.scripts]` `nexus = "nexus.cli:app"`.

- [ ] **Step 2: Escrever o teste que falha**

```python
def test_settings_reads_env(monkeypatch):
    monkeypatch.setenv("NEXUS_DATABASE_URL", "mysql+pymysql://u:p@h:1/db")
    monkeypatch.setenv("NEXUS_PII_PEPPER", "x" * 16)
    s = Settings()
    assert s.database_url == "mysql+pymysql://u:p@h:1/db"
    assert s.pii_pepper.get_secret_value() == "x" * 16

def test_short_pepper_is_rejected(monkeypatch):
    monkeypatch.setenv("NEXUS_PII_PEPPER", "curto")
    with pytest.raises(ValidationError):
        Settings()
```

- [ ] **Step 3: Rodar e ver falhar** — `uv run pytest tests/unit/test_config.py -v` → FAIL (`ImportError`).
- [ ] **Step 4: Implementar `Settings` e `get_settings` em `src/nexus/config.py`**; `.env.example` com as duas variáveis (pepper de exemplo marcado como "trocar").
- [ ] **Step 5: Rodar e ver passar** — mesmo comando → PASS. Rodar `uv run ruff check .; echo "exit=$?"` e `uv run mypy; echo "exit=$?"` → `exit=0`.
- [ ] **Step 6: README mínimo** — pré-requisitos (Docker, uv), `docker compose up -d`, `uv sync`, `uv run poe migrate`, `uv run poe seed`, `uv run poe check`.
- [ ] **Step 7: Commit** — `rtk git add .gitignore spec.md pyproject.toml uv.lock .env.example README.md src tests && rtk git commit -m "chore: scaffold do projeto com uv, ruff, mypy e pytest"`

---

### Task 2: MySQL no Docker e fixture de testes

**Files:**
- Create: `docker-compose.yml`, `docker/mysql/conf.d/nexus.cnf`, `src/nexus/db/__init__.py`, `src/nexus/db/engine.py`, `tests/conftest.py`
- Test: `tests/integration/test_engine.py`

**Interfaces:**
- Consumes: `get_settings()` (Task 1).
- Produces: `nexus.db.engine.make_engine(url: str) -> sqlalchemy.Engine` (`pool_pre_ping=True`, `connect_args={"init_command": "SET time_zone = '+00:00'"}`, `future` padrão do 2.0). Fixtures em `tests/conftest.py`: `mysql_url` (session; sobe `MySqlContainer("mysql:8.4")` com o `nexus.cnf` montado, usuário `nexus`), `engine` (session; roda `alembic upgrade head` quando a Task 3 existir), `clean_db` (function; `TRUNCATE` em todas as tabelas de `metadata.sorted_tables` invertido, com `FOREIGN_KEY_CHECKS=0`).

- [ ] **Step 1: `docker-compose.yml`** — serviço `mysql` (`mysql:8.4`), porta `3306:3306`, env `MYSQL_DATABASE=nexus`, `MYSQL_USER=nexus`, `MYSQL_PASSWORD=nexus`, `MYSQL_ROOT_PASSWORD=root`, volume nomeado `mysql-data`, `./docker/mysql/conf.d:/etc/mysql/conf.d:ro`, healthcheck `mysqladmin ping -h 127.0.0.1` a cada 5s.
- [ ] **Step 2: `nexus.cnf`** — `character-set-server=utf8mb4`, `collation-server=utf8mb4_0900_ai_ci`, `default-time-zone='+00:00'`, `local_infile=1`, `sql_mode` padrão do 8.4 (estrito, não alterar).
- [ ] **Step 3: Escrever o teste que falha**

```python
pytestmark = pytest.mark.integration

def test_server_is_mysql_84_strict_utf8mb4(engine):
    with engine.connect() as c:
        version = c.scalar(text("SELECT VERSION()"))
        sql_mode = c.scalar(text("SELECT @@SESSION.sql_mode"))
        charset = c.scalar(text("SELECT @@character_set_server"))
        tz = c.scalar(text("SELECT @@SESSION.time_zone"))
    assert version.startswith("8.4")
    assert "STRICT_TRANS_TABLES" in sql_mode
    assert charset == "utf8mb4"
    assert tz == "+00:00"
```

- [ ] **Step 4: Rodar e ver falhar** — `uv run pytest tests/integration/test_engine.py -v` → FAIL (fixture inexistente).
- [ ] **Step 5: Implementar `make_engine` e as fixtures.** Nesta task a fixture `engine` ainda não migra.
- [ ] **Step 6: Rodar e ver passar** → PASS. Também `docker compose up -d` e conferir `docker compose ps` com status `healthy`.
- [ ] **Step 7: Commit** — `feat: mysql 8.4 via docker compose e fixture testcontainers`

---

### Task 3: Schema, migration inicial e ADRs

**Files:**
- Create: `src/nexus/db/schema.py`, `alembic.ini`, `src/nexus/db/migrations/env.py`, `src/nexus/db/migrations/script.py.mako`, `src/nexus/db/migrations/versions/0001_initial_schema.py`, `docs/adr/001-mysql-fonte-da-verdade.md`, `docs/adr/002-dinheiro-em-centavos.md`, `docs/adr/003-ledger-partidas-dobradas.md`
- Modify: `tests/conftest.py` (fixture `engine` passa a rodar `alembic upgrade head`), `spec.md` (§5.2 e §6 Módulo B: remover `pending`)
- Test: `tests/integration/test_schema.py`

**Interfaces:**
- Consumes: `make_engine` (Task 2).
- Produces: `nexus.db.schema.metadata: MetaData` e um objeto `Table` por tabela, exportados com os mesmos nomes das tabelas (`customers`, `accounts`, ...). Todas as tasks seguintes referenciam colunas por estes nomes.

Tabelas (todas com `created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)`; as marcadas com † também têm `updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)` e índice `(updated_at, id)` para a sync):

| Tabela | Colunas e restrições |
|---|---|
| `customers` † | `id`, `public_id BINARY(16) UNIQUE`, `full_name VARCHAR(120) NOT NULL` |
| `customer_identifiers` | `id`, `customer_id FK`, `type VARCHAR(16)` CHECK em (`phone`,`email`,`address`,`ip`), `value_hash BINARY(32)`; UNIQUE (`customer_id`,`type`,`value_hash`); INDEX (`type`,`value_hash`) |
| `accounts` † | `id`, `public_id BINARY(16) UNIQUE`, `customer_id FK NULL`, `kind VARCHAR(16)` CHECK (`customer`,`system`), `status VARCHAR(16)` CHECK (`active`,`frozen`,`closed`) default `active`, `balance_cents BIGINT NOT NULL DEFAULT 0`, `version INT UNSIGNED NOT NULL DEFAULT 0`; CHECK `kind = 'system' OR customer_id IS NOT NULL`; CHECK `kind = 'system' OR balance_cents >= 0` |
| `devices` | `id`, `fingerprint_hash BINARY(32) UNIQUE`, `platform VARCHAR(16)` CHECK (`android`,`ios`,`web`) |
| `account_devices` † | PK (`account_id`,`device_id`), ambos FK; `first_seen_at`, `last_seen_at DATETIME(6) NOT NULL`; INDEX (`device_id`,`account_id`) |
| `transfers` | `id`, `public_id BINARY(16) UNIQUE`, `source_account_id FK`, `destination_account_id FK`, `amount_cents BIGINT NOT NULL` CHECK `> 0`, `status VARCHAR(16)` CHECK (`posted`,`rejected`), `rejection_reason VARCHAR(64) NULL`, `created_at` sem default (vem do gerador/API); CHECK `source_account_id <> destination_account_id`; CHECK `(status = 'rejected') = (rejection_reason IS NOT NULL)`; INDEX (`source_account_id`,`created_at`), (`destination_account_id`,`created_at`), (`created_at`) |
| `ledger_entries` | `id`, `transfer_id FK`, `account_id FK`, `amount_cents BIGINT NOT NULL` CHECK `<> 0`; UNIQUE (`transfer_id`,`account_id`); INDEX (`account_id`,`id`) |
| `idempotency_keys` | `id`, `idem_key VARCHAR(128) UNIQUE`, `request_hash BINARY(32)`, `transfer_id FK NULL`, `response_status SMALLINT NULL`, `response_body JSON NULL`, `expires_at DATETIME(6) NOT NULL`; INDEX (`expires_at`) |
| `risk_rules` | `id`, `code VARCHAR(48)`, `version INT UNSIGNED`, `description VARCHAR(255)`, `params JSON NOT NULL`, `is_active BOOL NOT NULL DEFAULT TRUE`; UNIQUE (`code`,`version`) |
| `risk_alerts` † | `id`, `rule_id FK`, `account_id FK`, `window_start`, `window_end DATETIME(6) NOT NULL`, `severity VARCHAR(8)` CHECK (`low`,`medium`,`high`), `status VARCHAR(16)` CHECK (`open`,`investigating`,`dismissed`,`confirmed`) default `open`; UNIQUE (`rule_id`,`account_id`,`window_start`) |
| `alert_evidence` | `id`, `alert_id FK`, `evidence_type VARCHAR(16)` CHECK (`transfer`,`account`,`device`,`identifier`,`path`), `ref_id BIGINT UNSIGNED NULL`, `details JSON NULL`; INDEX (`alert_id`) |
| `analysis_jobs` † | `id`, `job_type VARCHAR(48)`, `payload JSON NOT NULL`, `status VARCHAR(16)` CHECK (`queued`,`running`,`succeeded`,`failed`,`dead`) default `queued`, `attempts INT UNSIGNED DEFAULT 0`, `max_attempts INT UNSIGNED DEFAULT 5`, `run_after DATETIME(6) NOT NULL`, `locked_by VARCHAR(64) NULL`, `locked_at DATETIME(6) NULL`, `last_error TEXT NULL`; INDEX (`status`,`run_after`,`id`) |
| `sync_state` | `table_name VARCHAR(64) PK`, `watermark_updated_at DATETIME(6) NULL`, `watermark_id BIGINT UNSIGNED NOT NULL DEFAULT 0`, `last_run_at DATETIME(6) NULL`, `rows_synced BIGINT UNSIGNED NOT NULL DEFAULT 0` |
| `ground_truth_cases` | `id`, `case_type VARCHAR(24)` CHECK (`cycle`,`smurfing`,`burst`,`shared_device`,`shared_identifier`), `seed BIGINT NOT NULL`, `window_start`, `window_end DATETIME(6) NOT NULL`, `description VARCHAR(255)` |
| `ground_truth_case_accounts` | PK (`case_id`,`account_id`), ambos FK; `role VARCHAR(16)` CHECK (`member`,`collector`,`source`,`actor`) |

Todas as FKs `ON DELETE RESTRICT` (CHECK do MySQL não pode referenciar colunas com ação referencial). Sem particionamento (decisão adiada para o ADR-005, Fase 4).

- [ ] **Step 1: Escrever os testes que falham**

```python
pytestmark = pytest.mark.integration

def test_upgrade_creates_all_tables(engine):
    assert set(inspect(engine).get_table_names()) - {"alembic_version"} == set(metadata.tables)
    assert len(metadata.tables) == 15

def test_migration_matches_metadata(alembic_config):  # fixture em conftest
    command.check(alembic_config)  # levanta se houver diferença

def test_downgrade_drops_everything(alembic_config, engine):
    command.downgrade(alembic_config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    command.upgrade(alembic_config, "head")

@pytest.mark.parametrize("stmt", [
    "INSERT INTO transfers (... amount_cents = 0 ...)",              # amount > 0
    "INSERT INTO transfers (... source = destination ...)",          # contas distintas
    "INSERT INTO transfers (... status='rejected', reason NULL ...)",
    "INSERT INTO ledger_entries (... amount_cents = 0 ...)",
    "UPDATE accounts SET balance_cents = -1 WHERE kind='customer'",
    "INSERT INTO accounts (kind='customer', customer_id=NULL ...)",
])
def test_constraints_reject_invalid_rows(clean_db, seeded_minimal, stmt):
    with pytest.raises(IntegrityError | OperationalError):
        ...

def test_system_account_may_go_negative(clean_db, seeded_minimal): ...

def test_datetime_roundtrip_keeps_utc_and_microseconds(clean_db, engine):
    ts = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)
    # gravar com a sessão em SET time_zone='-03:00'; ler e comparar == ts

def test_utf8mb4_roundtrip(clean_db, engine):
    # full_name "João Ñúñez 😀" volta idêntico
```

Os `stmt` acima são indicativos: escrever cada INSERT completo com valores válidos exceto o campo sob teste. `seeded_minimal` (fixture local do arquivo) insere 1 cliente, 1 conta `customer`, 1 conta `system`.

- [ ] **Step 2: Rodar e ver falhar** — `uv run pytest tests/integration/test_schema.py -v` → FAIL.
- [ ] **Step 3: Implementar `schema.py`** com `MetaData(naming_convention=...)` (convenção `ix_%(table_name)s_%(column_0_N_name)s`, `uq_...`, `ck_%(table_name)s_%(constraint_name)s`, `fk_...`, `pk_...`) e as tabelas acima; `mysql_engine="InnoDB"`, `mysql_charset="utf8mb4"`, `mysql_collate="utf8mb4_0900_ai_ci"` em todas.
- [ ] **Step 4: Configurar Alembic** — `alembic.ini` com `script_location = src/nexus/db/migrations`; `env.py` lê a URL de `get_settings()` (sobrescrevível por `config.attributes["connection"]` para os testes) e usa `target_metadata = metadata`, `compare_type=True`, `compare_server_default=True`.
- [ ] **Step 5: Escrever `0001_initial_schema.py` à mão**, `revision = "0001"`, criando as tabelas em ordem de dependência; `downgrade` derruba na ordem inversa.
- [ ] **Step 6: Rodar e ver passar** → PASS. Ver `command.check` falhar uma vez: comentar uma coluna na migration, rodar, confirmar FAIL, desfazer.
- [ ] **Step 7: ADRs 001–003** (contexto, decisão, consequências; ~15 linhas cada). O ADR-003 registra o ajuste "sem `pending`" e o saldo materializado com reconciliação. Atualizar `spec.md` §5.2/§6 (sem `pending`) e §7/§12 (`make seed`/`make test` → `uv run poe seed`/`uv run poe check`).
- [ ] **Step 8: Commit** — `feat: schema inicial com migration alembic e ADRs 001-003`

---

### Task 4: Hash de dados pessoais

**Files:**
- Create: `src/nexus/pii.py`
- Test: `tests/unit/test_pii.py`

**Interfaces:**
- Produces: `IdentifierType = Literal["phone", "email", "address", "ip"]`; `normalize_identifier(kind: IdentifierType, value: str) -> str`; `hash_identifier(kind: IdentifierType, value: str, pepper: str) -> bytes` (32 bytes, `hmac.new(pepper, f"{kind}:{normalized}", sha256)`); `hash_fingerprint(value: str, pepper: str) -> bytes`.

Normalização: `phone` → só dígitos; `email` → `strip().lower()`; `address` → `casefold()`, espaços colapsados, sem acentos (`unicodedata` NFKD); `ip` → `ipaddress.ip_address(value).compressed`.

- [ ] **Step 1: Testes que falham**

```python
def test_phone_formatting_does_not_change_hash():
    assert hash_identifier("phone", "+55 (11) 98888-7777", P) == hash_identifier("phone", "5511988887777", P)

def test_email_is_case_insensitive():
    assert hash_identifier("email", " Ana@X.com ", P) == hash_identifier("email", "ana@x.com", P)

def test_same_value_different_type_differs():
    assert hash_identifier("phone", "123", P) != hash_identifier("ip", "0.0.0.123", P)  # domínio separado

def test_pepper_changes_hash():
    assert hash_identifier("email", "a@b.c", P) != hash_identifier("email", "a@b.c", P + "x")

def test_hash_is_32_bytes(): assert len(hash_identifier("email", "a@b.c", P)) == 32

def test_empty_pepper_raises():
    with pytest.raises(ValueError): hash_identifier("email", "a@b.c", "")
```

- [ ] **Step 2: Ver falhar** → `uv run pytest tests/unit/test_pii.py -v` FAIL.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS.
- [ ] **Step 5: Commit** — `feat: hash HMAC de identificadores pessoais`

---

### Task 5: Configuração do gerador e entidades base

**Files:**
- Create: `src/nexus/generator/__init__.py`, `config.py`, `rows.py`, `entities.py`
- Test: `tests/unit/generator/test_entities.py`

**Interfaces:**
- Consumes: `hash_identifier`, `hash_fingerprint` (Task 4).
- Produces:
  - `rows.py`: `@dataclass(frozen=True, slots=True)` por tabela, com campos iguais às colunas: `CustomerRow`, `IdentifierRow`, `AccountRow`, `DeviceRow`, `AccountDeviceRow`, `TransferRow`, `LedgerEntryRow`, `GroundTruthCaseRow`, `GroundTruthAccountRow`. IDs atribuídos pelo gerador, começando em 1. Toda linha carrega `created_at` explícito vindo da simulação (o loader nunca depende do `DEFAULT CURRENT_TIMESTAMP`, senão recargas não seriam idênticas); `LedgerEntryRow.created_at` = instante da transferência. `public_id` = `uuid.UUID(int=rng.getrandbits(128), version=4).bytes`.
  - `config.py`: `GeneratorConfig` (dataclass frozen) com `seed: int`, `start: datetime` (default `2026-01-01T00:00Z`), `days: int`, `customers: int`, `transfers_per_day: int`, `rejected_ratio: float = 0.02`, `cycles: int`, `smurfing: int`, `bursts: int`, `shared_devices: int`, `shared_identifiers: int`, `pepper: str`; `PROFILES: dict[str, GeneratorConfig-sem-seed/pepper]` com `tiny` (200 clientes, 7 dias, 50/dia, 1 de cada cenário — para testes), `small` (2 000 clientes, 30 dias, ~333/dia ≈ 10k), `medium` (50 000, 90 dias, ~11 111/dia ≈ 1M), `large` (300 000, 180 dias, ~55 556/dia ≈ 10M); `config_for(profile: str, seed: int, pepper: str) -> GeneratorConfig`.
  - `entities.py`: `@dataclass class Entities` com listas `customers`, `identifiers`, `accounts`, `devices`, `account_devices` e `system_account_id: int`; `generate_entities(cfg: GeneratorConfig, rng: random.Random) -> Entities`.

Regras de geração: conta `system` com `id = 1`; cada cliente tem 1 conta (80%) ou 2 (20%); identificadores `phone` e `email` **únicos** por cliente (derivados do id do cliente, para que compartilhamento só exista via cenário); 1 dispositivo próprio por cliente (10% com 2), também único; nomes de listas fixas de nomes/sobrenomes brasileiros (com acentos). Usar só `rng` — nunca `random` global, `set` iterado, `hash()` ou `datetime.now()`.

- [ ] **Step 1: Testes que falham**

```python
def test_same_seed_same_entities(): assert generate_entities(cfg(seed=1), Random(1)) == generate_entities(cfg(seed=1), Random(1))
def test_different_seed_differs(): ...
def test_single_system_account_with_id_1(): ...
def test_every_customer_has_an_account(): ...
def test_identifiers_and_devices_are_not_shared_in_baseline():
    # nenhum (type, value_hash) aparece em dois clientes; nenhum device em contas de clientes diferentes

def test_determinism_across_processes():
    # roda `python -c "..."` duas vezes via subprocess com PYTHONHASHSEED=1 e =2,
    # cada um imprimindo sha256 do repr(generate_entities(...)); os digests são iguais
```

- [ ] **Step 2: Ver falhar** → FAIL.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS.
- [ ] **Step 5: Commit** — `feat: gerador determinístico de entidades base`

---

### Task 6: Funding, transferências legítimas e ledger

**Files:**
- Create: `src/nexus/generator/transfers.py`
- Test: `tests/unit/generator/test_transfers.py`

**Interfaces:**
- Consumes: `Entities`, `GeneratorConfig`, row dataclasses (Task 5).
- Produces:
  - `class Ledger`: estado de saldos em memória; `Ledger(system_account_id: int)`; `post(transfer_id: int, source: int, dest: int, amount: int, at: datetime) -> list[LedgerEntryRow] | None` (retorna `None` se a origem não for `system` e não tiver saldo); `balances: dict[int, int]` (somente leitura).
  - `@dataclass(frozen=True) class PlannedTransfer`: `at: datetime`, `source: int`, `dest: int`, `amount_cents: int`, `case_tag: str | None`.
  - `funding_transfers(entities: Entities, cfg: GeneratorConfig, extra: dict[int, int], rng) -> list[PlannedTransfer]` — no instante `cfg.start`, `system` → cada conta de cliente, valor lognormal (mediana R$ 2.000) + `extra[conta]`.
  - `legit_transfers_for_day(day: int, entities, cfg, rng) -> list[PlannedTransfer]` — `cfg.transfers_per_day` transferências entre contas de clientes distintas, instante uniforme no dia, valor lognormal (mediana R$ 150, máx. R$ 20.000).
  - `materialize(planned: Iterable[PlannedTransfer], ledger: Ledger, next_id: Iterator[int], rng) -> tuple[list[TransferRow], list[LedgerEntryRow]]` — ordena por (`at`, ordem estável de entrada), atribui ids crescentes; se `ledger.post` recusar, grava `status="rejected"`, `rejection_reason="insufficient_funds"` sem partidas.

A fração `rejected_ratio` vem naturalmente de tentativas sem saldo; além disso, sortear `rejected_ratio` das tentativas legítimas com valor acima do saldo de propósito.

- [ ] **Step 1: Testes que falham** (com Hypothesis onde indicado)

```python
@given(st.lists(st.tuples(acc, acc, st.integers(1, 10**7)), max_size=200))
def test_ledger_never_lets_customer_balance_go_negative(ops): ...

def test_posted_transfer_has_two_entries_summing_to_zero(): ...
def test_rejected_transfer_has_no_entries(): ...
def test_ids_increase_with_time():  # ids na ordem de `at`
def test_transfers_stay_inside_their_day(): ...
def test_no_self_transfers(): ...
def test_balances_equal_sum_of_entries():  # Ledger.balances == soma das partidas por conta
```

- [ ] **Step 2: Ver falhar** → FAIL.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS.
- [ ] **Step 5: Commit** — `feat: funding, transferências legítimas e ledger em memória`

---

### Task 7: Cenários suspeitos e montagem do dataset

**Files:**
- Create: `src/nexus/generator/scenarios.py`, `src/nexus/generator/dataset.py`
- Test: `tests/unit/generator/test_scenarios.py`, `tests/unit/generator/test_dataset.py`

**Interfaces:**
- Consumes: Tasks 5 e 6.
- Produces:
  - `@dataclass class PlantedCase`: `case: GroundTruthCaseRow`, `members: list[GroundTruthAccountRow]`, `transfers: list[PlannedTransfer]`, `extra_funding: dict[int, int]`, mais `identifiers: list[IdentifierRow]`, `devices: list[DeviceRow]`, `account_devices: list[AccountDeviceRow]` para os cenários de vínculo.
  - `plan_cases(entities: Entities, cfg: GeneratorConfig, rng) -> list[PlantedCase]` — sorteia contas **sem repetição entre cenários** (cada conta participa de no máximo um caso); `ValueError` se não houver contas suficientes, com a mensagem `"perfil com N contas não comporta M contas exigidas pelos cenários"`.
  - `@dataclass class Dataset` com todas as listas de linhas por tabela; `build_dataset(cfg: GeneratorConfig) -> Dataset` e `iter_transfer_batches(cfg) -> Iterator[tuple[list[TransferRow], list[LedgerEntryRow]]]` (um lote por dia, para não materializar 10M em memória). `build_dataset` contém as entidades, os casos e o funding; transferências vêm do iterador.

Parâmetros dos cenários (todos dentro de `[start, start + days)`, com dia sorteado):

| Cenário | Forma | `role` |
|---|---|---|
| `cycle` | anel de k contas, k ∈ [3, 6]; A₁→A₂→…→Aₖ→A₁ em até 48 h; valor inicial R$ 5.000–20.000, cada salto retém 1–3% | `member` |
| `smurfing` | 10–30 contas de origem, cada uma com 1 transferência de R$ 500,00–990,00 para um coletor em até 24 h | `source` / `collector` |
| `burst` | 1 conta faz 30–60 transferências de saída em 1 h, para destinos sorteados | `actor` |
| `shared_device` | 3–5 contas de clientes diferentes recebem `account_devices` para **um** novo dispositivo | `member` |
| `shared_identifier` | 3–5 clientes diferentes recebem um `IdentifierRow` `phone` com **o mesmo** valor novo | `member` |

`extra_funding` garante saldo para as transferências planejadas do caso (nada do cenário pode ser rejeitado).

- [ ] **Step 1: Testes que falham**

```python
def test_cycle_closes_within_48h(tiny_dataset):
    # para cada caso cycle: as transferências formam um caminho fechado de k ∈ [3,6] contas, todas posted, span <= 48h

def test_smurfing_sources_send_below_threshold_to_one_collector(tiny_dataset): ...
def test_burst_has_at_least_30_outgoing_in_one_hour(tiny_dataset): ...
def test_shared_device_links_distinct_customers(tiny_dataset): ...
def test_shared_identifier_links_distinct_customers(tiny_dataset): ...
def test_account_belongs_to_at_most_one_case(tiny_dataset): ...
def test_scenario_transfers_are_never_rejected(tiny_dataset): ...

def test_profile_too_small_for_scenarios_raises():
    cfg = replace(config_for("tiny", 1, P), customers=5, cycles=3)
    with pytest.raises(ValueError, match="não comporta"):
        build_dataset(cfg)

def test_dataset_is_deterministic():  # sha256 de todas as linhas, mesma seed → igual
```

`tiny_dataset`: fixture que monta `build_dataset(config_for("tiny", seed=7, pepper=P))` e consome `iter_transfer_batches`.

- [ ] **Step 2: Ver falhar** → FAIL.
- [ ] **Step 3: Implementar.** Os `PlannedTransfer` dos cenários entram no lote do seu dia e são ordenados junto com o ruído em `materialize`.
- [ ] **Step 4: Ver passar** → PASS.
- [ ] **Step 5: Commit** — `feat: cenários suspeitos plantados com ground truth`

---

### Task 8: Loader, verificação de invariantes e CLI

**Files:**
- Create: `src/nexus/generator/loader.py`, `src/nexus/db/invariants.py`, `src/nexus/cli.py`
- Test: `tests/integration/test_seed.py`

**Interfaces:**
- Consumes: `build_dataset`, `iter_transfer_batches` (Task 7), `metadata` e tabelas (Task 3), `make_engine` (Task 2).
- Produces:
  - `class DatabaseNotEmptyError(RuntimeError)`.
  - `load_dataset(engine: Engine, cfg: GeneratorConfig, *, reset: bool, batch_size: int = 5_000) -> LoadReport` — se `reset`, `TRUNCATE` de todas as tabelas de dados (com `FOREIGN_KEY_CHECKS=0`); senão, se qualquer tabela de dados tiver linhas, `DatabaseNotEmptyError("banco já contém dados; use --reset")`. Insere com `connection.execute(table.insert(), [dict...])` em lotes, um `COMMIT` por lote; grava `accounts.balance_cents` finais com um `UPDATE ... JOIN` a partir da soma de `ledger_entries` ao final.
  - `@dataclass class LoadReport`: contagem por tabela + `seconds: float`.
  - `invariants.check_ledger(conn: Connection) -> list[str]` — uma consulta SQL por invariante da spec §5.3 (transferência `posted` com soma ≠ 0 ou ≠ 2 partidas; `rejected` com partidas; saldo ≠ soma das partidas; conta `customer` com saldo negativo); retorna descrições das violações (vazio = ok).
  - CLI Typer: `nexus seed --profile [tiny|small|medium|large] --seed 42 --reset/--no-reset`; imprime o `LoadReport` e termina com código 1 se `check_ledger` retornar violações.

- [ ] **Step 1: Testes que falham**

```python
pytestmark = pytest.mark.integration

def test_seed_tiny_loads_consistent_ledger(clean_db, engine):
    report = load_dataset(engine, config_for("tiny", 7, P), reset=False)
    with engine.connect() as c:
        assert check_ledger(c) == []
    assert report.counts["ground_truth_cases"] == 5

def test_counts_match_dataset(clean_db, engine): ...

def test_second_load_without_reset_refuses(clean_db, engine):
    load_dataset(engine, cfg, reset=False)
    with pytest.raises(DatabaseNotEmptyError):
        load_dataset(engine, cfg, reset=False)

def test_partial_load_then_rerun_without_reset_refuses(clean_db, engine, monkeypatch):
    # força exceção no 2º lote de transfers; depois load sem reset → DatabaseNotEmptyError;
    # com reset=True → sucesso e check_ledger == []

def test_reset_reload_is_identical(clean_db, engine):
    # carga, checksum (CHECKSUM TABLE transfers, ledger_entries), reset+carga, mesmo checksum

def test_check_ledger_detects_violation(clean_db, engine):
    # carga tiny; UPDATE accounts SET balance_cents = balance_cents + 1 WHERE id = 2;
    # check_ledger retorna 1 violação mencionando a conta 2

def test_cli_seed_exit_code(clean_db, mysql_url, monkeypatch):  # typer.testing.CliRunner → exit_code 0
```

- [ ] **Step 2: Ver falhar** → FAIL.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS.
- [ ] **Step 5: Teste manual de ponta a ponta** — `docker compose up -d; uv run poe migrate; uv run poe seed; echo "exit=$?"` → `exit=0` e relatório com ~10k transferências. Registrar o tempo do perfil `small` no README (dado de base para o benchmark de carga da Fase 4).
- [ ] **Step 6: Commit** — `feat: loader em lotes, verificação do ledger e comando nexus seed`

---

### Task 9: CI no GitHub Actions

**Files:**
- Create: `.github/workflows/ci.yml`
- Modify: `README.md` (badge de CI, seção "Como rodar")

**Interfaces:**
- Consumes: tarefas `poe` da Task 1.

- [ ] **Step 1: Workflow** — gatilhos `push` e `pull_request` em `main`; job `ubuntu-latest`; `actions/checkout@v4`, `astral-sh/setup-uv@v6` com cache, `uv sync --frozen`, depois passos separados `uv run poe lint`, `uv run poe fmt-check`, `uv run poe types`, `uv run poe test` (Testcontainers usa o Docker do runner). Env `NEXUS_PII_PEPPER` fixo de teste no job.
- [ ] **Step 2: Ver falhar uma vez** — numa branch, introduzir um erro de tipo proposital, `rtk git push`, conferir com `gh run watch` que o passo `types` falha; reverter.
- [ ] **Step 3: Ver passar** — push da correção; `gh run watch` → todos os passos verdes.
- [ ] **Step 4: Commit** — `ci: lint, tipos e testes com mysql no github actions`

---

## Verificação final da fase

- `uv run poe check; echo "exit=$?"` → `exit=0` localmente.
- `docker compose down -v; docker compose up -d; uv run poe migrate; uv run poe seed` funciona do zero.
- CI verde em `main`.
- Spec §11, Fase 1: "Dados reproduzíveis" — determinismo coberto pelas Tasks 5 e 7, carga pela Task 8.
