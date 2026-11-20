# Fila de jobs com SKIP LOCKED — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fila de jobs em `analysis_jobs` consumida por workers com `SELECT ... FOR UPDATE SKIP LOCKED`, rodando a detecção de risco e a limpeza de chaves de idempotência.

**Architecture:** `nexus.jobs.queue` tem as operações SQL da fila (enfileirar, pegar, concluir com cerca, falhar com backoff, recuperar órfãos), cada uma numa transação curta via `run_transaction`. `nexus.jobs.worker.Worker` faz o laço, chama os handlers fora da transação de claim e trata sinais. `nexus.jobs.handlers` registra os tipos de job e divide a detecção em jobs (regra de transferência × dia; regra de compartilhamento × período). A detecção da Fase 3 é ajustada para não travar `risk_rules` e para repetir deadlocks.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, pydantic v2, Typer, pytest + Testcontainers.

**Spec:** `docs/superpowers/specs/2026-11-20-fila-de-jobs-design.md` (e `spec.md` §6 Módulo D)

## Global Constraints

- Sem dependências novas. Sem migration (a tabela `analysis_jobs` já existe).
- mypy strict e Ruff limpos; `uv run poe check` verde ao fim de cada task.
- Verificação (`pytest`, `mypy`, `ruff`, `uv run poe check`) roda **sem** `rtk`; git/gh com `rtk`. O código de saída é a verdade (`cmd; echo "exit=$?"`).
- Toda verificação nova vista falhando uma vez antes de passar.
- Datas UTC sem fuso (`datetime` naive) em tudo que vai ao banco.
- Status válidos: `queued`, `running`, `succeeded`, `failed`, `dead`. `max_attempts` padrão 5.
- Backoff: `min(5 s · 2^(n−1), 300 s) · (1 + U[0, 0,25])`. `lock_timeout` padrão 10 min. `poll_interval` padrão 1 s. `last_error` cortado em 2 000 caracteres. Órfãos recuperados até 100 por volta. Limpeza em lotes de 1 000.
- `worker_id` = `"<hostname>:<pid>:<4 hex>"`, no máximo 64 caracteres.
- Mensagens da CLI em português; erro de entrada → `erro: ...` em stderr, saída 1, sem traceback.
- Saída de console sem caracteres fora do cp1252 (sem `→`).

## Review Focus

- Job pego e worker morto exatamente entre o `UPDATE ... running` e o commit: o job não pode ficar `running` sem dono — a mesma transação faz SELECT e UPDATE (teste de claim atômico na Task 2).
- Relógio do worker atrasado em relação ao de quem enfileira: `run_after` gravado por um e lido por outro; ambos usam o relógio Python injetado — teste com `run_after` futuro não pego (Task 2).
- `payload` JSON que volta do driver como `str` (lição da Fase 3): a fila sempre lê pelo Core `select` e o handler recebe `dict` (teste na Task 2).
- Handler que levanta `BaseException` não-`Exception` (`KeyboardInterrupt`) no meio: o job não deve ser marcado `succeeded`; fica `running` e vira órfão — teste na Task 3.
- `nexus jobs enqueue detect` em banco vazio (sem transferências): período vazio, 0 jobs, saída 0 com mensagem clara — teste na Task 5.

---

### Task 1: Detecção paralelizável (ajustes da Fase 3)

**Files:**
- Modify: `src/nexus/risk/catalog.py` (`sync_catalog`)
- Modify: `src/nexus/risk/detect.py` (`run_detection`, nova constante `STATE_RULES`)
- Test: `tests/integration/risk/test_detect.py`

**Interfaces:**
- Consumes: `run_transaction(engine, fn, *, isolation_level="READ COMMITTED")` de `nexus.db.retry`.
- Produces: `STATE_RULES: frozenset[str] = frozenset({"shared_device", "shared_identifier"})` em `nexus.risk.detect`; `sync_catalog(conn, catalog=CATALOG) -> dict[str, int]` com a mesma assinatura, agora sem travar linhas no estado estável; `run_detection` com a mesma assinatura.

