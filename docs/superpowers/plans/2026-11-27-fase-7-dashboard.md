# Fase 7 — Dashboard mínimo e GIF de demonstração Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Uma tela servida pela API (lista de alertas, detalhe com evidências, selo do gabarito e grafo da vizinhança em Cytoscape.js), com cabeçalho de números do dataset e faixa de regras com precisão e recall, mais um GIF reproduzível no README.

**Architecture:** Rotas JSON novas no `create_app` existente leem `risk_alerts`, `alert_evidence` e o gabarito no MySQL; um pacote `nexus.alerts` concentra modelos, consultas e o grafo do alerta; as réguas do gabarito saem do `report.py` para `nexus.risk.truth`, reaproveitadas pelo relatório e pelo selo. O front é um `index.html` + `app.js` + `app.css` estáticos em `src/nexus/api/static/`, com o Cytoscape copiado, sem build.

**Tech Stack:** Python 3.12, FastAPI síncrona, SQLAlchemy Core, Pydantic v2, MySQL 8.4 (Testcontainers nos testes), JS puro, Cytoscape.js 3.x, Playwright (Python) + `imageio-ffmpeg` só no grupo `demo`.

**Spec:** [`docs/superpowers/specs/2026-11-27-fase-7-dashboard-design.md`](../specs/2026-11-27-fase-7-dashboard-design.md)

## Global Constraints

- Nenhuma resposta da API expõe hash (`value_hash`, `fingerprint_hash`) nem `id` interno de conta, cliente ou transferência; contas, clientes e transferências saem pelo `public_id` (UUID). O alerta sai pelo próprio `id`; o dispositivo como `device #<id>`; o identificador só pelo tipo.
- Sem dependência nova de runtime. Cytoscape.js copiado para `src/nexus/api/static/vendor/` com a licença MIT ao lado, sem CDN.
- Dependências do GIF no grupo `demo` do `pyproject.toml`, fora do `dev`; a CI (`uv sync --frozen`) não as instala.
- Grafo só do MySQL; o dashboard nunca chama o BigQuery. `src/nexus/graph/queries/q3_neighborhood.sql` não muda.
- Teto do grafo: **150 nós**; expansão de **1 salto** a partir das sementes; conta de sistema (`id = 1`) fora.
- Texto do corpo da página ≥ 14 px.
- mypy strict, ruff (`line-length = 100`), `uv run poe check` verde. Verificações rodam **sem** `rtk` (`uv run poe check`, `uv run pytest ...`), e o exit code é a fonte da verdade.
- Commits com `rtk git ...`, mensagens em português no estilo `feat(dashboard): ...`.

## Review Focus

1. **Alerta com evidência apontando para algo que não resolve** (por exemplo, o `ref_id` de uma transferência sem linha correspondente): o detalhe e o grafo devem omitir esse item, sem devolver 500. Teste na Task 4.
2. **Banco sem gabarito** (`ground_truth_cases` vazia, alertas gravados por `nexus detect` sobre dados que não vieram do gerador): o selo é `null` e `/rules` devolve precisão e recall `null`, sem dar 0%. Testes nas Tasks 1 e 2.
3. **Cursor de outra rota** (o cursor de `/transfers` reutilizado em `/alerts`) e filtro de regra desconhecido: 400 e 422, como nas rotas atuais. Teste na Task 3.
4. **Alerta cuja conta está num grupo grande** (um dispositivo com centenas de contas): o grafo trunca em 150, mantém todas as sementes e devolve `truncated = true` e `total_nodes` real. Teste na Task 5.
5. **`shared_identifier` na unidade cliente:** um cliente com duas contas, só uma no gabarito, recebe `hit` nas duas, como o relatório conta. Teste na Task 1.

---

### Task 1: Réguas do gabarito em `nexus.risk.truth` e o selo por alerta

**Files:**
- Create: `src/nexus/risk/truth.py`
- Modify: `src/nexus/risk/report.py` (passa a importar de `truth`; o texto gerado não muda)
- Test: `tests/integration/risk/test_truth.py`

