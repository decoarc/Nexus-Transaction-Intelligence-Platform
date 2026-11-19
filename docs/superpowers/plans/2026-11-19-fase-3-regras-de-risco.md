# Fase 3 — Regras de risco: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cinco regras de risco em SQL que gravam alertas idempotentes com evidências, e um relatório versionado de precisão e recall contra o *ground truth* do gerador.

**Architecture:** Pacote `nexus.risk`. Cada regra é uma consulta pura `detect(conn, params, period) -> list[Hit]` que não grava nada; `persist_hits` transforma hits em alertas e evidências de forma idempotente; `run_detection` orquestra catálogo + regras + gravação. O relatório reusa as consultas puras para a varredura de limites e lê os alertas gravados para os números principais.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 Core (SQL textual onde a consulta é a vitrine: window function, CTE recursiva), MySQL 8.4, Typer, pytest + Testcontainers, mypy strict, Ruff.

**Spec:** `docs/superpowers/specs/2026-11-19-fase-3-regras-de-risco-design.md` (aprovado) e `spec.md` §6 Módulo C.

## Global Constraints

- Tudo das Fases 1–2: Python 3.12, SQLAlchemy Core síncrono, timestamps naive UTC no banco, mypy strict, Ruff, testes de integração contra MySQL real (`clean_db`), verificação sem `rtk` com exit code, toda verificação nova vista falhando uma vez, git com `rtk git`.
- Regras consideram só transferências `status = 'posted'` e **excluem toda transferência em que a conta `system` (id 1, `kind = 'system'`) é origem ou destino**; nenhuma regra alerta a conta `system`.
- Regras de transferência: o fato gatilho está em `[from, to)`; o cálculo pode olhar para trás de `from` (1 h, 24 h, 72 h). Regras de compartilhamento: estado acumulado com vínculos `< to`, ignorando `from`.
- `window_start` = meia-noite UTC do dia do gatilho; `window_end` = `window_start` + 1 dia; no máximo um alerta por `(rule_id, account_id, window_start)`.
- Limites padrão: `high_frequency` ≥ 20 envios em 1 h; `destination_concentration` ≥ 8 origens distintas em 24 h; `circular_transfer` anel de 3 a 6 contas em até 72 h; `shared_device` ≥ 3 clientes distintos; `shared_identifier` ≥ 3 clientes distintos.
- Identificadores de PII só como hash/id; nunca valor em claro em evidências ou relatório.
- Branch `fase-3-risco` (a partir de `fase-2-api`).

## Review Focus

1. **Grupo que cresce** (um 4º cliente entra num dispositivo que já tinha 3): os alertas existentes não podem ser recriados com outra janela; só o novo membro ganha alerta → teste na Task 4 (`test_shared_group_growth_keeps_existing_alerts`).
2. **Rodar em fatias** (período inteiro × dois meio-períodos) deve gerar exatamente os mesmos alertas → teste na Task 5 (`test_sliced_runs_equal_full_run`).
3. **Transferências rejeitadas e da conta `system`** não contam em nenhuma regra (uma rajada de 25 envios rejeitados não alerta; o depósito inicial não alerta) → testes nas Tasks 2 e 3.
4. **Grafo denso** (8 contas, todas transferindo entre si várias vezes em 72 h) não pode explodir a CTE recursiva nem gerar alertas duplicados → teste na Task 3 (`test_dense_graph_terminates_and_dedupes`).
5. **Período vazio ou invertido** (`from >= to`): período vazio não grava nada; invertido é erro claro na CLI (exit 1, sem traceback) → testes nas Tasks 1 e 5.

---

## Estrutura de arquivos

| Arquivo | Responsabilidade |
| --- | --- |
| `src/nexus/risk/__init__.py` | vazio |
| `src/nexus/risk/model.py` | `Period`, `Evidence`, `Hit`, `RuleSpec`, `day_window` |
| `src/nexus/risk/catalog.py` | `CATALOG`, `sync_catalog` |
| `src/nexus/risk/persist.py` | `persist_hits` |
| `src/nexus/risk/rules/velocity.py` | `high_frequency`, `destination_concentration` |
| `src/nexus/risk/rules/cycles.py` | `circular_transfer` |
| `src/nexus/risk/rules/sharing.py` | `shared_device`, `shared_identifier` |
| `src/nexus/risk/detect.py` | `RULES`, `run_detection`, `data_period` |
| `src/nexus/risk/report.py` | métricas, varredura, markdown |
| `src/nexus/cli.py` | comandos `detect` e `report` |
| `tests/integration/risk_factories.py` | contas, transferências, dispositivos e identificadores construídos à mão |
| `docs/results/precision-recall.md` | relatório gerado e versionado |

