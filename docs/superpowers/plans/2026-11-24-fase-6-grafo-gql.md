# Fase 6 — Property Graph, GQL e benchmark 5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Criar o Property Graph `nexus_graph` no BigQuery sobre as tabelas sincronizadas, escrever quatro perguntas (Q1–Q4) em GQL e em SQL com prova de resultado igual, e medir o benchmark 5 (CTE recursiva × GQL) com relatório versionado, ADR-010 e README.

**Architecture:** Novo pacote `src/nexus/graph/`: DDL das visões e do grafo, consultas em arquivos `.gql`/`.sql` lado a lado, dois executores (MySQL e BigQuery) que devolvem o mesmo `QueryResult`, e um módulo de normalização que transforma a saída das duas bases em conjuntos comparáveis. A CLI ganha `nexus graph init|query`. O benchmark `benchmarks/graph.py` entra no `REGISTRY` fora do `ORDER`, com checagens prévias e teto de custo.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, google-cloud-bigquery (import tardio), BigQuery Graph/GQL, Typer, pytest + Testcontainers, mypy strict, Ruff, uv, poe.

**Spec:** `docs/superpowers/specs/2026-11-24-fase-6-grafo-gql-design.md` (e `spec.md` §5.4, §6 Módulo E, §9 item 5, §12)

## Global Constraints

- Python 3.12, SQLAlchemy 2.0 Core síncrono (ADR-008), PyMySQL, MySQL 8.4; mypy strict e Ruff limpos.
- `google-cloud-bigquery` só é importado dentro das funções (import tardio, como em `src/nexus/sync/bigquery.py`); importar `nexus.graph.*` não pode exigir a biblioteca nem credenciais.
- O projeto GCP vem **só** de `NEXUS_BQ_PROJECT` (`Settings.bq_project`); sem ele, `MissingProjectError`. Nunca o projeto padrão do `gcloud`.
- Toda consulta no BigQuery com `maximum_bytes_billed = Settings.bq_max_bytes_billed`; nas medições e na CLI de consulta também `use_query_cache=False`.
- Teto de tempo por consulta: **120 s** nas duas bases (MySQL `MAX_EXECUTION_TIME` em ms; BigQuery `job_timeout_ms`). Estouro vira resultado, não exceção.
- Orçamento do benchmark inteiro: **até 50 GiB cobrados** (`50 * 1024**3` bytes); o runner estima por dry run (gratuito) e para antes de passar.
- Sem migration e sem tabela nova no MySQL.
- Testes que tocam o BigQuery real: marcadores `integration` e `bigquery`, `skipif(not Settings().bq_project)`, dataset temporário `nexus_test_<uuid8>` apagado no fim (padrão de `tests/integration/sync/test_bigquery.py`).
- Verificação: `uv run poe check` e `uv run pytest ...` **sem** o prefixo `rtk`, confiando no exit code. Git com `rtk`.
- Nomes fixos: grafo `nexus_graph`; visões `graph_transfer_pairs` e `graph_shared_identifiers`; nós `Customer`, `Account`, `Device`; arestas `Owns`, `Uses`, `Transfers`, `TransfersTo`, `SharesIdentifier`.
- Conta de sistema: `id = 1`; fora de todas as perguntas. Só transferências `status = 'posted'` contam.
- Datas: MySQL `DATETIME(6)` UTC sem fuso; BigQuery `TIMESTAMP`. Parâmetros de janela são `datetime` ingênuos em UTC na API Python; o executor BigQuery os converte para UTC com fuso.
- Relatório em `docs/results/bench-graph.md` (o runner grava `bench-<nome>.md`); ADR em `docs/adr/010-grafo-sobre-visoes.md`.

## Review Focus

1. **Bordas da janela com fuso:** uma transferência exatamente em `início` entra e uma exatamente em `fim` não entra, nas duas bases (MySQL ingênuo × BigQuery com fuso). Teste em Task 7.
2. **Conta de sistema e transferências `rejected`** no meio de um caminho: nunca formam anel, vizinhança ou par, nas duas bases. Testes em Tasks 4, 5 e 7.
3. **Banco do benchmark fora de sincronia** (MySQL recarregado sem `sync run`, ou perfil diferente do `medium`): o benchmark se recusa a medir com mensagem clara, sem gastar consulta. Teste em Task 9.
4. **Estouro e recusa por custo:** consulta que passa de 120 s ou de `maximum_bytes_billed` vira célula registrada ("> 120 s" ou o erro), e a comparação daquela célula fica "sem comparação"; o benchmark continua. Testes em Tasks 2, 3 e 9.
5. **Anel repetido por rotação ou por duas sementes:** em Q2, o mesmo anel achado a partir de duas sementes aparece uma vez só depois da normalização. Teste em Task 6.

---

## File Structure