**Interfaces:**
- Produces:
  - `TruthState = Literal["hit", "other_case", "family", "false_positive"]`
  - `@dataclass(frozen=True, slots=True) class TruthLabel: state: TruthState; case_type: str | None; role: str | None`
  - `def to_unit(conn: Connection, accounts: Iterable[int], unit: Unit) -> set[int]` (movida de `report._to_unit`)
  - `def ground_truth(conn: Connection, case_type: str, roles: frozenset[str] | None) -> set[int]` (movida de `report._ground_truth`)
  - `def family_accounts(conn: Connection) -> set[int]` (movida de `report._families`)
  - `def has_ground_truth(conn: Connection) -> bool`
  - `def label_alerts(conn: Connection, alerts: Sequence[tuple[str, int]]) -> list[TruthLabel | None]`: recebe `(rule_code, account_id interno)` e devolve um rótulo por entrada, na mesma ordem; lista de `None` quando `has_ground_truth` é falso.
  - `Unit` e `TARGETS` continuam em `report.py` (o `truth.py` importa de lá ou eles migram juntos; o builder escolhe, desde que `from nexus.risk.report import TARGETS` siga funcionando).

- [ ] **Step 1: Write the failing tests** em `tests/integration/risk/test_truth.py`, reaproveitando `_case` e `_alert` no estilo de `tests/integration/risk/test_report.py` e as fábricas de `tests/integration/risk_factories.py`:

```python
def test_label_states_follow_report_rules(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        burst_actor = f.account(c)
        fam1, fam2 = f.customer(c), f.customer(c)
        fam_acc = f.account(c, fam1)
        f.account(c, fam2)
        f.identifier(c, fam1, "address", b"a" * 32, T)
        f.identifier(c, fam2, "address", b"a" * 32, T)
        lonely = f.account(c)
        _case(c, "cycle", {a: "member" for a in ring})
        _case(c, "burst", {burst_actor: "actor"})
        labels = label_alerts(c, [
            ("circular_transfer", ring[0]),
            ("circular_transfer", burst_actor),
            ("shared_device", fam_acc),
            ("shared_device", lonely),
        ])
    assert labels == [
        TruthLabel("hit", "cycle", "member"),
        TruthLabel("other_case", "burst", "actor"),
        TruthLabel("family", None, None),
        TruthLabel("false_positive", None, None),
    ]


def test_shared_identifier_labels_by_customer(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        owner = f.customer(c)
        in_case, sibling = f.account(c, owner), f.account(c, owner)
        _case(c, "shared_identifier", {in_case: "member"})
        labels = label_alerts(c, [("shared_identifier", sibling)])
    assert labels == [TruthLabel("hit", "shared_identifier", "member")]


def test_no_ground_truth_gives_none(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = f.account(c)
        assert label_alerts(c, [("circular_transfer", a)]) == [None]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/integration/risk/test_truth.py -v`
Expected: FAIL com `ModuleNotFoundError: nexus.risk.truth`

- [ ] **Step 3: Implement `nexus/risk/truth.py`** e mova as três réguas para lá, com `report.py` importando delas (sem cópia do SQL).

Precedência do estado, por unidade da regra (`TARGETS[code].unit`): `hit` se a unidade está em `ground_truth(case_type, roles)` da regra; senão `other_case` se está em qualquer cenário (qualquer tipo, qualquer papel); senão `family` se está em `to_unit(family_accounts())`; senão `false_positive`. `case_type`/`role` vêm da participação que decidiu o estado (para `other_case`, a primeira em ordem alfabética de `case_type`, depois `role`). Em lote: uma consulta de participações para todas as contas envolvidas (e, na unidade cliente, para todas as contas desses clientes) e uma de famílias por chamada, não por alerta.

- [ ] **Step 4: Run tests to verify they pass, e a regressão do relatório**

Run: `uv run pytest tests/integration/risk/test_truth.py tests/integration/risk/test_report.py -v`
Expected: PASS

Run (Docker do projeto no ar): `uv run poe report; git diff --exit-code docs/results/precision-recall.md; echo "exit=$?"`
Expected: `exit=0` (relatório idêntico)

- [ ] **Step 5: Commit**

```bash
rtk git add src/nexus/risk/truth.py src/nexus/risk/report.py tests/integration/risk/test_truth.py
rtk git commit -m "feat(risk): réguas do gabarito reutilizáveis e rótulo por alerta"
```

---

### Task 2: Pacote `nexus.alerts`, `/stats` e `/rules`

**Files:**
- Create: `src/nexus/alerts/__init__.py`, `src/nexus/alerts/models.py`, `src/nexus/alerts/summary.py`
- Modify: `src/nexus/api/app.py`
- Test: `tests/integration/test_api_dashboard.py`

**Interfaces:**
- Consumes: `rule_metrics`, `TARGETS` (`nexus.risk.report`); `has_ground_truth` (Task 1).
- Produces (em `nexus/alerts/models.py`):
  - `class StatsOut(BaseModel): customer_accounts: int; transfers: int; alerts: int`
  - `class RuleOut(BaseModel): code: str; version: int; description: str; params: dict[str, Any]; alerts: int; unit: Literal["account", "customer"]; precision: float | None; recall: float | None`
