# Nexus — Transaction Intelligence Platform

**Versão:** 0.3 — Ajustes da Fase 1 (sem `pending`, tarefas via poe, ground truth normalizado)
**Status:** Pronto para implementação (Fase 1)
**Tipo:** Projeto de portfólio — Backend Python / MySQL / Data Engineering

## 1. Visão geral

O **Nexus** é uma plataforma de inteligência transacional que usa Python e MySQL para processar transferências financeiras com segurança e detectar padrões suspeitos, e usa o Google BigQuery Graph como camada analítica opcional para investigar redes de contas relacionadas.

Todos os dados são sintéticos. O gerador cria cenários de fraude conhecidos de antemão (*ground truth*), o que permite **medir** a qualidade da detecção, e não apenas exibi-la.

## 2. Objetivos

**Objetivo principal:** demonstrar domínio de Python e MySQL em um sistema transacional realista: modelagem, concorrência, idempotência, SQL avançado e otimização com evidências.

**Objetivos secundários:**

- Detecção de risco por regras em SQL/Python, com precisão e recall medidos contra o *ground truth*.
- Pipeline incremental MySQL → BigQuery, idempotente e de custo próximo de zero.
- Comparação honesta entre SQL (CTE recursiva) e GQL (BigQuery Graph) na análise de redes.
- Decisões documentadas em ADRs e afirmações de desempenho sustentadas por benchmarks reproduzíveis.

**Princípio de escopo:** o projeto deve estar completo e demonstrável ao final da Fase 4 (núcleo MySQL/Python). BigQuery e dashboard são extensões.

## 3. Stack

| Camada                 | Tecnologia                                           | Obrigatória no núcleo |
| ---------------------- | ---------------------------------------------------- | --------------------- |
| Backend                | Python 3.12+ / FastAPI / Pydantic v2                 | Sim                   |
| Banco transacional     | MySQL 8.0+ (InnoDB)                                  | Sim                   |
| Acesso a dados         | SQLAlchemy 2.0 (Core para consultas críticas) / Alembic | Sim                |
| Fila de jobs           | Tabela MySQL + `SELECT ... FOR UPDATE SKIP LOCKED`   | Sim                   |
| Testes                 | Pytest, Testcontainers (MySQL real), Hypothesis      | Sim                   |
| Qualidade              | Ruff, mypy (strict)                                  | Sim                   |
| Infraestrutura         | Docker / Docker Compose                              | Sim                   |
| CI                     | GitHub Actions (lint, tipos, testes)                 | Sim                   |
| Banco analítico        | Google BigQuery                                      | Não (opcional)        |
| Análise de grafos      | BigQuery Graph / GQL                                 | Não (opcional)        |
| Frontend               | React + TypeScript + Cytoscape.js (mínimo)           | Não                   |

Não usar Redis, Celery nem Kafka: a fila em MySQL é suficiente e é parte do que o projeto demonstra.

## 4. Arquitetura

```
Synthetic Data Generator (Python) ──► ground_truth (cenários marcados)
               │
               ▼
        MySQL 8 (fonte da verdade)
   ledger · idempotência · alertas · jobs
               │
     ┌─────────┼──────────────┐
     ▼         ▼              ▼
  FastAPI   Job Worker     Risk Rules
  (API)     (SKIP LOCKED)  (SQL + Python)
               │
               ▼  [opcional]
     Export Parquet ──► BigQuery (load job → staging → MERGE)
                               │
                               ▼
                     Property Graph + GQL
               │
               ▼
     Dashboard mínimo (alertas + grafo da conta)
```

**Princípios:**

1. MySQL é a única fonte da verdade. BigQuery é derivado e pode ser reconstruído a qualquer momento.
2. `docker compose up` sobe o núcleo completo **sem credenciais GCP**.
3. Os resultados das consultas GQL e dos benchmarks ficam versionados no repositório (`docs/results/`), para que o avaliador os veja sem rodar nada no GCP.

## 5. Modelagem relacional

### 5.1 Convenções

