# Fase 2 — API de transferências: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** API FastAPI síncrona que efetiva transferências idempotentes sem gasto duplo sob concorrência, com consultas paginadas por keyset, tudo provado contra MySQL real.

**Architecture:** Três camadas no pacote `nexus`: `db/retry.py` (transação com isolamento e retry de deadlock), `transfers/` (idempotência, serviço de transferência e consultas, só SQLAlchemy Core sobre uma `Connection`) e `api/` (FastAPI fino: valida, chama o serviço, traduz exceções em status HTTP). A chave de idempotência é a primeira linha gravada na transação; depois as contas são travadas em ordem crescente de id.

**Tech Stack:** Python 3.12, FastAPI + Pydantic v2, uvicorn, httpx (TestClient), SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, pytest + Testcontainers + Hypothesis, Ruff, mypy strict, Docker Compose.

**Spec:** `docs/superpowers/specs/2026-11-19-fase-2-api-transferencias-design.md` (design aprovado) e `spec.md` §5.3, §6 Módulo B, §7, §8.

## Global Constraints

- Tudo da Fase 1 continua valendo: dinheiro em `int` centavos, `DATETIME(6)` naive UTC no banco e `datetime` aware UTC na fronteira, testes de integração só contra MySQL real (fixtures `engine`/`clean_db` de `tests/conftest.py`), mypy strict, Ruff.
- Rotas FastAPI são `def` (síncronas), nunca `async def` com chamadas bloqueantes (ADR-008).
- A API expõe apenas `public_id` (UUID em texto) de contas e transferências; ids internos nunca saem.
- Transação de transferência em `READ COMMITTED`; contas travadas com `SELECT ... FOR UPDATE` em ordem crescente de id.
- Retry só para MySQL 1213 (deadlock) e 1205 (lock wait timeout): até 3 novas tentativas (4 no total), backoff exponencial com jitter; esgotado → a exceção sobe e a API responde `503`.
- Idempotência: chave de 1 a 128 caracteres ASCII imprimíveis; expiração de 24 h; hash SHA-256 do pedido canônico.
- `rejection_reason` possíveis: `insufficient_funds`, `source_inactive`, `destination_inactive`.
- Depois de qualquer teste que escreve transferências, `nexus.db.invariants.check_ledger(conn) == []`.
- Verificação (regra do usuário): `pytest`, `mypy`, `ruff`, `uv run poe check` rodam **sem** `rtk`; a verdade é o exit code (`cmd; echo "exit=$?"`). Toda verificação nova é vista falhando uma vez. Git com `rtk git ...`.
- Branch `fase-2-api` (criada a partir de `fase-1-fundacao`).

## Review Focus

1. **`amount_cents` absurdo** (ex.: `10**15`, ou acima de `BIGINT`) deve virar `422` antes do banco, não erro 500 nem overflow → teste na Task 3 (`test_request_rejects_amount_above_cap`), teto `10**12`.
2. **Mesma chave, pedidos diferentes, ao mesmo tempo:** exatamente uma transferência gravada; a outra requisição recebe `409` (ou a mesma resposta, se o pedido for igual) → teste na Task 3.
3. **UUID malformado** no corpo ou no caminho deve ser `422`, não `500` → testes nas Tasks 5 e 6.
4. **Cursor adulterado ou de outro endpoint** deve ser `400`, não `500` → teste na Task 6.
5. **Conta destino congelada** deve gravar `rejected` com `destination_inactive` e não mexer em saldo → teste na Task 3.

---

## Estrutura de arquivos

| Arquivo | Responsabilidade |
| --- | --- |
| `src/nexus/db/retry.py` | `run_transaction`: abre transação com isolamento, repete em 1213/1205 |
| `src/nexus/transfers/models.py` | Modelos Pydantic de entrada e saída, `request_hash` |
| `src/nexus/transfers/errors.py` | Exceções de domínio |
| `src/nexus/transfers/idempotency.py` | `claim` e `store_response` sobre `idempotency_keys` |
| `src/nexus/transfers/service.py` | `post_transfer`: o fluxo transacional completo |
| `src/nexus/transfers/queries.py` | Conta, extrato e transferências com keyset |
| `src/nexus/api/app.py` | `create_app`, rotas, mapeamento de exceções |
| `src/nexus/api/logging.py` | Log JSON e middleware de `request_id` |
| `src/nexus/api/main.py` | `app = create_app()` para o uvicorn |
| `tests/integration/factories.py` | Criação de contas financiadas, consistentes com o ledger |
| `Dockerfile`, `docker-compose.yml` | Serviço `api` |
| `docs/adr/003-…md` (atualização), `004-idempotencia.md`, `008-acesso-sincrono.md` | Decisões |

