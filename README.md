# Nexus — Transaction Intelligence Platform

[![CI](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml)

Plataforma de inteligência transacional com Python e MySQL, com BigQuery Graph como camada analítica opcional. Veja a [spec](spec.md).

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

## Dados sintéticos

`nexus seed --profile {tiny,small,medium,large} --seed 42 [--reset]` gera clientes, contas, dispositivos e transferências de forma determinística (a mesma seed gera sempre os mesmos dados) e planta cenários suspeitos registrados em `ground_truth_cases`: anéis de transferência, smurfing, rajadas, dispositivo compartilhado e telefone compartilhado. Ao final, o comando confere os invariantes do ledger.

| Perfil | Clientes | Dias | Transferências | Carga (base, inserts em lotes) |
| ------ | -------- | ---- | -------------- | ------------------------------ |
| small  | 2 000    | 30   | ~12,7 mil      | ~3 s                           |

A comparação de estratégias de carga (`executemany` × `LOAD DATA`) fica para os benchmarks da Fase 4.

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