---

### Task 1: Modelo, catálogo e gravação idempotente

**Files:**
- Create: `src/nexus/risk/__init__.py`, `model.py`, `catalog.py`, `persist.py`, `tests/integration/risk_factories.py`
- Test: `tests/unit/risk/test_model.py`, `tests/integration/risk/test_persist.py`

**Interfaces:**
- Produces (model): `Period(start: datetime, end: datetime)` frozen, naive UTC, `__post_init__` levanta `ValueError` se `start > end` (igual é período vazio válido); `EvidenceType = Literal["transfer","account","device","identifier","path"]`; `Evidence(type: EvidenceType, ref_id: int | None, details: dict[str, Any] | None = None)`; `Hit(account_id: int, trigger_at: datetime, severity: Literal["low","medium","high"], evidence: tuple[Evidence, ...] = (), details: dict[str, Any] | None = None)`; `RuleSpec(code: str, version: int, description: str, params: dict[str, Any])`; `day_window(at: datetime) -> tuple[datetime, datetime]`.
- Produces (catalog): `CATALOG: tuple[RuleSpec, ...]` com os 5 códigos, versão 1 e os parâmetros padrão (`high_frequency {"min_count":20,"window_minutes":60}`, `destination_concentration {"min_sources":8,"window_hours":24}`, `circular_transfer {"min_length":3,"max_length":6,"max_hours":72}`, `shared_device {"min_customers":3}`, `shared_identifier {"min_customers":3}`); `sync_catalog(conn: Connection, catalog: Sequence[RuleSpec] = CATALOG) -> dict[str, int]` (código → `risk_rules.id` da versão ativa; insere versões ausentes, `is_active = 0` nas versões anteriores do mesmo código).
- Produces (persist): `persist_hits(conn: Connection, rule_id: int, hits: Iterable[Hit]) -> int` — nº de alertas **novos**; hits do mesmo `(account_id, dia)` colapsam no de menor `trigger_at`; alerta já existente não ganha evidência nova. Detecção de existente via chave única (`INSERT` dentro de `begin_nested()` capturando 1062, como `nexus.transfers.idempotency.claim`), para continuar correto quando as regras rodarem como jobs concorrentes.
- Produces (factories): `customer(conn) -> int`; `account(conn, customer_id: int | None = None) -> int` (cria cliente se `None`); `transfer(conn, src: int, dst: int, at: datetime, amount: int = 10_00, status: str = "posted") -> int` (grava partidas e saldos coerentes quando `posted`; garante a conta `system` id 1); `device(conn) -> int`; `link_device(conn, account_id: int, device_id: int, first_seen: datetime) -> None`; `identifier(conn, customer_id: int, type: str, value_hash: bytes, created_at: datetime) -> None`. Reusar `tests/integration/factories.py` onde servir.

- [ ] **Step 1: Testes que falham**

```python
# tests/unit/risk/test_model.py
def test_day_window_is_utc_midnight(): assert day_window(datetime(2026,1,3,23,59)) == (datetime(2026,1,3), datetime(2026,1,4))
def test_period_rejects_inverted(): with pytest.raises(ValueError): Period(datetime(2026,1,2), datetime(2026,1,1))
def test_empty_period_is_valid(): Period(t, t)

# tests/integration/risk/test_persist.py
def test_sync_catalog_inserts_once(clean_db)              # 2 chamadas → 5 linhas, mesmos ids
def test_new_version_deactivates_previous(clean_db)       # catálogo com high_frequency v2 → v1 is_active=0, mapa aponta para v2
def test_persist_is_idempotent(clean_db)                  # 2 hits (contas a, b) → 2; de novo → 0; evidências não duplicam
def test_same_account_same_day_collapses(clean_db)        # 2 hits da mesma conta no mesmo dia → 1 alerta, window_start = meia-noite, evidência do primeiro
def test_alert_window_and_severity(clean_db)              # window_end - window_start == 1 dia; severity gravada
def test_persist_empty_hits_returns_zero(clean_db)        # Review Focus 5
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/unit/risk tests/integration/risk/test_persist.py -q; echo "exit=$?"` → FAIL (`ModuleNotFoundError: nexus.risk`).
- [ ] **Step 3: Implementar** `model.py`, `catalog.py`, `persist.py`, `risk_factories.py`.
- [ ] **Step 4: Rodar e ver passar.** Mesmo comando → todos passed.
- [ ] **Step 5: Commit.** `rtk git add src/nexus/risk tests/unit/risk tests/integration/risk tests/integration/risk_factories.py && rtk git commit -m "feat: modelo, catálogo e gravação idempotente de alertas"`