---

### Task 1: Transação com retry de deadlock

**Files:**
- Modify: `pyproject.toml` (deps `fastapi`, `uvicorn[standard]`; dev `httpx`; task poe `api`)
- Create: `src/nexus/db/retry.py`
- Test: `tests/integration/test_retry.py`

**Interfaces:**
- Produces: `run_transaction(engine: Engine, fn: Callable[[Connection], T], *, isolation_level: str = "READ COMMITTED", max_retries: int = 3, base_delay: float = 0.05) -> T`; `RETRYABLE_ERRORS: frozenset[int] = frozenset({1205, 1213})`; `is_retryable(exc: BaseException) -> bool` (lê `exc.orig.args[0]` de `sqlalchemy.exc.OperationalError`/`DBAPIError`).

- [ ] **Step 1: Dependências.** `uv add fastapi "uvicorn[standard]"` e `uv add --dev httpx`; em `[tool.poe.tasks]` adicionar `api = "uvicorn nexus.api.main:app --reload"`. Rodar `uv sync`. Expected: exit 0.

- [ ] **Step 2: Escrever os testes que falham**

```python
def test_retries_real_deadlock_and_succeeds(clean_db):
    # Tabela própria do teste: CREATE TABLE retry_probe (id INT PRIMARY KEY, v INT) ENGINE=InnoDB
    # com ~60 linhas, removida num finally (não pode sobrar, senão o alembic check acusa). A conexão "pesada" atualiza ~50 linhas antes
    # (InnoDB escolhe como vítima a transação mais leve = a do wrapper), trava a linha 2 e depois a 1.
    # fn trava a linha 1, sinaliza (threading.Event), e tenta a 2 → 1213 só na 1ª tentativa.
    attempts = []
    result = run_transaction(clean_db, fn_que_registra_attempts)
    assert result == "ok"
    assert len(attempts) == 2

def test_gives_up_after_max_retries(clean_db):
    # fn levanta sqlalchemy.exc.OperationalError(..., orig=pymysql.err.OperationalError(1213, "Deadlock"))
    with pytest.raises(OperationalError):
        run_transaction(clean_db, fn, max_retries=3, base_delay=0)
    assert calls == 4

def test_does_not_retry_other_errors(clean_db):
    # orig=pymysql.err.IntegrityError(1062, "Duplicate") → levanta na 1ª chamada
    assert calls == 1

def test_uses_read_committed(clean_db):
    level = run_transaction(clean_db, lambda c: c.scalar(text("SELECT @@transaction_isolation")))
    assert level == "READ-COMMITTED"
```

O teste de deadlock usa `threading.Thread` para a conexão pesada, `Event`s para ordenar os passos e um `timeout` em cada `wait` para nunca travar a CI; a conexão pesada também precisa tolerar ser ela a vítima (se for, o teste falha com mensagem clara — o peso existe para que isso não aconteça).

- [ ] **Step 3: Rodar e ver falhar.** `pytest tests/integration/test_retry.py -v; echo "exit=$?"` → Expected: FAIL (`ModuleNotFoundError: nexus.db.retry`).

- [ ] **Step 4: Implementar `run_transaction`** em `src/nexus/db/retry.py`: `engine.connect().execution_options(isolation_level=...)`, `with conn.begin(): return fn(conn)`; em exceção retentável, dormir `base_delay * 2**tentativa * random.uniform(0.5, 1.5)` e repetir; log `warning` por tentativa com o código do erro.

- [ ] **Step 5: Rodar e ver passar.** Mesmo comando → Expected: 4 passed, exit 0.

- [ ] **Step 6: Commit.** `rtk git add pyproject.toml uv.lock src/nexus/db/retry.py tests/integration/test_retry.py && rtk git commit -m "feat: transação com READ COMMITTED e retry de deadlock"`