- Valores monetários em `BIGINT` (centavos), com moeda única no MVP (ADR-002).
- Timestamps em `DATETIME(6)` UTC.
- Chaves primárias `BIGINT UNSIGNED AUTO_INCREMENT`. Identificadores públicos em `BINARY(16)` (UUID) apenas onde expostos pela API.
- Dados pessoais de vínculo (telefone, e-mail, endereço, IP) armazenados como hash (SHA-256 com *pepper*), nunca em claro.

### 5.2 Entidades

| Tabela               | Propósito                                                                    |
| -------------------- | ---------------------------------------------------------------------------- |
| `customers`          | Clientes fictícios                                                           |
| `customer_identifiers` | Hashes de telefone/e-mail/endereço (`type`, `value_hash`), base dos vínculos entre clientes |
| `accounts`           | Contas; `status`, `balance` materializado, `version` para controle otimista  |
| `devices`            | Dispositivos (fingerprint em hash)                                           |
| `account_devices`    | Conta ↔ dispositivo, com `first_seen_at` e `last_seen_at`                    |
| `transfers`          | Transferência gravada já como `posted` ou `rejected` na mesma transação das partidas (sem estado `pending`); append-only |
| `ledger_entries`     | Partidas dobradas (débito/crédito) por transferência; imutáveis              |
| `idempotency_keys`   | Chave única, hash do request, resposta armazenada, expiração                 |
| `risk_rules`         | Catálogo de regras com `version` e parâmetros                                |
| `risk_alerts`        | Alerta por conta/regra/versão, com status de investigação                    |
| `alert_evidence`     | Evidências do alerta (ids de transferências, contas, caminhos)               |
| `analysis_jobs`      | Fila de jobs: `status`, `attempts`, `run_after`, `locked_by`, `last_error`    |
| `sync_state`         | Marca d'água por tabela para o pipeline do BigQuery                          |
| `ground_truth_cases` | Cenários suspeitos plantados pelo gerador (tipo, janela, seed)               |
| `ground_truth_case_accounts` | Contas de cada cenário e seu papel (`member`, `source`, `collector`, `actor`) |

### 5.3 Invariantes (testados)

- Para cada transferência `posted`, a soma das `ledger_entries` é zero.
- `accounts.balance` é igual à soma das entradas da conta (verificação de reconciliação).
- Nenhum saldo fica negativo por concorrência (sem gasto duplo).
- A mesma chave de idempotência com o mesmo payload produz a mesma resposta; com payload diferente, produz `409`.

### 5.4 Vínculos para o grafo

- Cliente → possui → Conta
- Conta → transfere para → Conta (agregado a partir de `transfers`)
- Conta → usa → Dispositivo
- Cliente → compartilha identificador → Cliente (mesmo `value_hash`)

### 5.5 Particionamento

Tabelas InnoDB particionadas não aceitam foreign keys. A decisão (particionar `transfers` e `ledger_entries` por data, ou manter as FKs e usar índices adequados) será tomada com base em benchmark e registrada no ADR-005.

## 6. Módulos

### Módulo A — Gerador de dados sintéticos

- Determinístico, a partir de uma *seed*, e configurável por volume (10k, 1M, 10M transferências).
- Carga em massa com lotes e `LOAD DATA LOCAL INFILE`, comparando as estratégias.
- Cenários plantados e registrados em `ground_truth_cases`:
  - anel de transferências circulares (profundidade de 3 a 6);
  - *smurfing*: muitas transferências pequenas convergindo para um destinatário;
  - rajada de alta frequência em uma conta;
  - contas de clientes diferentes compartilhando dispositivo ou identificador.
- Ruído legítimo realista, para que as regras tenham falsos positivos medíveis.
  - Famílias legítimas (2–3 clientes, ~3% da base) compartilham endereço e um dispositivo, fora do ground truth.
  - Contas dos cenários também geram ruído, exceto entre o aporte que financia o cenário (1–6 h antes do primeiro envio) e o último envio; o depósito inicial delas segue a mesma distribuição das demais.

### Módulo B — Processamento de transferências