- Produces (em `nexus/alerts/summary.py`): `def get_stats(conn: Connection) -> StatsOut`, `def list_rules(conn: Connection) -> list[RuleOut]` (versões ativas, ordem do `CATALOG`).
- Routes: `GET /stats -> StatsOut`, `GET /rules -> list[RuleOut]`.

- [ ] **Step 1: Write the failing tests** em `tests/integration/test_api_dashboard.py` (fixture `client` como em `test_api_queries.py`; `pytestmark = pytest.mark.integration`):

```python
def test_stats_counts(client, clean_db):
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        f.transfer(c, a, b, T)
        _alert(c, "circular_transfer", [a])
    assert client.get("/stats").json() == {"customer_accounts": 2, "transfers": 3, "alerts": 1}
    # 3 transferências: dois depósitos da conta system e a de a para b


def test_rules_list_alert_counts_unit_and_metrics(client, clean_db):
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        _case(c, "cycle", {x: "member" for x in ring})
        _alert(c, "circular_transfer", ring[:2])
    rules = {r["code"]: r for r in client.get("/rules").json()}
    assert list(rules) == [s.code for s in CATALOG]
    cyc = rules["circular_transfer"]
    assert (cyc["alerts"], cyc["unit"], cyc["precision"]) == (2, "account", 1.0)
    assert cyc["recall"] == pytest.approx(2 / 3)
    assert rules["shared_identifier"]["unit"] == "customer"


def test_rules_without_ground_truth_have_null_metrics(client, clean_db):
    with clean_db.begin() as c:
        _alert(c, "circular_transfer", [f.account(c)])
    cyc = next(r for r in client.get("/rules").json() if r["code"] == "circular_transfer")
    assert (cyc["alerts"], cyc["precision"], cyc["recall"]) == (1, None, None)
```