| Arquivo | Responsabilidade |
| --- | --- |
| `src/nexus/sync/bigquery.py` (modificar) | extrair `make_bq_client(settings)`; `make_warehouse` passa a usá-lo |
| `src/nexus/graph/__init__.py` | pacote vazio |
| `src/nexus/graph/model.py` | `QueryResult`, `Engine` (enum mysql/bigquery), `Question` (enum q1..q4) |
| `src/nexus/graph/bq.py` | `GraphBigQuery`: executa GQL/SQL com teto, sem cache, timeout, dry run |
| `src/nexus/graph/mysql.py` | `run_mysql(...)`: executa SQL com `MAX_EXECUTION_TIME` |
| `src/nexus/graph/ddl.py` | SQL das visões e do `CREATE PROPERTY GRAPH`; `init_graph(...)` |
| `src/nexus/graph/queries/__init__.py` + `q{1..4}_*.{sql,gql}` | textos das consultas e o carregador |
| `src/nexus/graph/compare.py` | normalização por pergunta e diferença entre conjuntos |
| `src/nexus/graph/legibility.py` | métrica de legibilidade de um texto de consulta |
| `src/nexus/risk/rules/cycles.py` (modificar) | `RINGS` passa a vir de `q1_cycles_temporal.sql` |
| `src/nexus/cli.py` (modificar) | grupo `nexus graph` com `init` e `query` |
| `benchmarks/graph.py`, `benchmarks/runner.py` (modificar) | benchmark 5 e registro |
| `tests/unit/graph/`, `tests/integration/graph/` | testes |
| `docs/results/bench-graph.md`, `docs/adr/010-grafo-sobre-visoes.md`, `README.md`, `docs/gcp-setup.md` | documentação |

## Parâmetros das perguntas (contrato comum)

Os dois executores recebem o mesmo `dict[str, object]`; o nome do parâmetro é o mesmo nas duas linguagens (`:nome` no SQL, `@nome` no GQL).

| Pergunta | Arquivos | Parâmetros | Linhas devolvidas (colunas) |
| --- | --- | --- | --- |
| Q1 | `q1_cycles_temporal` | `start`, `end`, `lookback` (= `start − max_hours`), `hours` (int), `min_length`, `max_length`, `sys` (=1) | `closed_at`, `transfer_ids` (SQL: string `"t1,t2,..."`; GQL: `ARRAY<INT64>`), mais o que o SQL atual já devolve |
| Q2 | `q2_cycles_structural` | `start`, `end`, `k` (int), `seeds` (lista de int), `sys` | `accounts` (SQL: string `",a,b,c,"`; GQL: `ARRAY<INT64>`), na ordem do anel começando pela semente |
| Q3 | `q3_neighborhood` | `account_id`, `hops` (1..3), `sys` | `node_type` (`'Account'`/`'Customer'`/`'Device'`), `node_id`, `distance` (menor) |
| Q4 | `q4_component` | `account_id`, `depth` (padrão 4), `sys` | `account_id` alcançado (a própria conta incluída, distância 0) |

Q2: o par (origem, destino) existe na janela se houver transferência `posted` entre eles com `last_at >= :start AND first_at < :end` (definição da visão; o SQL usa a mesma, agregando `transfers` numa subconsulta). Anel simples: nenhuma conta repete, fecha na semente, exatamente `k` arestas.

---

### Task 1: Fábrica de cliente, modelo e executor BigQuery

**Files:**
- Modify: `src/nexus/sync/bigquery.py` (extrair `make_bq_client`)
- Create: `src/nexus/graph/__init__.py`, `src/nexus/graph/model.py`, `src/nexus/graph/bq.py`
- Test: `tests/unit/graph/__init__.py`, `tests/unit/graph/test_bq.py`, `tests/unit/sync/test_bigquery_warehouse.py` (manter verde)

**Interfaces:**
- Produces:
  - `make_bq_client(settings: Settings) -> "bigquery.Client"` em `nexus.sync.bigquery`; levanta `MissingProjectError` sem `bq_project`; `Client(project=settings.bq_project, location=settings.bq_location)`.
  - `nexus.graph.model`:
    ```python
    class Engine(StrEnum): MYSQL = "mysql"; BIGQUERY = "bigquery"
    class Question(StrEnum): Q1 = "q1"; Q2 = "q2"; Q3 = "q3"; Q4 = "q4"
    @dataclass(frozen=True)
    class QueryResult:
        rows: list[dict[str, Any]]
        seconds: float          # parede, no cliente
        job_seconds: float | None  # BigQuery: ended - started; MySQL: None
        bytes_processed: int    # MySQL: 0
        bytes_billed: int       # MySQL: 0
        error: str | None       # "timeout" | "bytes_limit" | mensagem; None se ok
        @property
        def ok(self) -> bool: ...
    ```
  - `nexus.graph.bq.GraphBigQuery(client, dataset: str, max_bytes_billed: int, timeout_s: float = 120)` com:
    - `run(text: str, params: Mapping[str, Any]) -> QueryResult` — `QueryJobConfig(maximum_bytes_billed=..., use_query_cache=False, job_timeout_ms=int(timeout_s*1000), default_dataset=f"{project}.{dataset}", query_parameters=...)`; erro de tempo vira `error="timeout"`, `bytesBilledLimitExceeded` vira `error="bytes_limit"`, outros `GoogleAPICallError` viram `error=str(exc)`; nunca levanta para esses casos.
    - `estimate(text: str, params) -> int` — dry run, devolve `total_bytes_processed`.
    - `execute_ddl(text: str) -> None` — DDL com o mesmo teto.
  - `to_query_parameters(params: Mapping[str, Any]) -> list[...]` (em `bq.py`): `int → INT64`, `datetime` ingênuo → `TIMESTAMP` em UTC, `list[int] → ArrayQueryParameter INT64`; outro tipo → `TypeError`.