- [ ] **Step 1: Write the failing tests**

```python
def test_sync_catalog_does_not_lock_in_steady_state(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        sync_catalog(c)  # estado estável: todas as versões já gravadas e ativas
    holder = clean_db.connect().execution_options(isolation_level="READ COMMITTED")
    tx = holder.begin()
    try:
        sync_catalog(holder)  # transação aberta, sem commit
        with clean_db.connect() as other:
            other = other.execution_options(isolation_level="READ COMMITTED")
            other.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
            with other.begin():
                assert set(sync_catalog(other)) == CODES  # sem 1205
    finally:
        tx.rollback()
        holder.close()


def test_sync_catalog_still_deactivates_old_versions(clean_db: Engine) -> None:
    # insere manualmente high_frequency versão 0 ativa; sync_catalog a desativa e mantém v1 ativa
    ...
    assert active_versions == {("high_frequency", 1)}


def test_state_rules_are_the_sharing_rules() -> None:
    assert STATE_RULES == {"shared_device", "shared_identifier"}
    assert STATE_RULES <= set(RULES)
```

O segundo teste insere `risk_rules(code="high_frequency", version=0, description="antiga", params={}, is_active=1)` antes do `sync_catalog` e lê `SELECT code, version FROM risk_rules WHERE code='high_frequency' AND is_active=1`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/integration/risk/test_detect.py -k "sync_catalog or state_rules" -v`
Expected: `test_sync_catalog_does_not_lock_in_steady_state` FAIL com `OperationalError` 1205; `test_state_rules_are_the_sharing_rules` FAIL com `ImportError`. O teste de desativação passa (comportamento existente que precisa ser mantido).

- [ ] **Step 3: Implement**

- `sync_catalog`: o `UPDATE` ganha `WHERE code = :code AND is_active <> (version = :version)` (em Core: `risk_rules.c.is_active != (risk_rules.c.version == spec.version)`), para só tocar linhas erradas. O `SELECT` do id continua sem `FOR UPDATE`.
- `run_detection`: o corpo de cada regra vira uma função `(conn) -> int` passada a `run_transaction(engine, fn)`; o resto igual.
- `STATE_RULES` em `detect.py`, com comentário: regras que olham o estado acumulado até `period.end` e ignoram `period.start`.

- [ ] **Step 4: Run the risk tests**

Run: `uv run pytest tests/integration/risk -v`
Expected: PASS em tudo, incluindo `test_sliced_runs_equal_full_run` e `test_detect_twice_is_idempotent`.

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/risk tests/integration/risk/test_detect.py
rtk git commit -m "fix: detecção sem trava em risk_rules e com retry de deadlock"
```

---

### Task 2: Operações da fila

**Files:**
- Create: `src/nexus/jobs/__init__.py` (vazio), `src/nexus/jobs/queue.py`
- Test: `tests/unit/test_jobs_backoff.py`, `tests/integration/jobs/__init__.py`, `tests/integration/jobs/test_queue.py`

**Interfaces:**
- Consumes: `run_transaction`, `schema.analysis_jobs`.
- Produces (em `nexus.jobs.queue`):
  - `utc_now() -> datetime` (naive UTC)
  - `@dataclass(frozen=True) class ClaimedJob: id: int; job_type: str; payload: dict[str, Any]; attempts: int; max_attempts: int; claimed_at: datetime`
  - `enqueue(conn: Connection, job_type: str, payload: Mapping[str, Any], *, run_after: datetime, max_attempts: int = 5) -> int`
  - `enqueue_many(conn: Connection, jobs: Sequence[tuple[str, Mapping[str, Any]]], *, run_after: datetime) -> int` (um insert em lote; devolve a quantidade)
  - `claim(engine: Engine, worker_id: str, now: datetime) -> ClaimedJob | None`
  - `complete(engine: Engine, job: ClaimedJob, worker_id: str) -> bool` (False = cerca recusou)
  - `fail(engine: Engine, job: ClaimedJob, worker_id: str, error: str, *, now: datetime, retry_in: timedelta | None) -> str | None` — `retry_in=None` = permanente → `failed`; senão `queued` com `run_after = now + retry_in`, ou `dead` se `job.attempts >= job.max_attempts`. Devolve o novo status, ou None se a cerca recusou.
  - `reclaim_orphans(engine: Engine, now: datetime, lock_timeout: timedelta, *, limit: int = 100) -> int`
  - `has_pending(engine: Engine, now: datetime) -> bool` (há `queued` com `run_after <= now` ou algum `running`)
  - `backoff(attempt: int, *, base: float = 5.0, cap: float = 300.0, jitter: float = 0.25, rand: Callable[[], float] = random.random) -> timedelta`
  - Constante `MAX_ERROR_LENGTH = 2000`.