(`_case`/`_alert`: mova os helpers de `test_report.py` para `tests/integration/risk_factories.py` como `ground_truth_case(conn, case_type, members)` e `alerts(conn, code, accounts, at=T)` e use-os nos dois arquivos e no `test_truth.py`.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/integration/test_api_dashboard.py -v`
Expected: FAIL com 404 nas rotas

- [ ] **Step 3: Implement `get_stats`, `list_rules` e as duas rotas.** `alerts` por regra: `COUNT(*)` de `risk_alerts` da versão ativa. Se `not has_ground_truth(conn)`, `precision = recall = None`. Se `/rules` passar de ~1 s no `small` (medido com `poe demo` + `curl`), guarde o resultado no `app.state` no primeiro acesso e registre a medição na mensagem do commit.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/integration/test_api_dashboard.py tests/integration/risk -v`
Expected: PASS

- [ ] **Step 5: Commit** — `rtk git commit -m "feat(dashboard): rotas /stats e /rules"`

---

### Task 3: `GET /alerts` com filtros, cursor e selo

**Files:**
- Create: `src/nexus/pagination.py`, `src/nexus/alerts/queries.py`
- Modify: `src/nexus/transfers/queries.py` (passa a usar `nexus.pagination`; `InvalidCursorError` e `InvalidFilterError` seguem importáveis de lá), `src/nexus/alerts/models.py`, `src/nexus/api/app.py`
- Test: `tests/integration/test_api_dashboard.py`

**Interfaces:**
- Produces (`nexus/pagination.py`): `MAX_CURSOR_LENGTH`, `class InvalidCursorError(ValueError)`, `class InvalidFilterError(ValueError)`, `def encode_cursor(payload: dict[str, Any]) -> str`, `def decode_cursor(cursor: str, kind: str) -> dict[str, Any]`, `def naive_utc(dt: datetime) -> datetime`, `def aware_utc(dt: datetime) -> datetime` (mesmo comportamento dos `_encode`, `_decode`, `_naive_utc`, `_aware` atuais).
- Produces (`models.py`): `class GroundTruthOut(BaseModel): state: TruthState; case_type: str | None; role: str | None`; `AlertStatus = Literal["open", "investigating", "dismissed", "confirmed"]`; `class AlertOut(BaseModel): id: int; rule: str; account_id: UUID; window_start: datetime; window_end: datetime; severity: Literal["low", "medium", "high"]; status: AlertStatus; ground_truth: GroundTruthOut | None`.
- Produces (`queries.py`): `def list_alerts(conn: Connection, *, rule: str | None, status: AlertStatus | None, window_from: datetime | None, window_to: datetime | None, limit: int, cursor: str | None) -> Page[AlertOut]`.
- Route: `GET /alerts?rule=&status=&window_from=&window_to=&limit=50&cursor=` (`limit` com o `Limit` existente, 1 a 200).

- [ ] **Step 1: Write the failing tests**

```python
def test_alerts_paginate_newest_first_without_gaps(client, clean_db):
    with clean_db.begin() as c:
        accs = [f.account(c) for _ in range(5)]
        for i, a in enumerate(accs):
            f.alerts(c, "high_frequency", [a], at=T + timedelta(days=i))
    pages = _all_pages(client, "/alerts", limit=2)
    assert [len(p) for p in pages] == [2, 2, 1]
    starts = [x["window_start"] for p in pages for x in p]
    assert starts == sorted(starts, reverse=True)


def test_alerts_filters_and_label(client, clean_db):
    with clean_db.begin() as c:
        a, b = f.account(c), f.account(c)
        f.ground_truth_case(c, "cycle", {a: "member"})
        f.alerts(c, "circular_transfer", [a])
        f.alerts(c, "shared_device", [b])
    items = client.get("/alerts", params={"rule": "circular_transfer"}).json()["items"]
    assert [i["rule"] for i in items] == ["circular_transfer"]
    assert items[0]["ground_truth"] == {"state": "hit", "case_type": "cycle", "role": "member"}
    assert client.get("/alerts", params={"status": "dismissed"}).json()["items"] == []
    later = (T + timedelta(days=1)).isoformat()
    assert client.get("/alerts", params={"window_from": later}).json()["items"] == []


def test_alerts_reject_bad_rule_and_foreign_cursor(client):
    assert client.get("/alerts", params={"rule": "nope"}).status_code == 422
    foreign = base64.urlsafe_b64encode(b'{"k":"t","at":"2026-01-01T00:00:00","id":1}').decode()
    assert client.get("/alerts", params={"cursor": foreign}).status_code == 400


def test_alerts_expose_public_account_id(client, clean_db):
    with clean_db.begin() as c:
        a = f.account(c)
        f.alerts(c, "shared_device", [a])
        public = UUID(bytes=c.scalar(select(schema.accounts.c.public_id).where(schema.accounts.c.id == a)))
    assert client.get("/alerts").json()["items"][0]["account_id"] == str(public)
```

- [ ] **Step 2: Run tests to verify they fail** — `uv run pytest tests/integration/test_api_dashboard.py -k alerts -v` → FAIL (404).

- [ ] **Step 3: Extract `nexus.pagination`** e troque os usos em `transfers/queries.py`. Rode `uv run pytest tests/integration/test_api_queries.py tests/integration/test_queries.py -v` → PASS (nada muda nas rotas de transferências).

- [ ] **Step 4: Implement `list_alerts` e a rota.** Ordem `window_start DESC, id DESC`, keyset como `build_transfers_query`, cursor `{"k": "a", "at": <window_start iso>, "id": <id>}`. `window_from`/`window_to` filtram `window_start` em `[from, to)`, via `naive_utc`. Regra desconhecida (fora dos códigos de `risk_rules`) → `InvalidFilterError` (422 pelo handler existente). Só alertas de versões ativas. Selo com `label_alerts` em lote para a página.

- [ ] **Step 5: Run tests to verify they pass** — `uv run pytest tests/integration/test_api_dashboard.py tests/integration/test_api_queries.py -v` → PASS.

- [ ] **Step 6: Commit** — `rtk git commit -m "feat(dashboard): GET /alerts com filtros, cursor e selo do gabarito"`

---

### Task 4: `GET /alerts/{id}` com evidências legíveis

**Files:**
- Create: `src/nexus/alerts/evidence.py`
- Modify: `src/nexus/alerts/models.py`, `src/nexus/api/app.py`
- Test: `tests/integration/test_api_dashboard.py`

**Interfaces:**
- Consumes: `AlertOut`, `label_alerts`.
- Produces (`models.py`):
  - `class TransferRef(BaseModel): id: UUID; source_account_id: UUID; destination_account_id: UUID; amount_cents: int; created_at: datetime`
  - `class EvidenceOut(BaseModel): type: Literal["transfer", "path", "device", "identifier", "account"]; transfers: list[TransferRef] = []; accounts: list[UUID] = []; device: str | None = None; identifier_type: str | None = None; group_customers: int | None = None; summary: dict[str, int] | None = None`
  - `class AlertDetail(AlertOut): rule_description: str; rule_version: int; params: dict[str, Any]; evidence: list[EvidenceOut]`
  - `class AlertNotFoundError(LookupError)` em `nexus/alerts/__init__.py` ou `models.py`, com handler 404 no `create_app`.
- Produces (`evidence.py`): `def get_alert(conn: Connection, alert_id: int) -> AlertDetail` (levanta `AlertNotFoundError`).

Conversão por tipo (spec, seção "Rotas"):
- `transfer`: todas as evidências `transfer` do alerta viram **uma** `EvidenceOut(type="transfer")` com as `TransferRef` em ordem de `created_at`.
- `path`: `accounts` na ordem de `details.accounts`; `transfers` na ordem de `details.transfers`.
- `device`: `device = f"device #{ref_id} ({platform})"`; `accounts` = `details.other_accounts` em UUID; `group_customers`.
- `identifier`: `identifier_type` = `customer_identifiers.type` do `ref_id`; `accounts` e `group_customers` como em `device`.
- `account`: `summary` = `details` (só valores inteiros); `ref_id` não sai.

- [ ] **Step 1: Write the failing tests**

```python
def test_alert_detail_ring_path_in_order(client, clean_db):
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        ts = [f.transfer(c, ring[i], ring[(i + 1) % 3], T + timedelta(hours=i)) for i in range(3)]
        alert_id = f.alert_with_evidence(c, "circular_transfer", ring[0],
            [Evidence("path", None, {"accounts": ring, "transfers": ts})], {"ring_length": 3})
        uuids = [f.public_id(c, "accounts", a) for a in ring]
    body = client.get(f"/alerts/{alert_id}").json()
    path = next(e for e in body["evidence"] if e["type"] == "path")
    assert path["accounts"] == [str(u) for u in uuids]
    assert [t["source_account_id"] for t in path["transfers"]] == [str(u) for u in uuids]
    assert next(e for e in body["evidence"] if e["type"] == "account")["summary"] == {"ring_length": 3}
    assert body["rule_description"].startswith("Dinheiro que volta")


def test_alert_detail_device_and_identifier_have_no_hash_or_internal_id(client, clean_db):
    ...  # monta um alerta shared_device e um shared_identifier; afirma device == "device #<id> (android)",
         # identifier_type == "phone", e que nenhum hash (hex dos bytes gravados) nem id interno de conta
         # aparece no texto cru de r.text (busca por f'"{account_id}"' e pelo hex do value_hash)


def test_alert_detail_skips_dangling_reference(client, clean_db):
    ...  # evidência transfer com ref_id inexistente: 200 e a evidência transfer sai sem esse item


def test_alert_detail_404(client):
    assert client.get("/alerts/999999").status_code == 404
```

(Adicione a `risk_factories.py`: `alert_with_evidence(conn, code, account_id, evidence: Sequence[Evidence], details: dict[str, Any] | None, at: datetime = T) -> int`, via `persist_hits` e devolvendo o `id` do alerta; e `public_id(conn, table: str, id: int) -> UUID`. Os `...` acima são para o implementador escrever com as asserções descritas no comentário.)

- [ ] **Step 2: Run tests to verify they fail** — `uv run pytest tests/integration/test_api_dashboard.py -k detail -v` → FAIL.

- [ ] **Step 3: Implement `get_alert`, o handler 404 e a rota `GET /alerts/{alert_id}`** (`alert_id: int` com `ge=1`). Resolução em lote por tipo (uma consulta para todas as transferências, uma para todas as contas). Referência que não resolve é omitida.

- [ ] **Step 4: Run tests to verify they pass** — `uv run pytest tests/integration/test_api_dashboard.py -v` → PASS.

- [ ] **Step 5: Commit** — `rtk git commit -m "feat(dashboard): detalhe do alerta com evidências legíveis"`

---

### Task 5: `GET /alerts/{id}/graph`

**Files:**
- Create: `src/nexus/alerts/graph.py`
- Modify: `src/nexus/alerts/models.py`, `src/nexus/api/app.py`
- Test: `tests/integration/test_api_dashboard.py`, `tests/unit/test_alert_graph.py`

**Interfaces:**
- Consumes: as evidências cruas do alerta (mesma leitura de `alert_evidence` da Task 4; extraia um `load_evidence_rows(conn, alert_id)` compartilhado em `evidence.py`).
- Produces (`models.py`):
  - `NodeType = Literal["Account", "Customer", "Device", "Identifier"]`, `EdgeType = Literal["Transfers", "Owns", "Uses", "HasIdentifier"]`
  - `class GraphNode(BaseModel): id: str; type: NodeType; label: str; highlight: bool`
  - `class GraphEdge(BaseModel): source: str; target: str; type: EdgeType; highlight: bool; count: int | None = None; sum_cents: int | None = None`
  - `class AlertGraph(BaseModel): nodes: list[GraphNode]; edges: list[GraphEdge]; truncated: bool; total_nodes: int`
- Produces (`graph.py`): `MAX_NODES = 150`; `def alert_graph(conn: Connection, alert_id: int) -> AlertGraph` (levanta `AlertNotFoundError`); e a parte pura `def cap_nodes(seeds: list[NodeKey], neighbors: list[NodeKey], limit: int) -> tuple[list[NodeKey], bool]`, com `NodeKey = tuple[NodeType, int]` (id interno; nunca sai na resposta).

Regras do grafo (spec, "O grafo do alerta"):
- **Sementes:** a conta do alerta; as contas e transferências do `path`; as contas de origem e destino das evidências `transfer`; o dispositivo e as `other_accounts` da evidência `device`; o grupo de identificador e as `other_accounts` da evidência `identifier`. Os clientes donos das contas-semente entram junto com elas (sem destaque).
- **1 salto:** contrapartes de transferências `posted` das contas-semente (sem a conta `id = 1`); dispositivos das contas-semente; contas do dispositivo-semente; grupos de identificador (mesmo `type` e `value_hash`, ≥ 2 clientes) dos clientes-semente; clientes do grupo-semente.
- **Nó Identifier:** um por grupo, `id` interno = menor `customer_identifiers.id` do grupo, rótulo = o `type`.
- **Arestas:** todas as arestas dos quatro tipos entre nós presentes (subgrafo induzido). `Transfers` agregada por par dirigido, com `count` e `sum_cents`.
- **Destaque:** nós-semente de evidência (contas, dispositivo, identificador; não os clientes donos); arestas `Transfers` cujo par contém uma transferência-semente; `Uses` entre o dispositivo-semente e contas-semente; `HasIdentifier` entre o grupo-semente e seus clientes.
- **Teto:** sementes sempre; vizinhos em ordem `(ordem do tipo Account < Customer < Device < Identifier, id)` até `MAX_NODES`; `total_nodes` = sementes + vizinhos antes do corte.
- **Ids na resposta:** `a:<uuid>`, `c:<uuid>`, `d:<id>`, `i:<id>`. **Rótulos:** 8 primeiros caracteres do UUID para conta e cliente, `device #<id>`, o tipo do identificador.

- [ ] **Step 1: Write the failing tests**

Unit (`tests/unit/test_alert_graph.py`):

```python
def test_cap_keeps_seeds_and_orders_neighbors():
    seeds = [("Account", 9), ("Device", 1)]
    neighbors = [("Device", 2), ("Account", 5), ("Customer", 3), ("Account", 4)]
    kept, truncated = cap_nodes(seeds, neighbors, limit=4)
    assert kept == [("Account", 9), ("Device", 1), ("Account", 4), ("Account", 5)]
    assert truncated is True


def test_cap_seeds_beyond_limit_are_kept():
    seeds = [("Account", i) for i in range(5)]
    assert cap_nodes(seeds, [("Account", 99)], limit=3) == (seeds, True)
```

Integration:

```python
def test_ring_graph_highlights_ring_and_excludes_system(client, clean_db):
    # anel de 3 contas + um vizinho que recebeu de ring[0]; alerta circular_transfer com path
    g = client.get(f"/alerts/{alert_id}/graph").json()
    accounts = {n["id"] for n in g["nodes"] if n["type"] == "Account"}
    assert accounts == {f"a:{u}" for u in ring_uuids + [neighbor_uuid]}   # conta system ausente
    hot = {(e["source"], e["target"]) for e in g["edges"] if e["type"] == "Transfers" and e["highlight"]}
    assert hot == {(f"a:{ring_uuids[i]}", f"a:{ring_uuids[(i + 1) % 3]}") for i in range(3)}
    assert not next(n for n in g["nodes"] if n["id"] == f"a:{neighbor_uuid}")["highlight"]
    assert g["truncated"] is False


def test_identifier_node_has_type_label_and_no_hash(client, clean_db):
    # dois clientes com o mesmo phone; alerta shared_identifier com evidência identifier
    g = client.get(f"/alerts/{alert_id}/graph").json()
    ident = [n for n in g["nodes"] if n["type"] == "Identifier"]
    assert [(n["label"], n["highlight"]) for n in ident] == [("phone", True)]
    assert value_hash.hex() not in json.dumps(g)


def test_big_device_group_truncates_at_150(client, clean_db):
    # um dispositivo ligado a 200 contas; alerta shared_device da conta 0 com other_accounts = 3 contas
    g = client.get(f"/alerts/{alert_id}/graph").json()
    assert (len(g["nodes"]), g["truncated"], g["total_nodes"] > 150) == (150, True, True)
    assert {f"a:{u}" for u in seed_uuids} <= {n["id"] for n in g["nodes"]}
```

- [ ] **Step 2: Run tests to verify they fail** — `uv run pytest tests/unit/test_alert_graph.py tests/integration/test_api_dashboard.py -k graph -v` → FAIL.

- [ ] **Step 3: Implement `cap_nodes`, `alert_graph` e a rota `GET /alerts/{alert_id}/graph`.** Consultas diretas por tipo de aresta com `IN` (expanding `bindparam`, como em `nexus.graph.mysql.run_mysql`), sem CTE recursiva.

- [ ] **Step 4: Run tests to verify they pass** — mesmo comando do Step 2 → PASS.

- [ ] **Step 5: Commit** — `rtk git commit -m "feat(dashboard): grafo do alerta com sementes, destaque e teto"`

---

### Task 6: A tela (`/`, estáticos e Cytoscape)

**Files:**
- Create: `src/nexus/api/static/index.html`, `src/nexus/api/static/app.js`, `src/nexus/api/static/app.css`, `src/nexus/api/static/vendor/cytoscape.min.js`, `src/nexus/api/static/vendor/cytoscape.LICENSE`, `src/nexus/api/static/vendor/README.md` (versão e origem do arquivo)
- Modify: `src/nexus/api/app.py`
- Test: `tests/integration/test_api_dashboard.py`

**Interfaces:**
- Consumes: as cinco rotas das Tasks 2–5, com os campos exatos dos seus modelos.
- Produces: `GET /` (`FileResponse` do `index.html`), `StaticFiles` montado em `/static` a partir de `Path(__file__).parent / "static"`. No DOM, cada linha da lista tem `data-alert-id="<id>"` e cada regra da faixa `data-rule="<code>"` (o script do GIF da Task 7 depende disso).

- [ ] **Step 1: Write the failing test**

```python
def test_page_and_static_assets_are_served(client):
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "/static/vendor/cytoscape.min.js" in page.text
    for path in ("/static/app.js", "/static/app.css", "/static/vendor/cytoscape.min.js"):
        assert client.get(path).status_code == 200
```

- [ ] **Step 2: Run test to verify it fails** — `uv run pytest tests/integration/test_api_dashboard.py -k page -v` → FAIL (404).

- [ ] **Step 3: Copie o Cytoscape.js 3.x** (última 3.x estável, de `https://unpkg.com/cytoscape@3/dist/cytoscape.min.js` e o `LICENSE` do mesmo pacote), registrando versão e URL no `vendor/README.md`. Confirme que o `uv_build` empacota a pasta: `uv build --wheel; unzip -l dist/*.whl | grep static/` lista os arquivos (se não listar, ajuste o `[tool.uv.build-backend]` para incluí-los).

- [ ] **Step 4: Implement a página**, layout do mockup A da spec (lista ~45% à esquerda, detalhe à direita):
  - Cabeçalho: `customer_accounts`, `transfers`, `alerts` de `/stats`, formatados com `toLocaleString("pt-BR")`.
  - Faixa: um item por regra de `/rules` com `code`, `description` (title), `alerts`, e `P x% · R y%` seguido de "por conta" / "por cliente"; `—` quando `null`. Clique alterna o filtro `rule` da lista; o item ativo fica marcado.
  - Lista: filtros de status (select com os quatro estados e "todos") e período (dois `<input type="date">` → `window_from`/`window_to` em UTC); "carregar mais" com `next_cursor`; cada linha com regra, conta (8 caracteres), data, severidade e selo.
  - Selo (texto fixo da spec): `hit` → "fraude plantada: <tipo> (<papel>)", `other_case` → "em outro cenário: <tipo>", `family` → "falso positivo: família no mesmo endereço", `false_positive` → "falso positivo", `null` → sem selo. Tipos: cycle → anel, smurfing → smurfing, burst → rajada, shared_device → dispositivo compartilhado, shared_identifier → identificador compartilhado. Papéis: member → membro, collector → coletor, source → origem, actor → autor.
  - Detalhe: `#id · regra v<versão> · data · severidade · status`, selo, a linha fixa "Dados sintéticos: o gerador sabe quais casos plantou, e o selo compara o alerta com esse gabarito.", evidências em frases (valores em R$ a partir de centavos com `Intl.NumberFormat("pt-BR", {style: "currency", currency: "BRL"})`), o grafo (layout `cose`, cores: destaque em vermelho, contas neutras em azul-acinzentado, dispositivo e identificador com forma própria), "mostrando 150 de N" quando `truncated`, e o link "esta vizinhança também foi escrita em GQL → benchmark 5" para `https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/blob/main/docs/results/bench-graph.md`.
  - Estado inicial do detalhe: duas ou três frases sobre o que o projeto é e "escolha um alerta à esquerda". Sem alertas no banco: "Nenhum alerta. Rode `uv run poe demo` e recarregue."
  - Sem estado na URL. Texto do corpo ≥ 14 px. A skill `impeccable` pode ser usada para o acabamento.

- [ ] **Step 5: Run the test and check by hand**

Run: `uv run pytest tests/integration/test_api_dashboard.py -v` → PASS.
Run (Docker no ar): `uv run poe demo` (criado na Task 7; até lá, `uv run nexus seed --profile small --seed 42 --reset; uv run nexus detect`), `uv run poe api`, abrir `http://localhost:8000`: a faixa mostra 100% nas três primeiras regras e ~32%/~38% nas de compartilhamento; um `circular_transfer` mostra o anel em vermelho; o console do navegador fica sem erros.

- [ ] **Step 6: Commit** — `rtk git commit -m "feat(dashboard): tela única com lista, detalhe, selo e grafo"`

---

### Task 7: `poe demo`, script do GIF, README

**Files:**
- Create: `scripts/demo_gif.py`, `docs/demo.gif` (gerado)
- Modify: `pyproject.toml` (tarefa `demo`, grupo `demo`), `uv.lock`, `README.md`, `.gitignore`

**Interfaces:**
- Consumes: os atributos `data-rule` e `data-alert-id` da Task 6; `GET /alerts` com `ground_truth` (Task 3).

- [ ] **Step 1: `pyproject.toml`.** Tarefa `demo = [{ cmd = "nexus seed --profile small --seed 42 --reset" }, { cmd = "nexus detect" }]`. Grupo `demo = ["playwright>=…", "imageio-ffmpeg>=…"]` (versões atuais) via `uv add --group demo playwright imageio-ffmpeg`. Confirme que o grupo não entra no padrão: `uv sync --frozen` não instala `playwright` (`uv pip show playwright` falha).

- [ ] **Step 2: `scripts/demo_gif.py`**, rodado com a API no ar: `uv run --group demo python scripts/demo_gif.py [--base-url http://localhost:8000] [--out docs/demo.gif]`, depois de `uv run --group demo playwright install chromium`.
  - Escolhe pela API o primeiro `circular_transfer` com `ground_truth.state == "hit"` e o primeiro `shared_device` com `state == "family"` (ou `"false_positive"` se não houver), paginando `/alerts?rule=...`; sem nenhum dos dois, sai com erro dizendo para rodar `poe demo`.
  - Chromium com viewport 1280×720 e `record_video_dir`; roteiro: pausa na tela inicial, clique em `[data-rule="circular_transfer"]`, "carregar mais" até `[data-alert-id="<id>"]` existir, clique, espera o grafo assentar; o mesmo para `shared_device`. Total de 15 a 20 s.
  - Converte o `.webm` com o ffmpeg do `imageio_ffmpeg.get_ffmpeg_exe()`: `-vf "fps=10,scale=960:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"`. Se o GIF passar de 5 MB, reduza `fps` para 8 e a largura para 800, e avise na saída.

- [ ] **Step 3: Gere e confira o GIF.** `uv run poe demo; uv run poe api` (em outro terminal), depois o comando do Step 2. Expected: `docs/demo.gif` com menos de 5 MB, mostrando o anel e depois o `shared_device` com selo de família.

- [ ] **Step 4: README.** O GIF logo abaixo do parágrafo de abertura; seção `## Dashboard` antes de `## Benchmarks`, com `uv run poe demo`, `uv run poe api`, `http://localhost:8000` e como regenerar o GIF; a linha da Fase 7 sai de "Próximas fases" (remova a seção se ficar vazia). `.gitignore` ganha `.superpowers/`.

- [ ] **Step 5: Verificação completa**

Run: `uv run poe check; echo "exit=$?"`
Expected: `exit=0`

- [ ] **Step 6: Commit**

```bash
rtk git add pyproject.toml uv.lock scripts/demo_gif.py docs/demo.gif README.md .gitignore
rtk git commit -m "docs(dashboard): poe demo, script do GIF e README da Fase 7"
```