- [ ] **Step 1: Write the failing tests** (`tests/unit/graph/test_bq.py`, com um cliente falso que grava o `job_config` recebido)

```python
def test_run_sets_cap_no_cache_and_timeout(fake_client): 
    gq = GraphBigQuery(fake_client, "ds", max_bytes_billed=123, timeout_s=120)
    gq.run("SELECT 1", {})
    cfg = fake_client.last_config
    assert cfg.maximum_bytes_billed == 123
    assert cfg.use_query_cache is False
    assert cfg.job_timeout_ms == 120_000

def test_params_types():
    ps = {p.name: p for p in to_query_parameters({"k": 3, "start": datetime(2026,1,1), "seeds": [1, 2]})}
    assert ps["k"].type_ == "INT64"
    assert ps["start"].type_ == "TIMESTAMP" and ps["start"].value.tzinfo is not None
    assert ps["seeds"].array_type == "INT64" and ps["seeds"].values == [1, 2]

def test_unknown_param_type_raises():
    with pytest.raises(TypeError): to_query_parameters({"x": 1.5})

def test_bytes_limit_becomes_result(fake_client_raising_bytes_limit):
    r = GraphBigQuery(fake_client_raising_bytes_limit, "ds", 1).run("SELECT 1", {})
    assert r.error == "bytes_limit" and not r.ok

def test_timeout_becomes_result(fake_client_raising_timeout):
    assert GraphBigQuery(fake_client_raising_timeout, "ds", 1).run("SELECT 1", {}).error == "timeout"

def test_make_bq_client_requires_project():
    with pytest.raises(MissingProjectError): make_bq_client(Settings(pii_pepper="x"*16, bq_project=None))
```

- [ ] **Step 2: Run and see them fail** — `uv run pytest tests/unit/graph/test_bq.py -v` → FAIL (módulo inexistente).
- [ ] **Step 3: Implement** `make_bq_client` (e `make_warehouse` usando-o), `model.py` e `bq.py`. O timeout do cliente: `job.result(timeout=timeout_s)` também, e tratar `concurrent.futures.TimeoutError` e o erro de job com `reason == "timeout"`/"jobTimeout" como `"timeout"`.
- [ ] **Step 4: Run** `uv run pytest tests/unit/graph tests/unit/sync -v` → PASS.
- [ ] **Step 5: Commit** — `rtk git add src/nexus/graph src/nexus/sync/bigquery.py tests/unit/graph && rtk git commit -m "feat(graph): fábrica de cliente BigQuery e executor com teto, sem cache e timeout"`

### Task 2: Executor MySQL e carregador de consultas

**Files:**
- Create: `src/nexus/graph/mysql.py`, `src/nexus/graph/queries/__init__.py`, `src/nexus/graph/queries/q1_cycles_temporal.sql`
- Modify: `src/nexus/risk/rules/cycles.py` (`RINGS = load_query(Question.Q1, Engine.MYSQL).text`)
- Modify: `pyproject.toml` só se necessário para empacotar os `.sql`/`.gql` (o pacote é instalado com uv; conferir que `importlib.resources` os acha)
- Test: `tests/unit/graph/test_queries.py`, `tests/integration/graph/test_mysql_runner.py`

**Interfaces:**
- Produces:
  - `QueryText(question: Question, engine: Engine, text: str, path: Path)` e `load_query(question: Question, engine: Engine) -> QueryText` em `nexus.graph.queries`; lê `q1_cycles_temporal`, `q2_cycles_structural`, `q3_neighborhood`, `q4_component` com extensão `.sql` (MySQL) ou `.gql` (BigQuery) via `importlib.resources`. Arquivo ausente → `FileNotFoundError` com o nome.
  - `run_mysql(engine: sqlalchemy.Engine, text: str, params: Mapping[str, Any], timeout_s: float = 120) -> QueryResult` em `nexus.graph.mysql`: numa conexão, `SET SESSION MAX_EXECUTION_TIME = <ms>`; listas viram `bindparam(..., expanding=True)`; erro MySQL 3024 (tempo excedido) vira `error="timeout"`; restaura a sessão (`SET SESSION MAX_EXECUTION_TIME = 0`) antes de devolver a conexão.

- [ ] **Step 1: Write the failing tests**

```python
# tests/unit/graph/test_queries.py
def test_rule_uses_q1_file_text():
    assert cycles.RINGS == load_query(Question.Q1, Engine.MYSQL).text

def test_missing_query_file_names_it(monkeypatch): ...  # load_query de um arquivo inexistente → FileNotFoundError com "q2_cycles_structural.gql" na mensagem

# tests/integration/graph/test_mysql_runner.py  (pytestmark = pytest.mark.integration, fixture clean_db)
def test_timeout_becomes_result(clean_db):
    r = run_mysql(clean_db, "SELECT SLEEP(2) FROM DUAL", {}, timeout_s=0.5)
    assert r.error == "timeout" and r.rows == []

def test_list_param_expands(clean_db):
    r = run_mysql(clean_db, "SELECT 1 AS x FROM DUAL WHERE 2 IN :seeds", {"seeds": [1, 2]})
    assert r.ok and r.rows == [{"x": 1}]

def test_session_timeout_reset(clean_db): ...  # depois de run_mysql, uma conexão do pool tem @@SESSION.max_execution_time == 0
```