---

### Task 2: Regras de velocidade (`high_frequency`, `destination_concentration`)

**Files:**
- Create: `src/nexus/risk/rules/__init__.py`, `src/nexus/risk/rules/velocity.py`
- Test: `tests/integration/risk/test_velocity.py`

**Interfaces:**
- Consumes: `Period`, `Hit`, `Evidence` (Task 1); factories (Task 1).
- Produces: `high_frequency(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]`; `destination_concentration(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]`. Assinatura comum a todas as regras: `RuleFn = Callable[[Connection, Mapping[str, Any], Period], list[Hit]]` (definir em `model.py`).
- `high_frequency`: `COUNT(*) OVER (PARTITION BY source_account_id ORDER BY created_at RANGE BETWEEN INTERVAL :window MINUTE PRECEDING AND CURRENT ROW)` sobre transferências desde `start - window` até `end`; gatilho = linhas em `[start, end)` com contagem ≥ `min_count`; um hit por (conta, dia) com o primeiro gatilho; evidência: as transferências da janela do gatilho (até 50) e `details {"count", "sum_cents"}`. Severidade: `high` se contagem ≥ 2×limite, `medium` se ≥ 1,5×, senão `low`.
- `destination_concentration`: para cada transferência recebida em `[start, end)`, origens distintas para o mesmo destino em `(created_at - window, created_at]` (MySQL não tem `COUNT(DISTINCT) OVER`: usar agregação com self-join/subconsulta correlacionada); gatilho = primeira recebida do dia que atinge `min_sources`; evidência: transferências da janela (até 50) e `details {"distinct_sources", "sum_cents"}`. Mesma regra de severidade.

- [ ] **Step 1: Testes que falham**

```python
def test_high_frequency_fires_at_threshold(clean_db)          # 20 envios em 59 min → 1 hit, trigger = 20º envio
def test_high_frequency_ignores_19(clean_db)                  # 19 envios em 1 h → nada
def test_high_frequency_window_edge(clean_db)                 # 20 envios espalhados por 61 min (1º fora da janela do 20º) → nada
def test_high_frequency_looks_back_before_period(clean_db)    # 10 envios antes de from, 10 depois, todos em 1 h → hit (gatilho dentro)
def test_high_frequency_trigger_outside_period_ignored(clean_db)  # mesma rajada inteira antes de from → nada
def test_rejected_and_system_transfers_do_not_count(clean_db)     # 25 rejeitadas → nada; 30 envios da conta system → nada (Review Focus 3)
def test_concentration_fires_with_8_distinct_sources(clean_db)    # 8 origens → destino em 23 h → hit no destino
def test_concentration_counts_distinct_not_transfers(clean_db)    # 3 origens × 5 envios → nada
def test_concentration_window_is_24h(clean_db)                    # 8 origens espalhadas por 25 h → nada
def test_evidence_lists_window_transfers(clean_db)                # tipos 'transfer', ref_ids corretos, details com count/sum
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/risk/test_velocity.py -q; echo "exit=$?"` → FAIL (módulo inexistente).
- [ ] **Step 3: Implementar** `velocity.py`.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit.** `rtk git add src/nexus/risk tests/integration/risk && rtk git commit -m "feat: regras de alta frequência e concentração em destino"`

---

### Task 3: Transferência circular (CTE recursiva)

**Files:**
- Create: `src/nexus/risk/rules/cycles.py`
- Test: `tests/integration/risk/test_cycles.py`