- [ ] **Step 1: Write the failing unit test** (`tests/unit/test_jobs_backoff.py`)

```python
def test_backoff_doubles_and_caps() -> None:
    zero = lambda: 0.0  # noqa: E731
    assert [backoff(n, rand=zero).total_seconds() for n in (1, 2, 3, 7, 20)] == [5, 10, 20, 300, 300]

def test_backoff_jitter_is_at_most_25_percent() -> None:
    assert backoff(1, rand=lambda: 1.0) == timedelta(seconds=6.25)
```

- [ ] **Step 2: Write the failing integration tests** (`tests/integration/jobs/test_queue.py`, `pytestmark = pytest.mark.integration`, `NOW = datetime(2026, 1, 1, 12)`)

```python
def test_claim_takes_oldest_ready_job_and_marks_running(clean_db): ...
    # enfileira a (run_after=NOW-1min), b (NOW-2min), c (NOW+1min)
    # claim -> b; status running, locked_by == "w1", locked_at == NOW, attempts == 1
    # payload volta como dict igual ao enfileirado

def test_claim_skips_future_and_returns_none_when_empty(clean_db): ...
    # só job com run_after = NOW+1s -> claim(NOW) is None; claim(NOW+1s) pega

def test_claim_skips_locked_row_without_waiting(clean_db): ...
    # dois jobs; conexão A faz SELECT ... FOR UPDATE no primeiro e segura a transação;
    # claim por outra conexão devolve o segundo em < 1 s (innodb_lock_wait_timeout padrão é 50 s)

def test_complete_with_fence(clean_db): ...
    # claim -> complete True -> status succeeded, locked_by/locked_at/last_error NULL
    # job reclamado por outro (locked_by mudado) -> complete do primeiro devolve False e nada muda

def test_fail_retry_dead_and_failed(clean_db): ...
    # fail(retry_in=5s) -> "queued", run_after == NOW+5s, last_error preenchido, locked_by NULL
    # com attempts == max_attempts -> "dead"; retry_in=None -> "failed"
    # erro de 5 000 caracteres é gravado com 2 000

def test_reclaim_orphans(clean_db): ...
    # job running com locked_at = NOW-11min -> reclaim(NOW, 10min) == 1 -> queued, run_after == NOW,
    #   last_error contém "órfão"; running com locked_at = NOW-9min fica intocado
    # órfão com attempts == max_attempts -> dead

def test_has_pending(clean_db): ...
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest tests/unit/test_jobs_backoff.py tests/integration/jobs/test_queue.py -v`
Expected: FAIL na coleta com `ModuleNotFoundError: nexus.jobs`.

- [ ] **Step 4: Implement `src/nexus/jobs/queue.py`**