Nota: `SLEEP()` interrompido por `MAX_EXECUTION_TIME` devolve 1 em vez de erro em algumas versões; se for o caso, o teste usa uma CTE recursiva longa (`WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n < 100000000) SELECT COUNT(*) FROM r`, com `cte_max_recursion_depth` aumentado na sessão).

- [ ] **Step 2: Run and see them fail** — `uv run pytest tests/unit/graph/test_queries.py tests/integration/graph/test_mysql_runner.py -v` → FAIL.
- [ ] **Step 3: Implement.** Mover o texto de `RINGS` (sem mudar um caractere da consulta) para `q1_cycles_temporal.sql`; `cycles.py` lê do carregador. `tests/integration/risk/test_cycles.py` tem de continuar verde sem alteração.
- [ ] **Step 4: Run** `uv run pytest tests/unit/graph tests/integration/graph tests/integration/risk/test_cycles.py -v` → PASS.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): executor MySQL com teto de tempo e consultas em arquivo (Q1 = regra circular)"`

### Task 3: Visões, grafo e `nexus graph init`

**Files:**
- Create: `src/nexus/graph/ddl.py`
- Modify: `src/nexus/cli.py` (grupo `graph_app`, comando `init`)
- Test: `tests/unit/graph/test_ddl.py`, `tests/integration/graph/test_bq_graph.py` (marcador `bigquery`)

**Interfaces:**
- Consumes: `make_bq_client`, `GraphBigQuery.execute_ddl` (Task 1).
- Produces:
  - `views_sql(project: str, dataset: str) -> list[str]` — dois `CREATE OR REPLACE VIEW`:
    - `graph_transfer_pairs(source_account_id, destination_account_id, transfer_count, amount_cents, first_at, last_at)`: `transfers` com `status = 'posted'` e nenhuma ponta igual a 1, agrupado por par.
    - `graph_shared_identifiers(customer_a, customer_b, type)`: self-join de `customer_identifiers` por `(type, value_hash)` com `customer_a < customer_b`, `DISTINCT`.
  - `graph_sql(project: str, dataset: str) -> str` — `CREATE OR REPLACE PROPERTY GRAPH \`<p>.<d>.nexus_graph\`` com a tabela de nós e arestas do design (§"O grafo"): `Owns` a partir de `accounts` com `SOURCE KEY (customer_id) REFERENCES Customer (id)`, `DESTINATION KEY (id) REFERENCES Account (id)`; `Uses` de `account_devices`; `Transfers` de `transfers` (`KEY (id)`, propriedades `id, created_at, amount_cents, status`); `TransfersTo` da visão de pares; `SharesIdentifier` da visão de identificadores (`KEY (customer_a, customer_b, type)`).
  - `init_graph(gq: GraphBigQuery, project: str, dataset: str) -> None` — executa as visões e depois o grafo.
  - CLI: `nexus graph init` → imprime `grafo <p>.<d>.nexus_graph pronto`; sem projeto, `erro: defina NEXUS_BQ_PROJECT ...` e exit 1.

`Owns` sobre `accounts`: a conta de sistema tem `customer_id` nulo. Se o BigQuery recusar a aresta com chave nula, usar uma visão `graph_owns` (`SELECT id AS account_id, customer_id FROM accounts WHERE customer_id IS NOT NULL`) e registrar no ADR.

- [ ] **Step 1: Write the failing tests**

```python
# unit
def test_ddl_uses_given_project_and_dataset():
    sql = graph_sql("proj-x", "ds_y")
    assert "`proj-x.ds_y.nexus_graph`" in sql
    for name in ("Customer", "Account", "Device", "Owns", "Uses", "Transfers", "TransfersTo", "SharesIdentifier"):
        assert name in sql

def test_pairs_view_excludes_system_and_non_posted():
    pairs = views_sql("p", "d")[0]
    assert "status = 'posted'" in pairs and "<> 1" in pairs

def test_graph_init_without_project_fails(cli_runner, monkeypatch):  # NEXUS_BQ_PROJECT vazio
    r = cli_runner.invoke(app, ["graph", "init"]); assert r.exit_code == 1 and "NEXUS_BQ_PROJECT" in r.output

# bigquery (dataset temporário, tabelas criadas com ensure_tables(TABLES) e perfil tiny sincronizado como em test_bigquery.py)
def test_init_graph_idempotent(bq_graph_dataset):
    init_graph(...); init_graph(...)  # segunda vez não falha
    # INFORMATION_SCHEMA.PROPERTY_GRAPHS (ou client.get_table nas visões) mostra o grafo e as duas visões
```

- [ ] **Step 2: Run and see them fail** — unit e `uv run pytest tests/integration/graph/test_bq_graph.py -m bigquery -v`.
- [ ] **Step 3: Implement.** A fixture `bq_graph_dataset` (em `tests/integration/graph/conftest.py`) carrega o perfil `tiny`, roda `run_detection` no período inteiro (para haver alertas), roda `sync_table` com `lag=0, quiet_db=True` nas tabelas do grafo, chama `init_graph` e apaga o dataset no fim; escopo `module` para pagar a carga uma vez por arquivo. Tasks 7 reutiliza essa fixture.
- [ ] **Step 4: Run** os dois comandos → PASS.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): visões, Property Graph nexus_graph e nexus graph init"`