**Interfaces:**
- Consumes: `RuleFn`, `Period`, `Hit`, `Evidence` (Tasks 1–2).
- Produces: `circular_transfer(conn: Connection, params: Mapping[str, Any], period: Period) -> list[Hit]`.
- Algoritmo (`WITH RECURSIVE`): base = transferências elegíveis com `created_at ∈ [start - max_hours, end)`, guardando `origin`, `current`, `started_at`, `last_at`, `depth = 1`, caminho de contas (`CAST(CONCAT(',', src, ',', dst, ',') AS CHAR(512))`) e de transferências; passo = transferência elegível saindo de `current` com `created_at > last_at` e `≤ started_at + max_hours`, `depth < max_length`, destino ainda não no caminho **ou** destino = `origin` (fecha); caminhos fechados não expandem. Anel = caminho fechado com `depth ≥ min_length` cuja transferência de fechamento está em `[start, end)`. Um hit por conta do anel, `trigger_at` = horário do fechamento; evidência `path` com `details {"accounts": [...], "transfers": [...]}` ordenados. Anéis repetidos (mesma rotação começando em outra conta) colapsam por conta/dia em `persist_hits`. Severidade: `high` para 5–6 contas, `medium` para 4, `low` para 3.

- [ ] **Step 1: Testes que falham**

```python
def test_ring_of_3_and_of_6_detected(clean_db)          # cada conta do anel recebe hit; path ordenado
def test_ring_of_7_not_detected(clean_db)
def test_out_of_order_ring_not_detected(clean_db)       # A→B às 10h, B→C às 9h, C→A às 11h → nada
def test_ring_longer_than_72h_not_detected(clean_db)
def test_two_account_ping_pong_not_a_ring(clean_db)     # A→B, B→A → nada (min_length 3)
def test_ring_closing_inside_period_with_start_before(clean_db)   # começa antes de from, fecha dentro → detectado
def test_dense_graph_terminates_and_dedupes(clean_db)   # 8 contas, todas para todas 2× em 72 h → termina em < 30 s; persist gera ≤ 1 alerta por conta/dia (Review Focus 4)
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/risk/test_cycles.py -q; echo "exit=$?"` → FAIL.
- [ ] **Step 3: Implementar** `cycles.py`.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit.** `rtk git add src/nexus/risk tests/integration/risk && rtk git commit -m "feat: detecção de transferência circular por CTE recursiva"`

---

### Task 4: Compartilhamento (`shared_device`, `shared_identifier`)

**Files:**
- Create: `src/nexus/risk/rules/sharing.py`
- Test: `tests/integration/risk/test_sharing.py`

**Interfaces:**
- Consumes: `RuleFn`, `Period`, `Hit`, `Evidence`, factories.
- Produces: `shared_device(conn, params, period) -> list[Hit]`; `shared_identifier(conn, params, period) -> list[Hit]`.
- Vínculos considerados: `account_devices.first_seen_at < period.end`; `customer_identifiers.created_at < period.end`; `period.start` ignorado. Contas `system` fora.
- Grupo = mesmo `device_id` (ou mesmo `(type, value_hash)`) com ≥ `min_customers` clientes distintos. **Gatilho estável por conta**: `trigger_at = max(instante em que o grupo atingiu min_customers clientes, vínculo da própria conta)` — assim um membro novo não muda a janela dos antigos. `shared_identifier` alerta todas as contas dos clientes do grupo, com o vínculo do cliente.
- Evidência: `device` (`ref_id = device_id`) ou `identifier` (`ref_id = customer_identifiers.id` da conta, `details {"type", "group_customers": n}`), e `details {"other_accounts": [...]}` (até 20). Severidade: `high` ≥ 5 clientes, `medium` 4, `low` 3.

- [ ] **Step 1: Testes que falham**