- `claim`: dentro de `run_transaction`, o `SELECT ... WHERE status='queued' AND run_after <= :now ORDER BY run_after, id LIMIT 1` com `.with_for_update(skip_locked=True)`, seguido do `UPDATE` de posse, na mesma transação.
- `complete`/`fail`: `UPDATE ... WHERE id = :id AND status = 'running' AND locked_by = :worker AND locked_at = :claimed_at`; `rowcount == 0` → cerca recusou.
- `reclaim_orphans`: `SELECT id, attempts, max_attempts, locked_by ... WHERE status='running' AND locked_at < :cutoff ORDER BY id LIMIT :limit FOR UPDATE SKIP LOCKED`, depois um `UPDATE` por destino (queued / dead), mensagem `"órfão: worker {locked_by} não concluiu em {lock_timeout}"`.
- `payload` sempre lido por `select(analysis_jobs.c.payload)` do Core (vem como `dict`).

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/unit/test_jobs_backoff.py tests/integration/jobs/test_queue.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
rtk git add src/nexus/jobs tests/unit/test_jobs_backoff.py tests/integration/jobs
rtk git commit -m "feat: operações da fila de jobs com SKIP LOCKED"
```

---

### Task 3: Worker

**Files:**
- Create: `src/nexus/jobs/worker.py`
- Modify: `src/nexus/api/logging.py` (adicionar `job_id_var`; `JsonFormatter` inclui `"job_id"`)
- Test: `tests/unit/test_api_logging.py`, `tests/unit/test_jobs_worker_id.py`, `tests/integration/jobs/test_worker.py`

**Interfaces:**
- Consumes: tudo de `nexus.jobs.queue` (Task 2).
- Produces (em `nexus.jobs.worker`):
  - `class InvalidJobError(Exception)` — erro permanente.
  - `Handler = Callable[[Engine, dict[str, Any]], None]`
  - `make_worker_id() -> str`
  - `class Worker:` `__init__(self, engine: Engine, handlers: Mapping[str, Handler], *, worker_id: str | None = None, clock: Callable[[], datetime] = utc_now, poll_interval: float = 1.0, lock_timeout: timedelta = timedelta(minutes=10), retry_delay: Callable[[int], timedelta] = backoff)`; `run(self, *, until_empty: bool = False) -> int` (devolve quantos jobs processou); `stop(self) -> None`.
  - `install_signal_handlers(worker: Worker) -> None` — SIGTERM e SIGINT chamam `worker.stop()`.
  - `job_id_var: ContextVar[int | None]` em `nexus.api.logging`.

- [ ] **Step 1: Write the failing tests**

Unitários:

```python
def test_formatter_includes_job_id() -> None:
    token = job_id_var.set(42)
    try:
        data = json.loads(JsonFormatter().format(logging.makeLogRecord({"msg": "x"})))
    finally:
        job_id_var.reset(token)
    assert data["job_id"] == 42

def test_worker_id_shape() -> None:
    wid = make_worker_id()
    host, pid, suffix = wid.rsplit(":", 2)
    assert pid == str(os.getpid()) and len(suffix) == 4 and len(wid) <= 64
```

Integração (`tests/integration/jobs/test_worker.py`; helper `_worker(engine, handlers, **kw)` com `poll_interval=0.01`, `retry_delay=lambda n: timedelta(0)`):

```python
def test_parallel_workers_never_run_a_job_twice(clean_db): ...
    # 60 jobs "record"; handler grava job_id numa lista sob Lock e dorme 5 ms;
    # 4 threads, cada uma com seu Worker(...).run(until_empty=True), iniciadas por Barrier
    # assert sorted(lista) == sorted(ids) (cada job exatamente uma vez)
    # assert todos os 60 com status succeeded; soma dos retornos de run() == 60

def test_failing_job_is_retried_then_dead(clean_db): ...
    # job com max_attempts=3, handler sempre levanta RuntimeError("boom")
    # run(until_empty=True) -> status dead, attempts 3, last_error contém "RuntimeError: boom"

def test_job_succeeds_after_transient_failure(clean_db): ...
    # handler falha na 1ª chamada e passa na 2ª -> succeeded, attempts 2

def test_unknown_type_and_invalid_payload_fail_permanently(clean_db): ...
    # job_type "nao_existe" -> failed, attempts 1
    # handler que levanta InvalidJobError -> failed, attempts 1

def test_lost_job_result_is_discarded_and_logged(clean_db, caplog): ...
    # handler, durante a execução, muda locked_by do próprio job para "outro" (simula recuperação)
    # -> status continua running com locked_by "outro"; log "job_lost" com job_id