### Task 4: Q2 em SQL (ciclo estrutural)

**Files:**
- Create: `src/nexus/graph/queries/q2_cycles_structural.sql`
- Test: `tests/integration/graph/test_q2_sql.py`

**Interfaces:**
- Consumes: `load_query`, `run_mysql` (Task 2); parâmetros e colunas da tabela "Parâmetros das perguntas".
- Produces: o arquivo `.sql` devolvendo `accounts` como `",s,a,b,"` (começa e termina pela semente, **sem** repetir a semente no fim; o anel fecha implicitamente).

CTE recursiva no estilo da regra: base = pares da janela (subconsulta agregada sobre `transfers` com os mesmos filtros da visão) saindo de cada semente; passo = próximo par cujo destino não está em `accounts` (LOCATE) ou é a semente no passo `k`; resultado = caminhos com `k` arestas que voltam à semente.

- [ ] **Step 1: Write the failing tests** (montagem com `tests/integration/risk_factories.py`: `account`, `transfer`)

```python
def _q2(engine, seeds, k, start=W0, end=W1):
    return {r["accounts"] for r in run_mysql(engine, load_query(Q2, MYSQL).text,
            {"seeds": seeds, "k": k, "start": start, "end": end, "sys": 1}).rows}

def test_ring_of_3_found_only_at_k3(clean_db):       # a→b→c→a
    assert _q2(clean_db, [a], 3) == {f",{a},{b},{c},"}
    assert _q2(clean_db, [a], 4) == set()

def test_ring_of_6_found(clean_db): ...               # k=6, um resultado
def test_time_order_ignored(clean_db): ...            # anel com transferências fora de ordem no tempo é achado (diferença para Q1)
def test_repeated_account_not_a_simple_ring(clean_db): ...  # a→b→a→c→a não aparece em k=4
def test_rejected_edge_breaks_ring(clean_db): ...     # uma transferência 'rejected' no anel → vazio
def test_system_account_breaks_ring(clean_db): ...    # a→1→b→a → vazio
def test_window_edges(clean_db): ...                  # par com única transferência exatamente em `end` não entra; exatamente em `start` entra
def test_k2_back_and_forth(clean_db): ...             # a→b, b→a → {",a,b,"} em k=2
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Write the SQL.**
- [ ] **Step 4: Run** `uv run pytest tests/integration/graph/test_q2_sql.py -v` → PASS.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): Q2 em SQL — anéis simples de k arestas por semente"`

### Task 5: Q3 e Q4 em SQL (vizinhança e componente)

**Files:**
- Create: `src/nexus/graph/queries/q3_neighborhood.sql`, `src/nexus/graph/queries/q4_component.sql`
- Test: `tests/integration/graph/test_q3_q4_sql.py`

**Interfaces:**
- Consumes: Task 2; colunas da tabela "Parâmetros das perguntas".
- Produces: os dois `.sql`.
  - Q3: busca em largura não dirigida, cada aresta = 1 salto, sobre pares `posted` sem sistema (as duas direções), `Owns` (conta↔cliente), `Uses` (conta↔dispositivo), `SharesIdentifier` (cliente↔cliente, mesmo `(type, value_hash)`). Nós como `(node_type, node_id)`; resultado com a menor `distance` por nó; a conta de partida com `distance = 0`. Usar `UNION DISTINCT` por `(node_type, node_id, distance)` para limitar o crescimento.
  - Q4: só contas; uma ligação = conta–dispositivo–conta **ou** conta–cliente–(identificador compartilhado)–cliente–conta; até `depth` ligações; inclui a própria conta. Transferências não entram.

- [ ] **Step 1: Write the failing tests**

```python
def test_q3_one_hop(clean_db):  # conta A com cliente C, dispositivo D, transferência posted A→B
    assert nodes(q3(A, 1)) == {("Account", A, 0), ("Customer", C, 1), ("Device", D, 1), ("Account", B, 1)}
def test_q3_two_hops_through_device(clean_db): ...   # A–D–E: E aparece com distance 2
def test_q3_min_distance(clean_db): ...               # nó alcançável em 1 e em 3 saltos aparece só com 1
def test_q3_ignores_rejected_and_system(clean_db): ...
def test_q3_shared_identifier(clean_db): ...           # clientes C1 e C2 com o mesmo telefone: C2 a 1 salto de C1, conta de C2 a 3 saltos de A
def test_q4_device_chain(clean_db):                    # A–D1–B–D2–C
    assert q4(A, 1) == {A, B} and q4(A, 2) == {A, B, C}
def test_q4_identifier_link_counts_once(clean_db): ... # A (cliente C1) e B (cliente C2) com mesmo e-mail: B em depth 1
def test_q4_transfers_do_not_link(clean_db): ...
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Write the SQL.**
- [ ] **Step 4: Run** `uv run pytest tests/integration/graph/test_q3_q4_sql.py -v` → PASS.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): Q3 (vizinhança) e Q4 (componente por dispositivo/identificador) em SQL"`

### Task 6: Normalização, comparação e legibilidade