```python
def test_device_shared_by_3_customers(clean_db)              # 3 hits; trigger = 3º vínculo para os 2 primeiros
def test_device_shared_by_2_customers_ignored(clean_db)
def test_same_customer_two_accounts_counts_once(clean_db)    # 1 cliente com 2 contas + 1 outro → 2 clientes → nada
def test_links_after_period_end_ignored(clean_db)            # 3º vínculo em to → nada
def test_links_before_period_start_count(clean_db)           # vínculos de 1 ano antes → detectado
def test_identifier_shared_by_3_customers_alerts_all_accounts(clean_db)  # cliente com 2 contas → ambas alertadas
def test_identifier_types_do_not_mix(clean_db)               # mesmo hash como phone e email → grupos distintos
def test_shared_group_growth_keeps_existing_alerts(clean_db) # 3 membros persistidos; 4º entra depois; detect com to maior → só 1 alerta novo (Review Focus 1)
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/risk/test_sharing.py -q; echo "exit=$?"` → FAIL.
- [ ] **Step 3: Implementar** `sharing.py`.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit.** `rtk git add src/nexus/risk tests/integration/risk && rtk git commit -m "feat: regras de dispositivo e identificador compartilhados"`

---

### Task 5: Orquestração e `nexus detect`

**Files:**
- Create: `src/nexus/risk/detect.py`
- Modify: `src/nexus/cli.py`
- Test: `tests/integration/risk/test_detect.py`

**Interfaces:**
- Consumes: `CATALOG`, `sync_catalog`, `persist_hits` (Task 1); as 5 regras (Tasks 2–4).
- Produces: `RULES: Mapping[str, RuleFn]` (código → função); `DetectionReport(new_alerts: dict[str, int], seconds: float)`; `run_detection(engine: Engine, period: Period, *, codes: Sequence[str] | None = None) -> DetectionReport` (uma transação por regra: sincroniza catálogo, roda a consulta com os `params` da versão ativa lidos de `risk_rules`, persiste); `data_period(conn: Connection) -> Period` (do menor `created_at` de transferências não-system até o maior + 1 µs; período vazio se não houver transferências).
- CLI: `nexus detect [--from ISO] [--to ISO] [--rule CODE ...]`; sem datas usa `data_period`; datas sem fuso = UTC; `from > to` ou código desconhecido → `erro: ...` em stderr, exit 1, sem traceback; imprime uma linha por regra com alertas novos e o tempo.

- [ ] **Step 1: Testes que falham**

```python
def test_detect_on_tiny_profile_alerts_planted_cases(clean_db)   # load_dataset(tiny, seed=1) → run_detection(data_period) → cada regra ≥ 1 alerta; nenhum alerta na conta system
def test_detect_twice_is_idempotent(clean_db)                    # 2ª execução: new_alerts todos 0; contagens de risk_alerts e alert_evidence iguais
def test_sliced_runs_equal_full_run(clean_db)                    # Review Focus 2: período inteiro vs. 2 metades em banco recarregado → mesmo conjunto (regra, conta, window_start)
def test_detect_only_selected_rules(clean_db)                    # codes=["shared_device"] → só alertas dessa regra
def test_cli_detect_prints_and_exits_zero(clean_db)              # CliRunner; NEXUS_DATABASE_URL apontando para o container
def test_cli_detect_inverted_period_and_unknown_rule(clean_db)   # exit 1, "erro:" em stderr, sem "Traceback" (Review Focus 5)
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/integration/risk/test_detect.py -q; echo "exit=$?"` → FAIL.
- [ ] **Step 3: Implementar** `detect.py` e o comando `detect` em `cli.py`.
- [ ] **Step 4: Rodar e ver passar**; depois, com o compose do projeto: `uv run poe seed; uv run nexus detect` → imprime as 5 regras, exit 0; registrar o tempo total no ledger.
- [ ] **Step 5: Commit.** `rtk git add src/nexus tests/integration/risk && rtk git commit -m "feat: orquestração das regras e comando nexus detect"`

---

### Task 6: Relatório de precisão e recall

**Files:**
- Create: `src/nexus/risk/report.py`, `docs/results/precision-recall.md` (gerado)
- Modify: `src/nexus/cli.py`, `pyproject.toml` (task poe `report`), `README.md`
- Test: `tests/unit/risk/test_metrics.py`, `tests/integration/risk/test_report.py`