def test_sigterm_finishes_current_job_and_stops(clean_db): ...
    # dois jobs; o handler do primeiro chama signal.raise_signal(signal.SIGTERM) e continua;
    # worker com install_signal_handlers, run() em loop infinito (until_empty=False) na thread principal
    # -> run() retorna 1; primeiro succeeded; segundo queued com attempts 0
    # restaura os handlers de sinal originais no finally

def test_keyboard_interrupt_in_handler_leaves_job_running(clean_db): ...
    # handler levanta KeyboardInterrupt -> run() propaga; status running (vira órfão depois)

def test_worker_reclaims_orphans_before_claiming(clean_db): ...
    # job running com locked_at vencido (clock - 11 min) -> worker o recupera e conclui: succeeded

def test_logs_carry_job_id(clean_db, caplog): ...
    # handler faz logging.getLogger("x").info("dentro"); o registro tem job_id == id do job
    # (verificar via JsonFormatter().format(record) nos caplog.records)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/unit/test_api_logging.py tests/unit/test_jobs_worker_id.py tests/integration/jobs/test_worker.py -v`
Expected: FAIL com `ImportError` (`job_id_var`, `nexus.jobs.worker`).

- [ ] **Step 3: Implement**

- `Worker.run`: laço `while not stopped`: `reclaim_orphans` → `claim` → se nada: `until_empty and not has_pending(...)` → sai; senão `self._stop_event.wait(poll_interval)`. Com job: `job_id_var.set`, log `job_claimed`, procura handler (ausente → `fail(retry_in=None)` com `"tipo de job desconhecido: <t>"`), chama-o; `InvalidJobError` → `fail(retry_in=None)`; outra `Exception` → `fail(retry_in=retry_delay(job.attempts))`; sucesso → `complete`. Cerca recusada → log `job_lost`. Logs `job_succeeded`, `job_retry`, `job_dead`, `job_failed`, `jobs_reclaimed` (quando > 0), `worker_stopping`. `BaseException` que não é `Exception` não é capturada.
- `stop()` seta um `threading.Event`; a espera usa `event.wait(poll_interval)`.
- `last_error` = `f"{type(exc).__name__}: {exc}"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/unit tests/integration/jobs -v`
Expected: PASS.

- [ ] **Step 5: Prove the duplicate test catches the defect**

Troque temporariamente `.with_for_update(skip_locked=True)` por nada em `claim` e rode `uv run pytest tests/integration/jobs/test_worker.py::test_parallel_workers_never_run_a_job_twice -v`.
Expected: FAIL (job executado mais de uma vez). Desfaça a troca e rode de novo: PASS. Registre o resultado no ledger.

- [ ] **Step 6: Commit**

```bash
rtk git add src/nexus/jobs/worker.py src/nexus/api/logging.py tests/unit tests/integration/jobs/test_worker.py
rtk git commit -m "feat: worker da fila com backoff, cerca, órfãos e encerramento gracioso"
```

---

### Task 4: Tipos de job

**Files:**
- Create: `src/nexus/jobs/handlers.py`
- Test: `tests/integration/jobs/test_handlers.py`

**Interfaces:**
- Consumes: `run_detection`, `STATE_RULES`, `RULES`, `sync_catalog` (Task 1); `enqueue_many`, `utc_now` (Task 2); `Handler`, `InvalidJobError` (Task 3); `schema.idempotency_keys`.
- Produces (em `nexus.jobs.handlers`):
  - `RISK_DETECTION = "risk_detection"`, `PURGE_IDEMPOTENCY_KEYS = "purge_idempotency_keys"`
  - `class DetectionPayload(BaseModel)` (frozen, extra=forbid): `rule: str`, `from_: datetime = Field(alias="from")`, `to: datetime`; valida `rule in RULES` e `from_ <= to`.
  - `detection_jobs(period: Period, codes: Sequence[str] | None = None) -> list[tuple[str, dict[str, Any]]]` — pura; levanta `ValueError` para regra desconhecida.
  - `enqueue_detection(engine: Engine, period: Period, codes: Sequence[str] | None = None, *, now: datetime) -> int` — sincroniza o catálogo e enfileira, numa transação.
  - `purge_expired_keys(engine: Engine, now: datetime, *, batch: int = 1000) -> int`
  - `HANDLERS: dict[str, Handler]`