**Files:**
- Create: `src/nexus/graph/compare.py`, `src/nexus/graph/legibility.py`
- Test: `tests/unit/graph/test_compare.py`, `tests/unit/graph/test_legibility.py`

**Interfaces:**
- Consumes: `Question`, `Engine`, `QueryResult` (Task 1).
- Produces:
  - `normalize(question: Question, rows: Sequence[Mapping[str, Any]]) -> frozenset[Hashable]`:
    - Q1: `tuple[int, ...]` dos ids de transferência na ordem do anel (aceita string `"1,2,3"` ou lista).
    - Q2: `tuple[int, ...]` das contas, rotacionada para começar pela menor conta (aceita `",a,b,c,"` ou lista).
    - Q3: `(node_type, node_id, distance)`.
    - Q4: `account_id`.
  - `@dataclass(frozen=True) class Comparison: status: Literal["igual", "diferente", "sem comparação"]; only_mysql: int; only_bigquery: int; size: int`
  - `compare(question, mysql: QueryResult, bigquery: QueryResult) -> Comparison` — `"sem comparação"` se algum lado não está `ok`.
  - `@dataclass(frozen=True) class Legibility: lines: int; joins: int; recursive: bool; manual_path_state: bool`
  - `legibility(text: str) -> Legibility` — `lines` = linhas não vazias e não só comentário (`--` ou `#`); `joins` = ocorrências de `JOIN` (SQL) mais de padrões de aresta `-[` (GQL); `recursive` = contém `WITH RECURSIVE`; `manual_path_state` = contém `LOCATE(` ou `CONCAT(` aplicado a caminho (heurística: `LOCATE(` presente).

- [ ] **Step 1: Write the failing tests**

```python
def test_q2_rotation_and_dedup():
    rows = [{"accounts": ",5,9,7,"}, {"accounts": [7, 5, 9]}]
    assert normalize(Question.Q2, rows) == frozenset({(5, 9, 7)})

def test_q2_direction_matters():
    assert normalize(Q2, [{"accounts": ",5,9,7,"}]) != normalize(Q2, [{"accounts": ",5,7,9,"}])

def test_q1_accepts_string_and_array():
    assert normalize(Q1, [{"transfer_ids": "3,8,11"}]) == normalize(Q1, [{"transfer_ids": [3, 8, 11]}])

def test_compare_counts_differences(): ...  # 1 só no MySQL, 2 só no BigQuery → "diferente", 1, 2
def test_compare_not_ok_side():
    assert compare(Q4, ok_result, QueryResult([], 1.0, None, 0, 0, "timeout")).status == "sem comparação"

def test_legibility_counts():
    l = legibility("-- c\nWITH RECURSIVE x AS (\n  SELECT 1\n)\nSELECT * FROM a JOIN b ON LOCATE(',', a.p) = 0\n")
    assert l == Legibility(lines=4, joins=1, recursive=True, manual_path_state=True)
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest tests/unit/graph -v` → PASS.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): normalização e comparação dos resultados e métrica de legibilidade"`

### Task 7: As quatro perguntas em GQL, iguais ao SQL

**Files:**
- Create: `src/nexus/graph/queries/q1_cycles_temporal.gql`, `q2_cycles_structural.gql`, `q3_neighborhood.gql`, `q4_component.gql`
- Test: `tests/integration/graph/test_equivalence.py` (marcadores `integration`, `bigquery`; usa `bq_graph_dataset` da Task 3)

**Interfaces:**
- Consumes: Tasks 1–6. O `GraphBigQuery` roda com `default_dataset` do dataset temporário, então o GQL referencia `GRAPH nexus_graph` sem projeto.
- Produces: os quatro `.gql`, cada um devolvendo as colunas da tabela "Parâmetros das perguntas" (arrays onde o SQL devolve strings).

Forma do GQL fica com o implementador (spec §"O que fica com o builder"): Q1 pode ser um padrão quantificado `-[t:Transfers]->{min,max}` com condições sobre a lista de arestas, ou um padrão por comprimento unidos; Q2 sobre `TransfersTo` com `IS_ACYCLIC`/`IS_SIMPLE` e filtro de janela nas propriedades `first_at`/`last_at`; Q3 com `-[]-{1,hops}` e `MIN` do comprimento do caminho; Q4 com a cadeia de ligações. Antes de escrever, ler a referência atual de GQL do BigQuery (`https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/graph-query-statements`, `.../graph-gql-functions`) e registrar no relatório de tarefa qualquer limitação encontrada (por exemplo, parâmetros em quantificadores). Se `@hops`/`@k` não puderem ser usados no quantificador, o executor recebe o texto com o número literal inserido por `str.format` de um inteiro validado (nunca de string livre).

- [ ] **Step 1: Write the failing tests**

O dataset `tiny` tem anéis plantados e compartilhamentos; o teste roda cada pergunta nas duas bases (MySQL do Testcontainers com o mesmo `tiny` carregado pela fixture; BigQuery com o grafo) e exige igualdade não vazia.