---

### Task 2: Modelos e idempotência

**Files:**
- Create: `src/nexus/transfers/__init__.py`, `models.py`, `errors.py`, `idempotency.py`
- Test: `tests/unit/test_transfer_models.py`, `tests/integration/test_idempotency.py`

**Interfaces:**
- Produces (models): `TransferRequest(BaseModel)` com `source_account_id: UUID`, `destination_account_id: UUID`, `amount_cents: int = Field(gt=0, le=10**12)` e validador que recusa origem = destino; `TransferOut(BaseModel)` com `id: UUID`, `source_account_id: UUID`, `destination_account_id: UUID`, `amount_cents: int`, `status: Literal["posted","rejected"]`, `rejection_reason: str | None`, `created_at: datetime` (aware UTC); `request_hash(req: TransferRequest) -> bytes` (SHA-256 de `json.dumps(req.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))`).
- Produces (errors): `AccountNotFoundError(account_id: UUID)`, `InvalidTransferError(reason: str)`, `IdempotencyConflictError(key: str)` — todas herdam de `TransferError(Exception)`.
- Produces (idempotency): `StoredResponse(status_code: int, body: dict[str, Any])` (dataclass frozen); `IDEMPOTENCY_TTL = timedelta(hours=24)`; `claim(conn: Connection, key: str, req_hash: bytes, now: datetime) -> StoredResponse | None` — `None` = chave nova reservada nesta transação; `StoredResponse` = replay; levanta `IdempotencyConflictError` se o hash difere; `store_response(conn: Connection, key: str, response: StoredResponse, transfer_id: int | None) -> None`.

- [ ] **Step 1: Testes unitários que falham** (`tests/unit/test_transfer_models.py`)

```python
def test_request_hash_is_stable_and_order_independent(): ...  # mesmo pedido → mesmo hash; amount diferente → hash diferente
def test_request_rejects_same_account(): ...                  # ValidationError
def test_request_rejects_non_positive_amount(): ...           # 0 e -1 → ValidationError
def test_request_rejects_amount_above_cap(): ...              # 10**12 + 1 → ValidationError; 10**12 ok
```

- [ ] **Step 2: Testes de integração que falham** (`tests/integration/test_idempotency.py`), cada um dentro de `with clean_db.begin() as conn:`

```python
def test_claim_new_key_returns_none_and_reserves_row(...)       # 1 linha, expires_at = now + 24h
def test_claim_same_hash_after_store_returns_stored_response(...)  # claim → store_response(201, body) → commit → claim de novo == StoredResponse(201, body)
def test_claim_different_hash_raises_conflict(...)             # IdempotencyConflictError
def test_expired_key_is_reclaimed(...)                         # claim com now; claim com now + 25h e hash diferente → None (não 409), 1 linha só
def test_rolled_back_claim_leaves_no_row(...)                  # claim e rollback → tabela vazia
```

- [ ] **Step 3: Rodar e ver falhar.** `pytest tests/unit/test_transfer_models.py tests/integration/test_idempotency.py -v; echo "exit=$?"` → Expected: FAIL (módulos inexistentes).

- [ ] **Step 4: Implementar.** `claim`: `DELETE FROM idempotency_keys WHERE idem_key = :k AND expires_at < :now`; `INSERT`; em `IntegrityError` com código 1062, `SELECT request_hash, response_status, response_body` da chave, comparar hash (`hmac.compare_digest`) e devolver `StoredResponse` ou levantar conflito. O `INSERT` duplicado no MySQL desfaz só o statement, não a transação. `response_body` em coluna JSON: gravar o `dict` (body já serializável — usar `TransferOut.model_dump(mode="json")`).

- [ ] **Step 5: Rodar e ver passar.** Mesmo comando → Expected: 9 passed, exit 0.

- [ ] **Step 6: Commit.** `rtk git add src/nexus/transfers tests/unit/test_transfer_models.py tests/integration/test_idempotency.py && rtk git commit -m "feat: modelos de transferência e chave de idempotência"`

---

### Task 3: Serviço de transferência