- `POST /transfers` com o header `Idempotency-Key` obrigatório.
- Transação única: travar as duas contas com `SELECT ... FOR UPDATE` **em ordem crescente de id** (evita deadlock), validar o saldo, gravar a transferência e as partidas, atualizar os saldos.
- Retry com backoff para deadlock (erro 1213) e lock wait timeout (erro 1205).
- Nível de isolamento escolhido e justificado (ADR-003).
- Consultas: contas, extrato com **paginação por keyset**, transferências por filtro.

### Módulo C — Detecção de risco

Regras em SQL, orquestradas em Python, executadas como jobs:

| Regra                    | Técnica principal                                          |
| ------------------------ | ---------------------------------------------------------- |
| Alta frequência          | Window function com `RANGE INTERVAL ... PRECEDING`         |
| Concentração em destino  | Agregação por janela temporal + limiar relativo            |
| Transferência circular   | CTE recursiva com limite de profundidade e caminho acumulado |
| Dispositivo/identificador compartilhado | Self-join em `account_devices` / `customer_identifiers` |

- Cada alerta registra a regra, a versão e as evidências. A reexecução é idempotente (chave única por regra/versão/conta/janela).
- **Relatório de qualidade:** precisão e recall de cada regra contra `ground_truth_cases`.
- Alertas são sinais para investigação, não comprovação de fraude.

### Módulo D — Fila de jobs

- Worker Python que busca jobs com `SELECT ... FOR UPDATE SKIP LOCKED`.
- Vários workers em paralelo sem processamento duplicado (testado).
- Tentativas com backoff, `max_attempts` e estado `dead`.
- Encerramento gracioso (SIGTERM) e recuperação de jobs órfãos por timeout de lock.

### Módulo E — Graph Intelligence (opcional)

**Pipeline MySQL → BigQuery:**

- `transfers` e `ledger_entries` são append-only, então a marca d'água é o `id`.
- Tabelas mutáveis (`accounts`, `customers`, `account_devices`) usam marca d'água composta `(updated_at, id)`.
- Fluxo: extração em lote → Parquet → **load job** (gratuito) para staging → `MERGE` no destino → atualização de `sync_state` somente após sucesso.
- O pipeline é reexecutável sem duplicar dados.

**Property Graph e GQL:**

- Grafo definido sobre as tabelas do BigQuery: nós Customer, Account, Device; arestas Owns, Transfers, Uses, SharesIdentifier.
- Consultas: caminhos circulares de 2 a 6 saltos, vizinhança de uma conta alertada, componentes ligados por dispositivo ou identificador.

**Comparação SQL × GQL:**

- As mesmas perguntas respondidas com CTE recursiva no MySQL e com GQL no BigQuery.
- Critérios: legibilidade (linhas e complexidade), tempo, bytes processados e custo.
- Hipótese a verificar: o GQL ganha em **expressividade**, não necessariamente em desempenho, já que é uma camada de consulta sobre tabelas, sem armazenamento nativo de grafo.

**Controle de custos:**

- Tabelas particionadas por data e clusterizadas por `account_id`.
- `maximum_bytes_billed` em todas as consultas.
- Alerta de orçamento configurado no projeto GCP.
- Uso do nível gratuito (1 TiB de consulta por mês, 10 GB de armazenamento). Verificar as limitações do sandbox e o status (GA ou Preview) do BigQuery Graph antes da Fase 6.

### Módulo F — Dashboard mínimo

- Lista de alertas com filtros (período, regra, status).
- Detalhe do alerta com as evidências.
- Grafo da vizinhança da conta (Cytoscape.js), alimentado pela API (dados do MySQL; GQL quando disponível).
- Fora do escopo: métricas de sistema, autenticação de usuários e edição de dados.

## 7. Requisitos não funcionais