- [ ] **Step 1: Write the failing tests**

```python
P = Period(datetime(2026, 1, 1, 6), datetime(2026, 1, 3, 12))  # 3 dias UTC, bordas parciais

def test_detection_jobs_split_transfer_rules_by_day() -> None:
    jobs = detection_jobs(P)
    hf = [p for t, p in jobs if p["rule"] == "high_frequency"]
    assert [(p["from"], p["to"]) for p in hf] == [
        ("2026-01-01T06:00:00", "2026-01-02T00:00:00"),
        ("2026-01-02T00:00:00", "2026-01-03T00:00:00"),
        ("2026-01-03T00:00:00", "2026-01-03T12:00:00"),
    ]
    assert len(jobs) == 3 * 3 + 2
    assert {t for t, _ in jobs} == {RISK_DETECTION}

def test_detection_jobs_state_rules_get_whole_period() -> None:
    sd = [p for _, p in detection_jobs(P) if p["rule"] == "shared_device"]
    assert sd == [{"rule": "shared_device", "from": "2026-01-01T06:00:00", "to": "2026-01-03T12:00:00"}]

def test_detection_jobs_empty_period_and_unknown_rule() -> None:
    assert detection_jobs(Period(P.start, P.start)) == []
    with pytest.raises(ValueError, match="nao_existe"):
        detection_jobs(P, ["nao_existe"])

def test_detection_via_queue_equals_full_run(clean_db) -> None:
    # perfil tiny (seed 1) -> run_detection(periodo inteiro) -> _alert_contents (copiar o helper de
    # test_detect.py para um módulo compartilhado tests/integration/risk/alerts.py) -> apaga alertas
    # -> enqueue_detection -> 3 Workers(HANDLERS) em threads run(until_empty=True)
    # -> conteúdo idêntico; todos os jobs succeeded

def test_invalid_detection_payload_fails_permanently(clean_db) -> None:
    # payload {"rule": "nao_existe", "from": ..., "to": ...} e payload {} -> status failed

def test_purge_deletes_only_expired_keys_in_batches(clean_db) -> None:
    # 2 500 chaves vencidas + 3 válidas; purge_expired_keys(engine, now, batch=1000) == 2500; restam 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/integration/jobs/test_handlers.py -v`
Expected: FAIL com `ModuleNotFoundError: nexus.jobs.handlers`.

- [ ] **Step 3: Implement `src/nexus/jobs/handlers.py`**

- Datas no payload como `datetime.isoformat()` naive. Dias cortados em meia-noite UTC.
- Handler de detecção: `DetectionPayload.model_validate(payload)`; `ValidationError` → `InvalidJobError`; chama `run_detection(engine, Period(p.from_, p.to), codes=[p.rule])`.
- Purga: laço `DELETE FROM idempotency_keys WHERE expires_at < :now ORDER BY id LIMIT :batch` via `run_transaction` até `rowcount < batch`. O handler usa `utc_now()`.
- Mover `_alert_contents` de `tests/integration/risk/test_detect.py` para `tests/integration/risk/alerts.py` como `alert_contents(engine)` e importar nos dois testes.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/integration/jobs tests/integration/risk/test_detect.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/jobs/handlers.py tests/integration/jobs/test_handlers.py tests/integration/risk
rtk git commit -m "feat: jobs de detecção por regra e dia e de limpeza de chaves de idempotência"
```

---

### Task 5: CLI, Docker Compose e documentação

**Files:**
- Modify: `src/nexus/cli.py` (sub-app `jobs` com `enqueue detect`, `enqueue purge-idempotency`, `status`; comando `worker`)
- Modify: `docker-compose.yml` (serviço `worker`)
- Create: `docs/adr/006-fila-em-mysql.md`
- Modify: `README.md` (seção "Fila de jobs"), `src/nexus/api/logging.py` só se `configure_logging` precisar ser reusada pelo worker (já é)
- Test: `tests/integration/jobs/test_cli.py`

**Interfaces:**
- Consumes: `enqueue_detection`, `HANDLERS`, `PURGE_IDEMPOTENCY_KEYS` (Task 4); `Worker`, `install_signal_handlers` (Task 3); `enqueue`, `utc_now` (Task 2); `data_period`, `_utc_naive` (cli existente).
- Produces: comandos `nexus jobs enqueue detect [--from --to --rule]`, `nexus jobs enqueue purge-idempotency`, `nexus jobs status`, `nexus worker [--until-empty] [--poll-interval S] [--lock-timeout S]`.

- [ ] **Step 1: Write the failing tests** (mesmo padrão `_cli` de `test_detect.py`, com `monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)`)

```python
def test_enqueue_detect_then_worker_until_empty(clean_db, mysql_url, monkeypatch): ...
    # tiny -> "jobs enqueue detect" exit 0, saída contém "jobs criados" e o número
    # -> "worker --until-empty --poll-interval 0.01" exit 0
    # -> "jobs status" exit 0, saída contém "succeeded" e o total
    # -> risk_alerts não vazio