**Interfaces:**
- Consumes: `RULES`, `CATALOG`, `run_detection`, `data_period` (Task 5).
- Produces: `TARGETS: Mapping[str, Target]` com `Target(case_type: str, roles: frozenset[str], unit: Literal["account","customer"])` — `high_frequency→(burst, {actor}, account)`, `destination_concentration→(smurfing, {collector}, account)`, `circular_transfer→(cycle, {member}, account)`, `shared_device→(shared_device, {member}, account)`, `shared_identifier→(shared_identifier, {member}, customer)`; `Metrics(alerted: int, true_positives: int, relevant: int, precision: float | None, recall: float | None)`; `compute_metrics(alerted: set[int], relevant: set[int]) -> Metrics` (precisão `None` se nada alertado; recall `None` se nada relevante); `SWEEPS: Mapping[str, tuple[str, tuple[int, ...]]]` — `high_frequency ("min_count", (10,15,20,30))`, `destination_concentration ("min_sources", (5,8,12))`, `circular_transfer ("max_hours", (24,48,72))`, `shared_device ("min_customers", (2,3,4))`, `shared_identifier ("min_customers", (2,3,4))`; `build_report(engine: Engine) -> str` (markdown); CLI `nexus report [--output PATH]` (padrão `docs/results/precision-recall.md`).
- Conteúdo do markdown, nesta ordem: como reproduzir (`uv run poe report`), perfil/seed/período lidos do banco (sem data de geração), tabela principal (regra, versão, técnica, alertados, VP, relevantes, precisão, recall) a partir dos alertas gravados das versões ativas, tabela de sensibilidade por regra (consulta pura com o parâmetro varrido, sem gravar), acertos em outros tipos de cenário (informativo), seção "Por que as regras erram" com os números das famílias (contas alertadas que pertencem a famílias: mesmo endereço + mesmo dispositivo entre clientes), a exclusão da conta `system`, o aporte que antecede cada cenário (decisão da Fase 1) e o aviso de que alertas são sinais para investigação.
- Task poe: `report = [{ cmd = "nexus seed --profile small --seed 42 --reset" }, { cmd = "nexus detect" }, { cmd = "nexus report" }]` (sequência).

- [ ] **Step 1: Testes que falham**

```python
# tests/unit/risk/test_metrics.py
def test_metrics_exact(): assert compute_metrics({1,2,3,4}, {3,4,5}) == Metrics(4, 2, 3, 0.5, 2/3)
def test_metrics_nothing_alerted(): assert compute_metrics(set(), {1}).precision is None
def test_metrics_nothing_relevant(): assert compute_metrics({1}, set()).recall is None

# tests/integration/risk/test_report.py
def test_report_metrics_on_handmade_ground_truth(clean_db)   # GT e alertas construídos à mão → linha da tabela com valores exatos
def test_identifier_rule_measured_per_customer(clean_db)     # cliente com 2 contas alertadas conta 1 vez
def test_report_on_tiny_profile(clean_db)                    # seed tiny + detect → markdown com as 5 regras, seções e tabela de sensibilidade; sem PII; build_report 2× → texto idêntico
def test_sweep_does_not_write_alerts(clean_db)               # contagem de risk_alerts igual antes/depois do build_report
```

- [ ] **Step 2: Rodar e ver falhar.** `uv run pytest tests/unit/risk/test_metrics.py tests/integration/risk/test_report.py -q; echo "exit=$?"` → FAIL.
- [ ] **Step 3: Implementar** `report.py`, o comando `report` e a task poe.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Gerar o relatório real.** Com o compose no ar: `uv run poe report; echo "exit=$?"` → exit 0 e `docs/results/precision-recall.md` escrito. Rodar de novo → `git diff --stat docs/results` vazio (determinismo). Ler o relatório inteiro: os números fazem sentido? Se uma regra tiver recall 0 ou precisão absurda, investigar antes de seguir (superpowers:systematic-debugging) — nunca ajustar limite só para melhorar o número; se o limite mudar, justificar no relatório.
- [ ] **Step 6: README.** Seção "Detecção de risco": as 5 regras (técnica SQL de cada uma), `nexus detect`, `uv run poe report`, link para o relatório e um resumo de 2–3 linhas dos resultados.
- [ ] **Step 7: Verificação final.** `uv run poe check; echo "exit=$?"` → exit 0.
- [ ] **Step 8: Commit e push.** `rtk git add src tests docs/results README.md pyproject.toml && rtk git commit -m "feat: relatório de precisão e recall das regras de risco"`; `rtk git push -u origin fase-3-risco`; CI verde (`gh run watch`).