```python
@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_q1_equal(bq_graph_dataset, k):
    c = compare(Q1, run_mysql(...q1 sql, params(k)), gq.run(...q1 gql, params(k)))
    assert c.status == "igual"

def test_q1_nonempty_on_tiny(bq_graph_dataset): ...   # pelo menos um anel no período inteiro com min=3,max=6
@pytest.mark.parametrize("k", [2, 3, 4])
def test_q2_equal(bq_graph_dataset, k): ...           # sementes: um membro de cada caso cycle do tiny + 5 contas fixas
@pytest.mark.parametrize("hops", [1, 2])
def test_q3_equal(bq_graph_dataset, hops): ...        # conta: a de menor id com alerta circular_transfer (a fixture roda run_detection antes do sync)
def test_q4_equal(bq_graph_dataset): ...              # conta com alerta shared_device ou shared_identifier, depth=4; se o tiny não tiver esse alerta, a conta de menor id que compartilha dispositivo com outra
def test_window_boundary_equal(bq_graph_dataset): ... # Q1 com start/end exatamente no created_at de uma transferência do anel: as duas bases concordam
def test_gql_refused_by_byte_cap(bq_graph_dataset):   # GraphBigQuery(..., max_bytes_billed=1).run(q2 gql) → error == "bytes_limit"
```

- [ ] **Step 2: Run and see them fail** — `uv run pytest tests/integration/graph/test_equivalence.py -m bigquery -v` (os `.gql` não existem).
- [ ] **Step 3: Write the GQL**, iterando contra o dataset temporário até `igual` em todos.
- [ ] **Step 4: Run** o mesmo comando → PASS; e `uv run poe check` (sem GCP no ambiente, os testes `bigquery` são pulados) → exit 0.
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): Q1–Q4 em GQL com igualdade de resultado contra o SQL"`

### Task 8: `nexus graph query`

**Files:**
- Modify: `src/nexus/cli.py`
- Create: `src/nexus/graph/params.py`
- Test: `tests/integration/graph/test_graph_cli.py`, `tests/unit/graph/test_params.py`

**Interfaces:**
- Consumes: Tasks 1–7.
- Produces:
  - `build_params(question: Question, *, start: datetime | None, end: datetime | None, depth: int | None, seeds: Sequence[int] | None, account_id: int | None, period: Period) -> dict[str, Any]` em `nexus.graph.params`, com os padrões: janela = `period` (o `data_period` do MySQL); Q1 `hours = 72` (do catálogo `circular_transfer`), `min_length = max_length = depth` se `depth` dado, senão 3 e 6, `lookback = start − hours`; Q2 `k = depth or 3`, `seeds` obrigatório; Q3 `hops = depth or 2`; Q4 `depth = depth or 4`; Q3/Q4 `account_id` obrigatório. Faltando obrigatório → `ValueError` com o nome da opção.
  - CLI `nexus graph query QUESTION [--engine mysql|bigquery|both] [--start] [--end] [--depth] [--seed ID ...] [--account ID]`, padrão `both`. Imprime por base: linhas, segundos, bytes processados/cobrados ou o erro; com `both`, a linha `comparação: igual|diferente (só mysql N, só bigquery M)|sem comparação`; exit 1 se `diferente`. Sem projeto e engine ≠ mysql → mensagem do `NEXUS_BQ_PROJECT` e exit 1.

- [ ] **Step 1: Write the failing tests**

```python
def test_q2_requires_seeds():
    with pytest.raises(ValueError, match="--seed"): build_params(Q2, start=None, end=None, depth=3, seeds=None, account_id=None, period=P)
def test_q1_defaults_from_catalog(): ...   # hours == 72, min 3, max 6, lookback == start - 72h
def test_cli_mysql_only_without_project(clean_db, cli_runner): ...  # --engine mysql funciona sem NEXUS_BQ_PROJECT e imprime "linhas:"
def test_cli_both_without_project_fails(clean_db, cli_runner): ...  # exit 1 e "NEXUS_BQ_PROJECT"
```

- [ ] **Step 2–4:** falhar, implementar, passar (`uv run pytest tests/unit/graph/test_params.py tests/integration/graph/test_graph_cli.py -v`).
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(graph): nexus graph query com comparação entre as bases"`

### Task 9: Benchmark 5

**Files:**
- Create: `benchmarks/graph.py`
- Modify: `benchmarks/runner.py` (registrar `graph` com `needs_profile=False`, **fora** de `ORDER`)
- Test: `tests/integration/benchmarks/test_graph.py`