- Integridade: FKs, constraints e invariantes testados.
- Idempotência na API, nas regras e no pipeline.
- Tratamento de falhas: retry de deadlock, jobs com backoff, pipeline reexecutável.
- Logs estruturados (JSON) com `request_id` e `job_id`.
- Credenciais via variáveis de ambiente; nenhum segredo no repositório.
- Ambiente reproduzível: `docker compose up` e `uv run poe seed`.
- Testes de integração sempre contra MySQL real (Testcontainers), nunca SQLite.

## 8. Testes

- **Unitários:** validação, regras de negócio, cálculo de janelas.
- **Integração:** repositórios, API e regras contra MySQL real.
- **Propriedade (Hypothesis):** sequências aleatórias de transferências preservam os invariantes do ledger.
- **Concorrência:** N transferências simultâneas sobre as mesmas contas, sem saldo negativo nem gasto duplo; N workers sem job duplicado.
- **Idempotência:** requisições repetidas e reexecução de regras e do pipeline.

## 9. Benchmarks

Scripts em `benchmarks/`, com resultados em `docs/results/`:

1. Consultas críticas sem e com índice, em 1M e 10M de transferências (`EXPLAIN ANALYZE` antes e depois).
2. Paginação por keyset contra `OFFSET` em páginas profundas.
3. Carga em massa: inserts individuais contra `executemany` em lotes contra `LOAD DATA`.
4. Vazão de transferências concorrentes e taxa de deadlock/retry.
5. Detecção de ciclos: CTE recursiva contra GQL, variando profundidade e volume.
6. Precisão e recall de cada regra de detecção.

## 10. ADRs previstos

| ADR | Decisão                                                                 |
| --- | ----------------------------------------------------------------------- |
| 001 | MySQL como fonte da verdade; BigQuery derivado e opcional               |
| 002 | Representação monetária em centavos (`BIGINT`)                          |
| 003 | Modelo de ledger por partidas dobradas, saldo materializado e nível de isolamento |
| 004 | Estratégia de idempotência (tabela dedicada, hash do request)           |
| 005 | Particionamento × foreign keys                                          |
| 006 | Fila em MySQL com `SKIP LOCKED` em vez de Celery/Redis                  |
| 007 | Sync incremental por marca d'água em vez de CDC (Debezium/Datastream como evolução) |
| 008 | SQLAlchemy síncrono ou assíncrono                                       |
| 009 | Hash de dados pessoais usados como vínculo                              |

## 11. Fases de implementação

| Fase | Entrega                                                                    | Marco                       |
| ---- | -------------------------------------------------------------------------- | --------------------------- |
| 1    | Docker, CI, schema e migrations, gerador com *ground truth*                 | Dados reproduzíveis         |
| 2    | API de transferências: idempotência, concorrência, testes de invariantes    | Núcleo transacional         |
| 3    | Regras de risco, alertas e evidências, relatório de precisão e recall       | Detecção mensurável         |
| 4    | Benchmarks 1–4, ADRs do MySQL, README                                      | **Projeto apresentável**    |
| 5    | Fila de jobs e pipeline incremental para o BigQuery                         | Camada analítica            |
| 6    | Property Graph, consultas GQL, benchmark 5                                  | Comparação SQL × GQL        |
| 7    | Dashboard mínimo e GIF de demonstração no README                           | Demonstração visual         |

A fila de jobs pode ser antecipada para a Fase 3 se as regras rodarem como jobs desde o início.

## 12. Critérios de sucesso

- `docker compose up -d && uv run poe migrate && uv run poe seed && uv run poe check` funciona em máquina limpa.
- Invariantes do ledger e testes de concorrência passando na CI.
- Toda afirmação de desempenho tem `EXPLAIN ANALYZE` ou benchmark versionado.
- Precisão e recall publicados para cada regra.
- Pipeline reexecutado sem duplicação (verificado por contagem e checksum).
- Comparação SQL × GQL documentada com conclusão honesta, inclusive onde o GQL não ganha.
- README com arquitetura, decisões, resultados e demonstração.

## 13. Fora do escopo

Machine learning, processamento de pagamentos reais, detecção em tempo real distribuída, CDC por binlog, multi-tenancy, múltiplas moedas, autenticação de usuários finais e Kubernetes.