def test_enqueue_detect_on_empty_database_creates_nothing(clean_db, mysql_url, monkeypatch): ...
    # exit 0, saída contém "0 jobs criados"

def test_enqueue_purge(clean_db, mysql_url, monkeypatch): ...
    # exit 0; 1 job purge_idempotency_keys queued

def test_jobs_cli_input_errors(clean_db, mysql_url, monkeypatch): ...
    # período invertido, regra desconhecida, data inválida -> exit 1, "erro:", sem "Traceback"

def test_status_shows_recent_dead_errors(clean_db, mysql_url, monkeypatch): ...
    # job dead com last_error "RuntimeError: boom" -> status mostra "boom"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/integration/jobs/test_cli.py -v`
Expected: FAIL (comando `jobs` inexistente, exit code 2).

- [ ] **Step 3: Implement**

- `jobs_app = typer.Typer(...)`, `enqueue_app` dentro dele; `app.add_typer(jobs_app, name="jobs")`.
- `enqueue detect` imprime `f"{n} jobs criados"` e o período; `ValueError` → `erro:` e saída 1.
- `status`: tabela status × job_type com contagens, total, e até 5 últimos `dead`/`failed` (`id`, `job_type`, `last_error` cortado em 120 caracteres).
- `worker`: `configure_logging()`, `Worker(engine, HANDLERS, poll_interval=..., lock_timeout=timedelta(seconds=...))`, `install_signal_handlers`, `run(until_empty=...)`, imprime `f"{n} jobs processados"`; `engine.dispose()` no `finally`.
- Compose: serviço `worker` com `build: .`, `env_file: .env`, a mesma `NEXUS_DATABASE_URL` da API, `command: ["/app/.venv/bin/nexus", "worker"]`, `stop_signal: SIGTERM`, `stop_grace_period: 30s`, `depends_on` mysql healthy. Confirmar que o binário `nexus` existe na imagem (`docker compose run --rm worker nexus --help` se o Docker estiver disponível; senão registrar no ledger que não foi verificado).
- ADR-006: contexto, decisão (tabela + `SKIP LOCKED`, claim curto, cerca, pelo menos uma vez, handlers idempotentes), consequências e limites (polling de 1 s, sem heartbeat → `lock_timeout` > job mais longo, vazão), alternativas (Celery/Redis, Kafka, `GET_LOCK`).
- README: seção "Fila de jobs" após "Detecção de risco": ciclo de vida (diagrama do design), comandos, exemplo `docker compose up -d --scale worker=3` + `nexus jobs enqueue detect` + `nexus jobs status`.

- [ ] **Step 4: Run tests and the full check**

Run: `uv run pytest tests/integration/jobs/test_cli.py -v` → PASS.
Run: `uv run poe check; echo "exit=$?"` → `exit=0`.

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/cli.py docker-compose.yml docs/adr/006-fila-em-mysql.md README.md tests/integration/jobs/test_cli.py
rtk git commit -m "feat: comandos da fila e worker, serviço no Compose e ADR-006"
```
