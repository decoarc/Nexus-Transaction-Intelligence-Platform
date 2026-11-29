# Nexus — Transaction Intelligence Platform

[![CI](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml)

[English](README.md) · **Português (Brasil)** · [Español](README.es.md)

Plataforma de inteligência transacional com Python e MySQL, com BigQuery Graph como camada analítica opcional. Veja a [spec](spec.md).

![Dashboard: alertas, evidências e grafo da vizinhança](docs/demo.gif)

O que o projeto demonstra:

- **Núcleo transacional correto sob concorrência:** ledger de partidas dobradas, travas `FOR UPDATE` em ordem, retry de deadlock e idempotência atômica, provados por testes contra MySQL real (concorrência, Hypothesis).
- **Detecção de risco em SQL:** window functions, CTE recursiva e self-joins, com precisão e recall medidos contra cenários plantados.
- **Fila de jobs no próprio MySQL** com `SKIP LOCKED`, backoff, recuperação de órfãos e encerramento gracioso.
- **Toda afirmação de desempenho com número:** benchmarks versionados de índices, paginação, carga em massa, concorrência e particionamento, com `EXPLAIN ANALYZE`.
- **Decisões registradas em ADRs,** inclusive onde o número contrariou a intuição (manter FKs em vez de particionar).

## Arquitetura

```
Gerador de dados sintéticos (Python) ──► ground truth (cenários marcados)
               │
               ▼
        MySQL 8.4 (fonte da verdade)
   ledger · idempotência · alertas · jobs
               │
     ┌─────────┼──────────────┐
     ▼         ▼              ▼
  FastAPI   Job Worker     Regras de risco
  (API)     (SKIP LOCKED)  (SQL + Python)
               │
               ▼  [opcional, fases 5–7]
     Export Parquet ──► BigQuery ──► Property Graph + GQL
               │
               ▼
     Dashboard mínimo (alertas + grafo da conta)
```

O MySQL é a única fonte da verdade. O BigQuery é derivado e pode ser reconstruído ([ADR-001](docs/adr/001-mysql-fonte-da-verdade.md)), e `docker compose up` sobe o núcleo inteiro sem credenciais de nuvem.

## Pré-requisitos

- Docker (Docker Desktop no Windows)
- [uv](https://docs.astral.sh/uv/)

## Como rodar

```bash
cp .env.example .env          # ajuste NEXUS_PII_PEPPER
docker compose up -d          # MySQL 8.4
uv sync
uv run poe migrate            # aplica as migrations
uv run poe seed               # gera e carrega o perfil "small"
uv run poe check              # lint, formatação, tipos e testes
```

Com `NEXUS_BQ_PROJECT` no `.env`, o `poe check` também roda os testes `-m bigquery` contra o BigQuery real, e eles são cobrados ([setup do GCP](docs/gcp-setup.md#6-variáveis-do-nexus)).

Para volumes maiores, carregue por `LOAD DATA LOCAL INFILE`, que é ~2x mais rápido que inserts em lotes ([benchmark](docs/results/bench-load.md)):

```bash
uv run nexus seed --profile medium --strategy load-data --reset   # ~1M de transferências
```

## Dados sintéticos

`nexus seed --profile {tiny,small,medium,large} --seed 42 [--reset]` gera clientes, contas, dispositivos e transferências de forma determinística (a mesma seed gera sempre os mesmos dados) e planta cenários suspeitos registrados em `ground_truth_cases`: anéis de transferência, smurfing, rajadas, dispositivo compartilhado e telefone compartilhado. Ao final, o comando confere os invariantes do ledger.

| Perfil | Clientes | Dias | Transferências | Carga |
| ------ | -------- | ---- | -------------- | ----- |
| small  | 2 000    | 30   | ~12,7 mil      | ~3 s (inserts em lotes) |
| medium | 50 000   | 90   | ~1,06M         | 49 s por `LOAD DATA`, 99 s em lotes (só a carga, sem a geração) |
| large  | 300 000  | 180  | ~10,4M         | 13 min por `LOAD DATA`, 20 min em lotes (só a carga) |

`--strategy load-data` gera o dataset em CSV e o carrega por `LOAD DATA LOCAL INFILE`, com o mesmo resultado do `executemany` (há teste comparando os dois).

## API de transferências

Subir a API:

```bash
docker compose up -d --build   # MySQL + API em http://127.0.0.1:8000
# ou, fora do Docker:
uv run poe api
```

A documentação interativa fica em `http://127.0.0.1:8000/docs`. Contas e transferências são identificadas pelo UUID público, nunca pelo id interno.

| Método e rota | O que faz |
| --- | --- |
| `POST /transfers` | Transfere entre duas contas. Exige o header `Idempotency-Key` |
| `GET /accounts/{id}` | Saldo e status da conta |
| `GET /accounts/{id}/entries?limit&cursor` | Extrato (partidas da conta), mais recente primeiro |
| `GET /transfers?account_id&status&created_from&created_to&limit&cursor` | Transferências por filtro |
| `GET /health` | Verifica a conexão com o banco |

As listas são paginadas por keyset: a resposta traz `next_cursor`, que vai no parâmetro `cursor` da próxima página (`limit` de 1 a 200, padrão 50).

Respostas do `POST /transfers`:

| Situação | Status | Grava |
| --- | --- | --- |
| Transferência efetivada | `201` | transferência `posted`, 2 partidas e saldos |
| Sem saldo, ou conta congelada/encerrada | `422` | transferência `rejected` com o motivo (`insufficient_funds`, `source_inactive`, `destination_inactive`) |
| Conta inexistente | `404` | nada |
| Valor inválido, origem = destino, conta `system` | `422` | nada |
| `Idempotency-Key` ausente ou inválida | `400` | nada |
| Mesma chave, mesmo pedido | resposta original + `Idempotent-Replayed: true` | nada |
| Mesma chave, pedido diferente | `409` | nada |
| Banco ocupado após 3 novas tentativas | `503` + `Retry-After` | nada |

Exemplo, depois do `uv run poe seed`:

```bash
# dois UUIDs de contas com saldo
docker compose exec mysql mysql -unexus -pnexus nexus -N -e \
  "SELECT BIN_TO_UUID(public_id) FROM accounts WHERE kind='customer' ORDER BY balance_cents DESC LIMIT 2"

curl -i -X POST http://127.0.0.1:8000/transfers \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" \
  -d '{"source_account_id":"<uuid-1>","destination_account_id":"<uuid-2>","amount_cents":1500}'
# repetir o mesmo comando devolve a mesma transferência com "Idempotent-Replayed: true"
```

Como a consistência é garantida:

- Uma única transação em `READ COMMITTED` grava a chave de idempotência, trava as duas contas com `SELECT ... FOR UPDATE` em ordem crescente de id, decide o resultado e grava transferência, partidas e saldos ([ADR-003](docs/adr/003-ledger-partidas-dobradas.md)).
- Deadlocks (1213) e lock wait timeouts (1205) repetem a transação inteira com backoff.
- A idempotência é atômica com a transferência e segura para requisições simultâneas com a mesma chave ([ADR-004](docs/adr/004-idempotencia.md)).
- O acesso ao banco é síncrono, porque o gargalo é a trava de linha e não a espera de I/O ([ADR-008](docs/adr/008-acesso-sincrono.md)).
- Os testes provam isso contra MySQL real: 50 transferências simultâneas da mesma conta efetivam exatamente as que cabem no saldo, sequências aleatórias (Hypothesis) preservam os invariantes do ledger, e um deadlock real é absorvido pelo retry.

Os logs saem em JSON, um por requisição, com `request_id` (o header `X-Request-ID` do cliente é aproveitado ou gerado).

## Detecção de risco

Cinco regras em SQL, orquestradas em Python, gravam alertas com evidências em `risk_alerts` e `alert_evidence`:

| Regra | Técnica no MySQL | Persegue |
| --- | --- | --- |
| `high_frequency` | window function `COUNT(*) OVER (... RANGE INTERVAL 60 MINUTE PRECEDING)` | rajadas de envios |
| `destination_concentration` | origens distintas por janela de 24 h (subconsulta correlacionada; o MySQL não tem `COUNT(DISTINCT) OVER`) | smurfing |
| `circular_transfer` | CTE recursiva com caminho acumulado, ordem temporal e limite de profundidade | anéis de 3 a 6 contas em 72 h |
| `shared_device` | self-join em `account_devices` + `ROW_NUMBER()` | dispositivo de 3+ clientes |
| `shared_identifier` | self-join em `customer_identifiers` (hashes) + `ROW_NUMBER()` | telefone/e-mail/endereço de 3+ clientes |

```bash
uv run nexus detect                      # período inteiro dos dados; --from/--to/--rule para recortar
uv run poe report                        # seed small → detect → docs/results/precision-recall.md
```

Reexecutar não duplica alertas (chave única por regra, versão, conta e dia), e rodar o período em fatias dá o mesmo resultado que rodá-lo inteiro. Os parâmetros de cada regra ficam versionados em `risk_rules`.

O [relatório de precisão e recall](docs/results/precision-recall.md) compara cada regra com os cenários plantados pelo gerador. As regras de compartilhamento ficam em torno de 32–38% de precisão com 100% de recall, porque famílias legítimas também dividem endereço e dispositivo. As regras de transferência chegam a 100%, mas o próprio relatório explica por que esse número diz mais sobre o ruído sintético (no máximo 2 envios por hora fora dos cenários) do que sobre o desempenho em produção.

## Fila de jobs

A detecção também roda em segundo plano, por uma fila na própria tabela `analysis_jobs`, sem Redis nem Celery ([ADR-006](docs/adr/006-fila-em-mysql.md)). Vários workers pegam jobs com `SELECT ... FOR UPDATE SKIP LOCKED`: cada um pula as linhas que outro já travou, então nenhum job é processado por dois workers ao mesmo tempo e nenhum worker fica esperando.

```
 queued ──claim──► running ──ok──► succeeded
   ▲                  ├── erro passageiro ──► queued de novo, com espera de 5 s, 10 s, 20 s ... até 300 s
   │                  ├── 5ª falha ─────────► dead
   │                  └── erro permanente ──► failed (tipo desconhecido, payload inválido)
   └── worker morto: job running há mais de 10 min volta para a fila
```

```bash
docker compose up -d --build --scale worker=3   # MySQL, API e 3 workers
uv run nexus jobs enqueue detect                # um job por regra de transferência e dia,
                                                # um por regra de compartilhamento no período
uv run nexus jobs status                        # jobs por tipo e status, últimos erros
uv run nexus jobs enqueue purge-idempotency     # apaga chaves de idempotência vencidas
uv run nexus worker --until-empty               # um worker local que sai quando a fila esvazia
```

- O job roda fora da transação que o pegou. Ao terminar, o worker só grava o resultado se o job ainda for dele; se foi recuperado como órfão nesse meio-tempo, o resultado é descartado.
- `docker compose stop worker` manda SIGTERM: o worker termina o job em andamento e sai sem pegar outro.
- A entrega é *pelo menos uma vez*, e os jobs são idempotentes: rodar a detecção pela fila, com 3 workers, dá exatamente os mesmos alertas que `nexus detect` sobre o período inteiro (há teste para isso).
- Os logs do worker saem em JSON com `job_id`, `job_type`, `attempt` e `worker_id`.

## Camada analítica (BigQuery)

Uma cópia incremental das 8 tabelas de negócio vai para o BigQuery, para análise sem carga no banco transacional ([ADR-007](docs/adr/007-sync-incremental-por-marca-dagua.md)). É opcional: sem `NEXUS_BQ_PROJECT`, o resto do sistema roda igual.

1. Cada tabela tem uma marca d'água no `sync_state` do MySQL: o último `id` (tabelas só de inserção) ou o último `(updated_at, id)` (tabelas mutáveis), sempre com uma margem de atraso (5 min) para não pular transações que ainda não fizeram commit.
2. As linhas depois da marca saem em lotes de Parquet e sobem por load job (gratuito) para uma tabela de staging.
3. Um `MERGE` idempotente leva a staging para a tabela final: insere o que falta e, nas mutáveis, só atualiza com `updated_at` mais novo. Repetir a rodada não duplica nada.
4. A marca só avança depois do `MERGE`; uma falha no meio faz a próxima rodada repetir o lote.

```bash
uv run nexus sync init                      # dataset e tabelas (particionadas e agrupadas)
uv run nexus sync run --lag 0 --quiet-db    # carga inicial, com as escritas paradas
uv run nexus sync run                       # rodadas incrementais, com o banco em uso
uv run nexus sync status                    # marca d'água de cada tabela
uv run nexus sync verify                    # contagem e checksums MySQL × BigQuery (banco parado)
uv run nexus jobs enqueue sync              # ou pela fila: um job por tabela
uv run nexus sync init --recreate           # depois de `nexus seed --reset`: recria o destino
```

A carga inicial vai sem margem porque, com a margem padrão, a marca das tabelas só de inserção só avança quando um instantâneo amadurece, e a rodada seguinte copiaria tudo de novo. Depois de `nexus seed --reset`, os ids recomeçam em 1 e o `sync_state` é apagado: o `sync run` recusa um destino com linhas e sem marca, e `nexus sync init --recreate` recria as tabelas de destino antes da nova carga (com as escritas paradas).

O [guia de setup](docs/gcp-setup.md) cria o projeto GCP, o alerta de orçamento e as credenciais. Toda consulta sai com `maximum_bytes_billed`. No perfil `medium`, a carga inicial levou 5 min, as 20 transferências seguintes 30 s, e a fase toda, testes incluídos, cobrou 1,5 GiB, 0,15% da camada gratuita ([resultados](docs/results/sync.md)).

## Grafo (BigQuery Graph e GQL)

Sobre as tabelas sincronizadas, um Property Graph (`nexus_graph`) liga clientes, contas e dispositivos. As transferências entram de dois jeitos: uma aresta por transferência, para a pergunta temporal, e uma por par de contas, para as estruturais ([ADR-010](docs/adr/010-grafo-sobre-visoes.md)). As mesmas quatro perguntas existem em CTE recursiva (MySQL) e em GQL, lado a lado em `src/nexus/graph/queries/`:

| Pergunta | O que responde |
| --- | --- |
| Q1 | Anéis temporais: dinheiro que sai e volta à conta em até 72 h, a regra `circular_transfer` |
| Q2 | Anéis estruturais de k contas que passam por contas-semente |
| Q3 | Vizinhança de uma conta em 1 a 3 saltos, com a menor distância |
| Q4 | Contas ligadas por dispositivo ou identificador compartilhado |

```bash
uv run nexus graph init                                   # visões e grafo (idempotente)
uv run nexus graph query q3 --account 42 --depth 2        # nas duas bases, com conferência
uv run nexus bench graph --profile medium --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
```

O benchmark 5 deu os mesmos conjuntos nas duas bases em todas as 58 células em que as duas terminaram, e nenhuma base venceu sempre. Os tempos comparam o job do BigQuery com a parede do MySQL; a parede do BigQuery soma cerca de 1–1,5 s. Em Q1, o BigQuery vence 12 das 20 células pelo job (7 pela parede), nas janelas de 7 e 30 dias e nas profundidades rasas do período inteiro. Mas o MySQL vence a configuração da regra: ela busca anéis de 3 a 6 transferências, e na profundidade 6 do período inteiro o MySQL leva 10,6 s contra mais de 120 s. A CTE poda pela ordem no tempo, coisa que o GQL do BigQuery não expressa dentro do quantificador. O MySQL também vence Q4. O GQL vence as perguntas puramente estruturais (Q2 e Q3), com consultas de 8 a 11 linhas contra 33 a 36. Por isso a regra fica no MySQL, e o grafo serve à investigação ([resultados](docs/results/bench-graph.md)).

## Dashboard

Uma tela única em `/` lista os alertas, mostra as evidências de cada um em texto e desenha o grafo da vizinhança (contas, clientes, dispositivos e identificadores), lido só do MySQL. Os dados são sintéticos, e cada alerta leva um selo que o compara com o gabarito do gerador: fraude plantada, falso positivo ou caso de outro cenário. A faixa de regras traz precisão e recall de cada uma.

```bash
uv run poe demo    # semeia o perfil small (seed 42) e roda a detecção
uv run poe api     # sobe a API; o dashboard fica em http://localhost:8000
```

Para regenerar o GIF acima, com a API no ar (as dependências ficam no grupo `demo`, fora do `dev`):

```bash
uv run --group demo playwright install chromium
uv run --group demo python scripts/demo_gif.py    # grava docs/demo.gif
```

## Benchmarks

Os números abaixo vêm de dois perfis, os dois com MySQL 8.4 e buffer pool de 4 GiB: `medium` (1,06M de transferências) e `large` (10,4M). O [resumo](docs/results/benchmarks.md) traz a pergunta de cada benchmark e o comando para reproduzir, e cada relatório traz o ambiente, todas as repetições e os `EXPLAIN ANALYZE`.

| Benchmark | 1M de transferências | 10M de transferências |
| --- | --- | --- |
| [Índices](docs/results/bench-index.md) | Extrato e transferências da conta: ~1 ms com índice, 135–270 ms sem (150–250x). | Com índice, continua ~1–2 ms. Sem índice, 0,7–2,7 s (800–1 650x). |
| [Índices que não ajudam](docs/results/bench-index.md) | Em duas consultas das regras de risco, o índice não entra no plano (1,0–1,1x). | Mesmo resultado. A regra de dispositivo compartilhado vai de 0,4 s a 4,3 s, porque varre todas as contas. |
| [Keyset × OFFSET](docs/results/bench-pagination.md) | Na profundidade 1.000.000: keyset 2,4 ms, OFFSET 121 ms (50x). | Na profundidade 5.000.000: keyset 1,2 ms, OFFSET 461 ms (399x). |
| [Carga em massa](docs/results/bench-load.md) | `LOAD DATA` 49 s, `executemany` em lotes 99 s, inserts individuais ~6 h (extrapolado). | `LOAD DATA` 13 min, `executemany` 20 min, inserts individuais ~74 h (extrapolado). |
| [Concorrência](docs/results/bench-concurrency.md) | Satura em ~229 transferências/s (16 threads) e ~147/s em contas quentes. Zero deadlocks. | ~215/s e ~149/s. Zero deadlocks, ledger sem violações. |
| [Particionamento × FKs](docs/results/bench-partition.md) | A partição vence na soma de um mês (2,3x) e no descarte (28 ms contra 8 s). No caminho transacional, empata. | Soma de um mês 4,6x mais rápida, descarte em 31 ms contra 67 s. No caminho transacional, empata. As FKs ficam ([ADR-005](docs/adr/005-particionamento-x-foreign-keys.md)). |
| [CTE recursiva × GQL](docs/results/bench-graph.md) | Mesmos conjuntos nas duas bases. MySQL vence o anel temporal na profundidade 6 (10,6 s contra mais de 120 s) e o componente (0,6 s contra 6 s). GQL vence o anel estrutural e a vizinhança (1,4–9,5 s contra 12,6–16,1 s, tempo de job do BigQuery). | — |

```bash
uv run nexus bench all --profile medium --reset --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
uv run nexus bench index --profile medium        # um benchmark só
```

## Decisões (ADRs)

Cada escolha de arquitetura tem um ADR com contexto, alternativas descartadas e consequências, inclusive as que ficaram sem medir. A coluna da direita resume o motivo.

| ADR | Decisão | Por quê |
| --- | --- | --- |
| [001](docs/adr/001-mysql-fonte-da-verdade.md) | MySQL como fonte da verdade; BigQuery derivado e opcional | Duas fontes da verdade gerariam conflitos, e exigir conta GCP impediria quem avalia de rodar o projeto |
| [002](docs/adr/002-dinheiro-em-centavos.md) | Dinheiro em centavos (`BIGINT`) | `FLOAT` não é exato, e `DECIMAL` vira `Decimal` em Python, fácil de misturar com `float` por engano |
| [003](docs/adr/003-ledger-partidas-dobradas.md) | Ledger de partidas dobradas, saldo materializado, `READ COMMITTED` e travas em ordem | As travas `FOR UPDATE` já serializam quem mexe na mesma conta; `REPEATABLE READ` só somaria gap locks. A ordem por id evita deadlock entre A→B e B→A (zero deadlocks no benchmark) |
| [004](docs/adr/004-idempotencia.md) | Idempotência em tabela dedicada, com hash do request | Gravada na mesma transação da transferência: ou as duas existem, ou nenhuma. Um Redis não seria atômico com o banco |
| [005](docs/adr/005-particionamento-x-foreign-keys.md) | Manter as foreign keys em vez de particionar por data | A partição só vence na soma do mês e no descarte, que o ledger append-only não usa, e empata no caminho transacional. Custaria as FKs e a unicidade de `public_id` |
| [006](docs/adr/006-fila-em-mysql.md) | Fila em MySQL com `SKIP LOCKED` em vez de Celery/Redis | Nenhum serviço a mais, e enfileirar pode ser atômico com outras escritas |
| [007](docs/adr/007-sync-incremental-por-marca-dagua.md) | Sincronização incremental com o BigQuery por marca d'água com margem de atraso, staging e `MERGE` | Ids são confirmados fora de ordem sob concorrência; sem margem, o sync pularia linhas. O `MERGE` torna a repetição inofensiva |
| [008](docs/adr/008-acesso-sincrono.md) | SQLAlchemy síncrono | O gargalo é a trava de linha no banco, não a espera de I/O, e o async não aumentaria a vazão |
| [009](docs/adr/009-hash-de-dados-pessoais.md) | HMAC-SHA256 com pepper para os dados pessoais de vínculo | Sem segredo, telefones e e-mails se revertem por dicionário; um salt por linha destruiria a igualdade que o vínculo precisa |
| [010](docs/adr/010-grafo-sobre-visoes.md) | Property Graph sobre visões das tabelas sincronizadas, com uma aresta por transferência e outra por par de contas | Visões nunca ficam defasadas do sync. A aresta por transferência preserva a ordem no tempo que a regra de anel exige |