**Files:**
- Create: `src/nexus/transfers/service.py`, `tests/integration/factories.py`
- Test: `tests/integration/test_transfer_service.py`

**Interfaces:**
- Consumes: `run_transaction` (Task 1); `TransferRequest`, `TransferOut`, `request_hash`, erros, `claim`, `store_response`, `StoredResponse` (Task 2).
- Produces: `TransferOutcome(status_code: int, body: dict[str, Any], replayed: bool)` (dataclass frozen); `post_transfer(engine: Engine, key: str, req: TransferRequest, *, clock: Callable[[], datetime] = utc_now) -> TransferOutcome`; `utc_now() -> datetime` (aware UTC).
- Produces (testes): `factories.funded_account(conn: Connection, balance_cents: int, *, status: str = "active") -> AccountRef` com `AccountRef(id: int, public_id: UUID)`; garante a conta `system` (id 1) e financia via transferência `posted` do system com as 2 partidas e saldos coerentes (o `check_ledger` deve passar). `factories.system_account_public_id(conn) -> UUID`.

- [ ] **Step 1: Testes que falham**

```python
def test_posts_transfer_and_moves_balances(clean_db):
    # a=funded(100_00), b=funded(0); post 30_00 → status_code 201, body.status == "posted",
    # saldos 70_00 / 30_00, version +1 em ambas, check_ledger == []
def test_insufficient_funds_records_rejected(clean_db):
    # 422, body.status == "rejected", rejection_reason == "insufficient_funds", saldos intactos, 0 partidas novas
def test_frozen_source_records_source_inactive(clean_db): ...
def test_frozen_destination_records_destination_inactive(clean_db): ...   # Review Focus 5
def test_unknown_account_raises_not_found_and_writes_nothing(clean_db):
    # AccountNotFoundError; transfers e idempotency_keys sem linhas novas
def test_system_account_is_refused_and_writes_nothing(clean_db):
    # InvalidTransferError("system_account") como origem e como destino
def test_replay_same_request_returns_same_response(clean_db):
    # 2ª chamada: replayed=True, mesmo status_code e body, 1 transferência só
def test_replay_of_rejected_returns_422_again(clean_db): ...
def test_same_key_different_request_raises_conflict(clean_db): ...
def test_concurrent_same_key_creates_single_transfer(clean_db):
    # 10 threads, mesma chave e mesmo pedido → 1 transferência; todas as respostas com o mesmo body;
    # exatamente 1 com replayed=False
def test_concurrent_same_key_different_requests(clean_db):        # Review Focus 2
    # 2 threads, mesma chave, amounts diferentes → 1 transferência; a outra recebeu IdempotencyConflictError
    # ou (se chegou primeiro) é a gravada
```

As threads usam um `threading.Barrier` para largar juntas.

- [ ] **Step 2: Rodar e ver falhar.** `pytest tests/integration/test_transfer_service.py -v; echo "exit=$?"` → Expected: FAIL (`nexus.transfers.service` inexistente).

- [ ] **Step 3: Implementar `post_transfer`.** Dentro de `run_transaction(engine, fn)`: `claim` (replay → devolve `TransferOutcome(..., replayed=True)` sem gravar nada); resolver os dois `public_id` com `SELECT id, kind` (faltou um → `AccountNotFoundError`; algum `system` → `InvalidTransferError("system_account")`); `SELECT id, status, balance_cents FROM accounts WHERE id IN (:a, :b) ORDER BY id FOR UPDATE`; decidir na ordem origem inativa → destino inativa → saldo; inserir `transfers` (`public_id = uuid4().bytes`, `created_at = clock()` naive); se `posted`, inserir as 2 partidas e `UPDATE accounts SET balance_cents = balance_cents ± :v, version = version + 1`; `store_response` com 201/422 e o `TransferOut`. Exceções de domínio desfazem a transação inteira (inclusive a chave).

- [ ] **Step 4: Rodar e ver passar.** Mesmo comando → Expected: 11 passed, exit 0.

- [ ] **Step 5: Commit.** `rtk git add src/nexus/transfers/service.py tests/integration/factories.py tests/integration/test_transfer_service.py && rtk git commit -m "feat: serviço de transferência transacional e idempotente"`

---

### Task 4: Concorrência e propriedade