**Interfaces:**
- Consumes: Tasks 1–8; `BenchContext`, `measure`, `markdown_table`, `environment` de `benchmarks/core.py`; `verify_table` (Fase 5); `config_for`.
- Produces:
  - `preflight(ctx: BenchContext, warehouse: Warehouse) -> list[str]` — lista de problemas (vazia = pode medir): `customers` diferente de `config_for("medium", ctx.seed, ctx.pepper)` em número de clientes; `verify_table` falhando para alguma de `customers, accounts, devices, customer_identifiers, account_devices, transfers, risk_alerts`; nenhum alerta `circular_transfer` aberto; nenhum alerta `shared_device`/`shared_identifier` aberto.
  - `q2_seeds(conn) -> list[int]` — uma conta-membro (a de menor id) de cada um dos 10 primeiros casos `cycle` de `ground_truth_cases` por id, mais 10 contas `kind = 'customer'` sorteadas com `random.Random(42)` fora desse conjunto; ordem estável.
  - `windows(period: Period) -> list[tuple[str, Period]]` — `("1 dia", ...)`, `("7 dias", ...)`, `("30 dias", ...)`, `("período inteiro", period)`, todas terminando em `period.end`.
  - `CostGuard(budget_bytes: int = 50 * 1024**3)` com `allow(estimate: int) -> bool` e `spend(billed: int) -> None`; o benchmark chama `estimate` (dry run) antes de cada consulta BigQuery e, se `allow` falhar, para a matriz e escreve no relatório onde parou.
  - `run(ctx: BenchContext) -> str` — o corpo markdown:
    1. preflight (problemas → `ValueError` com a lista, que a CLI já transforma em `erro:` e exit 1);
    2. tabela de legibilidade dos quatro pares (`legibility`);
    3. matriz Q1 e Q2 × profundidade 2..6 × `windows` × duas bases: mediana de `ctx.repeat` execuções (MySQL com 1 aquecimento; BigQuery sem aquecimento, já que não há cache), bytes processados/cobrados, status da comparação; célula com erro não repete;
    4. Q3 (`hops` 1, 2, 3) e Q4 (`depth` 4) para as 5 contas de menor id com alerta aberto (Q3: `circular_transfer`; Q4: `shared_device` ou `shared_identifier`);
    5. totais: bytes cobrados, número de células "sem comparação" e "diferente";
    6. o texto das quatro consultas GQL e SQL em blocos de código.
  - Q1 no benchmark: profundidade `d` → `min_length = max_length = d`, `hours = 72`, `lookback = start − 72 h`.

- [ ] **Step 1: Write the failing tests** (MySQL do Testcontainers; o BigQuery entra por um `GraphBigQuery` falso que devolve resultados fixos e estimativas)

```python
def test_preflight_refuses_wrong_profile(clean_db_with_tiny): 
    assert any("medium" in p for p in preflight(ctx_medium, fake_wh_ok))
def test_preflight_refuses_unsynced(...): ...  # fake warehouse cujo checksum difere → problema citando a tabela
def test_q2_seeds_stable_and_twenty(small_loaded): 
    assert q2_seeds(c) == q2_seeds(c) and len(q2_seeds(c)) == 20 and len(set(q2_seeds(c))) == 20
def test_windows_end_at_period_end(): ...
def test_cost_guard_stops_before_budget():
    g = CostGuard(100); g.spend(90); assert g.allow(5) and not g.allow(20)
def test_error_cell_recorded_not_raised(...): ...  # fake BQ devolvendo error="timeout" → célula "> 120 s", comparação "sem comparação", run() termina
def test_graph_not_in_all():
    assert "graph" in REGISTRY and "graph" not in ORDER
```

- [ ] **Step 2–4:** falhar, implementar, passar (`uv run pytest tests/integration/benchmarks/test_graph.py -v`; depois `uv run poe check` → exit 0).
- [ ] **Step 5: Commit** — `rtk git commit -m "feat(bench): benchmark 5 — CTE recursiva × GQL com conferência e teto de custo"`

### Task 10: Execução real, relatório, ADR-010 e README

Esta tarefa roda contra o GCP real e o MySQL local com o `medium`. Quem executa é o controlador (não um subagente), porque depende do ambiente local e de custo.

**Files:**
- Create: `docs/results/bench-graph.md` (gerado pelo runner, com seção "Conclusão" escrita à mão no fim), `docs/adr/010-grafo-sobre-visoes.md`
- Modify: `README.md` (seção da Fase 6, ADR-010 na tabela, Fase 6 fora de "próximas fases"), `docs/gcp-setup.md` (passo `nexus graph init` e preparo do benchmark)

- [ ] **Step 1: Preparar os dados** — `uv run nexus detect` (período inteiro), `uv run nexus sync run --lag 0 --quiet-db`, `uv run nexus sync verify` (exit 0), `uv run nexus graph init`.
- [ ] **Step 2: Conferência manual** — `uv run nexus graph query q1 --engine both` e `q2 --seed <um membro de ciclo> --depth 3` → `comparação: igual`.
- [ ] **Step 3: Rodar** `uv run nexus bench graph --profile medium` → exit 0; relatório escrito; conferir no console do BigQuery (`INFORMATION_SCHEMA.JOBS_BY_PROJECT`) que o total cobrado bate com o do relatório e está abaixo de 50 GiB.
- [ ] **Step 4: Escrever a conclusão** no fim de `bench-graph.md`: onde o GQL ganha (legibilidade de Q2/Q3/Q4, se os números confirmarem), onde empata ou perde (Q1, tempo, piso de bytes), quantas células ficaram sem comparação e por quê, e a seção "O que não foi medido". Só afirmações com número na tabela.
- [ ] **Step 5: ADR-010** com o conteúdo do design (§"ADR-010"), os bytes medidos do recálculo das visões e a ressalva de abril de 2027.
- [ ] **Step 6: README e `gcp-setup.md`.**
- [ ] **Step 7: Verificar** `uv run poe check` → exit 0 (com `NEXUS_BQ_PROJECT` no `.env`, os testes `bigquery` rodam).
- [ ] **Step 8: Commit** — `rtk git commit -m "docs: resultados do benchmark 5, ADR-010 e README da Fase 6"`