**Files:**
- Test: `tests/integration/test_transfer_concurrency.py`, `tests/integration/test_transfer_properties.py`

**Interfaces:**
- Consumes: `post_transfer`, `TransferRequest` (Task 3), `factories.funded_account` (Task 3), `check_ledger`.

- [ ] **Step 1: Escrever os testes**

```python
def test_no_double_spend_under_contention(clean_db):
    # origem com 200_00; 50 threads (Barrier), cada uma 10_00 para destinos distintos, chaves distintas
    # → exatamente 20 posted e 30 rejected insufficient_funds; saldo da origem == 0; check_ledger == []
def test_crossed_transfers_conserve_money(clean_db):
    # 4 contas com 1_000_00; 40 threads, pares aleatórios (seed fixa) em ambos os sentidos, valores 1_00..50_00
    # → soma dos saldos de cliente inalterada; nenhum negativo; check_ledger == []; nenhuma exceção vazou

@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=st.lists(st.tuples(st.integers(0, 3), st.integers(0, 3), st.integers(1, 60_00)), max_size=30))
def test_random_sequences_preserve_ledger(clean_db, ops):
    # esvazia o banco no início de cada exemplo (mesmo TRUNCATE do clean_db); 4 contas com 50_00;
    # pula pares iguais; modelo em Python: posted sse saldo do modelo >= amount
    # → status de cada outcome == o do modelo; saldos == modelo; check_ledger == []
```

- [ ] **Step 2: Rodar.** `pytest tests/integration/test_transfer_concurrency.py tests/integration/test_transfer_properties.py -v; echo "exit=$?"` → Expected: PASS (comportamento já implementado na Task 3).

- [ ] **Step 3: Ver falhar uma vez (regra do usuário).** Temporariamente remover `FOR UPDATE` do `SELECT` de travas em `service.py`, rodar `test_no_double_spend_under_contention` → Expected: FAIL (mais de 20 posted, saldo negativo bloqueado pelo CHECK ou divergência no `check_ledger`). Restaurar e rodar de novo → PASS. Se não falhar sem o `FOR UPDATE`, a disputa não é real: aumentar threads/remover pausas até falhar.

- [ ] **Step 4: Commit.** `rtk git add tests/integration/test_transfer_concurrency.py tests/integration/test_transfer_properties.py && rtk git commit -m "test: concorrência sem gasto duplo e invariantes por propriedade"`

---

### Task 5: API — `POST /transfers`, saúde e logs

**Files:**
- Create: `src/nexus/api/__init__.py`, `app.py`, `logging.py`, `main.py`
- Test: `tests/integration/test_api_transfers.py`, `tests/unit/test_api_logging.py`

**Interfaces:**
- Consumes: `post_transfer`, `TransferRequest`, erros (Tasks 2–3); `make_engine`, `get_settings`.
- Produces: `create_app(engine: Engine | None = None) -> FastAPI` (sem engine: cria a partir de `get_settings()` no lifespan e faz `dispose` no fim); `get_engine(request: Request) -> Engine` (dependência; lê `request.app.state.engine`); `nexus.api.main.app`; `configure_logging() -> None`, `request_id_var: ContextVar[str]`, `JsonFormatter(logging.Formatter)`.

- [ ] **Step 1: Testes que falham** (com `TestClient(create_app(clean_db))`)

```python
def test_post_transfer_returns_201(...)              # Location não é exigido; body == TransferOut; header Idempotent-Replayed ausente
def test_rejected_transfer_returns_422_with_body(...)  # body.status == "rejected"
def test_replay_sets_header(...)                      # 2ª chamada: mesmo status e body, Idempotent-Replayed: true
def test_conflict_returns_409(...)
def test_unknown_account_returns_404(...)
def test_system_account_returns_422(...)
def test_missing_or_invalid_idempotency_key_returns_400(...)  # ausente, "", 129 chars, com "\n" ou não-ASCII
def test_malformed_uuid_returns_422(...)              # Review Focus 3
def test_retry_exhausted_returns_503(...)            # monkeypatch de nexus.api.app.post_transfer levantando OperationalError 1213
def test_health_checks_database(...)                  # GET /health → 200 {"status": "ok"}
def test_request_id_is_echoed_or_generated(...)       # X-Request-ID enviado volta igual; ausente → gerado (uuid4 hex)
```

`tests/unit/test_api_logging.py`: `JsonFormatter` produz uma linha JSON com `level`, `message`, `logger`, `request_id` (do `request_id_var`) e campos `extra`.

- [ ] **Step 2: Rodar e ver falhar.** `pytest tests/integration/test_api_transfers.py tests/unit/test_api_logging.py -v; echo "exit=$?"` → Expected: FAIL (`nexus.api` inexistente).

- [ ] **Step 3: Implementar.** Rota `def create_transfer(body: TransferRequest, idempotency_key: Annotated[str | None, Header()] = None, engine = Depends(get_engine)) -> JSONResponse`. Validação da chave no próprio handler (`400` com `{"detail": "..."}`). `exception_handler`s: `AccountNotFoundError` → 404, `InvalidTransferError` → 422, `IdempotencyConflictError` → 409, `OperationalError` retentável → 503. Middleware HTTP: define `request_id_var`, devolve `X-Request-ID`, loga `request` com `method`, `path`, `status`, `duration_ms`. `/health` faz `SELECT 1`.

- [ ] **Step 4: Rodar e ver passar.** Mesmo comando → Expected: todos passed, exit 0.

- [ ] **Step 5: Commit.** `rtk git add src/nexus/api tests/integration/test_api_transfers.py tests/unit/test_api_logging.py && rtk git commit -m "feat: API de transferências com idempotência, health e logs JSON"`

---

### Task 6: Consultas com paginação por keyset

**Files:**
- Create: `src/nexus/transfers/queries.py`
- Modify: `src/nexus/api/app.py`, `src/nexus/transfers/models.py`
- Test: `tests/integration/test_queries.py`, `tests/integration/test_api_queries.py`

**Interfaces:**
- Consumes: `create_app`, `get_engine` (Task 5); `TransferOut` (Task 2).
- Produces (models): `AccountOut(id: UUID, kind: str, status: str, balance_cents: int, created_at: datetime)`; `EntryOut(transfer_id: UUID, counterparty_account_id: UUID, amount_cents: int, created_at: datetime)` (amount com sinal); `Page[T](items: list[T], next_cursor: str | None)` genérico.
- Produces (queries): `InvalidCursorError(ValueError)`; `get_account(conn, account_id: UUID) -> AccountOut | None`; `list_entries(conn, account_id: UUID, *, limit: int, cursor: str | None) -> Page[EntryOut]`; `list_transfers(conn, *, account_id: UUID | None, status: str | None, created_from: datetime | None, created_to: datetime | None, limit: int, cursor: str | None) -> Page[TransferOut]`.
- Keyset: extrato por `ledger_entries.id` desc (índice `(account_id, id)`); transferências por `(created_at, id)` desc (índices `(source_account_id, created_at)`, `(destination_account_id, created_at)`, `(created_at)`). Com filtro de conta, `UNION ALL` de origem e destino, cada lado com `ORDER BY created_at DESC, id DESC LIMIT :n`, e ordenação/limite externos. Cursor: base64url de JSON com um prefixo de tipo (`"e"`/`"t"`), para recusar cursor de outro endpoint. `limit` padrão 50, máximo 200.
- Rotas: `GET /accounts/{account_id}`, `GET /accounts/{account_id}/entries?limit&cursor`, `GET /transfers?account_id&status&created_from&created_to&limit&cursor`. A conta `system` é tratada como inexistente (`404`). `InvalidCursorError` → `400`.

- [ ] **Step 1: Testes que falham**

```python
def test_entries_paginate_without_gaps_or_duplicates(...)   # 7 transferências, limit 3 → 3, 3, 1; união == todas; next_cursor None no fim
def test_entries_have_signed_amount_and_counterparty(...)
def test_transfers_filter_by_account_status_and_period(...)  # inclui transferências como origem e como destino
def test_transfers_paginate_with_equal_created_at(...)       # 5 transferências com o mesmo created_at, limit 2 → todas, sem repetir
def test_account_filtered_query_uses_index(...)              # após load_dataset(tiny): EXPLAIN de cada lado do UNION tem key não nula
def test_get_account_and_404(...)                            # inclui conta system → 404
def test_invalid_cursor_returns_400(...)                     # lixo, base64 válido de JSON errado, cursor de extrato usado em /transfers (Review Focus 4)
def test_malformed_uuid_in_path_returns_422(...)             # Review Focus 3
def test_limit_bounds(...)                                   # 0 e 201 → 422
```

- [ ] **Step 2: Rodar e ver falhar.** `pytest tests/integration/test_queries.py tests/integration/test_api_queries.py -v; echo "exit=$?"` → Expected: FAIL.

- [ ] **Step 3: Implementar** `queries.py` e as rotas. Se o teste de `EXPLAIN` mostrar índice ausente, criar o índice por nova migration Alembic (e `alembic check` continuar verde).

- [ ] **Step 4: Rodar e ver passar.** Mesmo comando, depois `uv run poe check; echo "exit=$?"` → Expected: exit 0.

- [ ] **Step 5: Commit.** `rtk git add src/nexus tests/integration && rtk git commit -m "feat: consultas de conta, extrato e transferências com keyset"`

---

### Task 7: Docker, ADRs e README

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `docs/adr/004-idempotencia.md`, `docs/adr/008-acesso-sincrono.md`
- Modify: `docker-compose.yml`, `docs/adr/003-ledger-partidas-dobradas.md`, `README.md`

- [ ] **Step 1: Dockerfile.** Base `python:3.12-slim` com uv copiado de `ghcr.io/astral-sh/uv` (tag de versão fixa), `uv sync --frozen --no-dev`, `CMD ["uv", "run", "--no-dev", "uvicorn", "nexus.api.main:app", "--host", "0.0.0.0", "--port", "8000"]`. `.dockerignore` exclui `.venv`, `.git`, `.env`, caches, `docs`.

- [ ] **Step 2: Compose.** Serviço `api`: `build: .`, `env_file: .env`, `environment: NEXUS_DATABASE_URL: mysql+pymysql://nexus:nexus@mysql:3306/nexus`, `depends_on: mysql: condition: service_healthy`, `ports: ["127.0.0.1:8000:8000"]`.

- [ ] **Step 3: Verificar de ponta a ponta.** `docker compose up -d --build; uv run poe migrate; uv run poe seed` (a task já usa `--reset`), depois `curl -s localhost:8000/health` → `{"status":"ok"}`; pegar dois `public_id` de contas com saldo (`docker compose exec mysql mysql -unexus -pnexus nexus -e "SELECT BIN_TO_UUID(public_id) ..."`) e `curl -X POST localhost:8000/transfers -H "Idempotency-Key: demo-1" ...` duas vezes → 201 e depois a mesma resposta com `Idempotent-Replayed: true`. Expected exatamente isso; registrar os comandos usados no README.

- [ ] **Step 4: ADRs.** ADR-003: seção "Isolamento" (`READ COMMITTED` + `FOR UPDATE` em ordem de id; por que não `REPEATABLE READ`/`SERIALIZABLE`) e consequência da marca d'água (ids podem ser confirmados fora de ordem; a Fase 5 usa margem de atraso). ADR-004: chave gravada primeiro na mesma transação, hash do pedido, 409, TTL 24 h, reaproveitamento de chave expirada, comportamento sob requisições simultâneas. ADR-008: síncrono; o gargalo é a trava de linha e o pool de conexões; quando mudaria para assíncrono (chamadas externas lentas no caminho, conexões longas).

- [ ] **Step 5: README.** Seção "API": como subir (`uv run poe api` ou `docker compose up`), tabela de endpoints e de respostas do `POST /transfers`, exemplo `curl` do Step 3, link para os ADRs 003/004/008.

- [ ] **Step 6: Commit.** `rtk git add Dockerfile .dockerignore docker-compose.yml docs/adr README.md && rtk git commit -m "docs: ADRs 003/004/008, serviço api no compose e README da API"`

- [ ] **Step 7: Verificação final.** `uv run poe check; echo "exit=$?"` → exit 0; push e CI verde: `rtk git push -u origin fase-2-api`, `rtk gh run list --branch fase-2-api --limit 1` até concluir com sucesso.
