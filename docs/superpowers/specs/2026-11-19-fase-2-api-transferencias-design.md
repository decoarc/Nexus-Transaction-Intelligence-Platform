# Fase 2 — API de transferências (design)

**Data:** 2026-11-19 · **Spec:** [`spec.md`](../../../spec.md) §6 Módulo B, §5.3, §7, §8 · **Base:** Fase 1 (branch `fase-1-fundacao`, PR #1)

## Intenção

O projeto é um portfólio para uma vaga focada em MySQL e Python. A Fase 2 entrega o **núcleo transacional**: uma API que move dinheiro entre contas sem gasto duplo sob concorrência e prova isso com testes contra MySQL real. É a parte que mais demonstra domínio de transações, travas e isolamento no MySQL, então a correção e a clareza das decisões valem mais que a quantidade de endpoints.

## Objetivos

- `POST /transfers` idempotente (header `Idempotency-Key`), em transação única, com travas em ordem crescente de id e retry de deadlock.
- Consultas: conta, extrato com paginação por keyset, transferências por filtro.
- Testes de concorrência, de propriedade (Hypothesis) e de idempotência, todos contra MySQL real (Testcontainers), passando na CI.
- ADR-004 (idempotência), ADR-008 (síncrono) e atualização do ADR-003 (nível de isolamento).

## Não objetivos

- Criar clientes, contas ou depósitos pela API (o seed cria tudo; a spec não pede).
- Autenticação (fora do escopo da spec, §13).
- Benchmark de vazão e taxa de deadlock (benchmark 4, Fase 4).
- Limpeza periódica de chaves de idempotência expiradas (vira job na Fase 5).

## Anti-objetivos

- Qualquer caminho que deixe saldo negativo em conta de cliente, que crie ou destrua dinheiro, ou que processe duas vezes a mesma chave de idempotência — mesmo que "raro".
- Testes de concorrência que passam por sorte (poucas threads, sem disputa real pela mesma conta).
- Usar SQLite ou mocks do banco nos testes de integração.

## Restrições

- Stack e regras da Fase 1: Python 3.12, uv, SQLAlchemy 2.0 Core, PyMySQL, Alembic, pydantic-settings, poe, Ruff, mypy strict, pytest + Testcontainers + Hypothesis.
- Schema existente (`src/nexus/db/schema.py`) já tem `accounts.version`, `transfers` (`posted`/`rejected`, append-only), `ledger_entries`, `idempotency_keys`. Mudanças de schema só por nova migration Alembic, com `alembic check` verde.
- Invariantes de `nexus.db.invariants.check_ledger` devem valer depois de qualquer teste que escreva transferências.
- `docker compose up` sobe o núcleo completo sem credenciais GCP (spec §4).

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **Síncrona**: FastAPI com rotas `def` (threadpool), SQLAlchemy síncrono + PyMySQL | Reaproveita engine e código da Fase 1; concorrência testável com threads reais; o gargalo é a trava de linha no MySQL, não I/O | **Escolhida** pelo usuário |
| Assíncrona: `async def` + `asyncmy`/`aiomysql` | Segundo engine e dois estilos de acesso no projeto; ganho só apareceria com esperas longas fora do banco (APIs externas, WebSocket), que não existem aqui | Descartada; o ADR-008 registra quando mudaria |

## Decisões

### Endpoints

Contas e transferências são expostas pelo `public_id` (UUID em texto), nunca pelo id interno (spec §5.1).

- `POST /transfers` — corpo `{source_account_id, destination_account_id, amount_cents}`; header `Idempotency-Key` obrigatório.
- `GET /accounts/{account_id}` — saldo, status, kind, datas.
- `GET /accounts/{account_id}/entries` — extrato (partidas da conta), mais recente primeiro, paginação por keyset com cursor opaco; resposta `{items, next_cursor}`.
- `GET /transfers` — filtros opcionais por conta (origem ou destino), status e período; paginação por keyset igual ao extrato.

### Respostas do `POST /transfers`

| Situação | Status | Efeito no banco |
| --- | --- | --- |
| Transferência efetivada | `201` | transferência `posted` + 2 partidas + saldos atualizados |
| Saldo insuficiente | `422` | transferência `rejected`, `rejection_reason = insufficient_funds` |
| Conta de origem ou destino não `active` (frozen/closed) | `422` | transferência `rejected` com motivo específico (ex.: `source_inactive`, `destination_inactive`) |
| Conta inexistente | `404` | nada |
| Conta `system` como origem ou destino | `422` | nada (erro de validação, não sinal de risco) |
| Valor ≤ 0, origem = destino, corpo inválido | `422` | nada |
| `Idempotency-Key` ausente ou inválida | `400` | nada |
| Mesma chave, mesmo pedido | resposta original (status e corpo) | nada |
| Mesma chave, pedido diferente | `409` | nada |

As rejeições de negócio são gravadas porque tentativas sem saldo são sinal de risco (ADR-003); o corpo do `422` traz a transferência `rejected`. Respostas `201` e `422` com transferência gravada são armazenadas na chave de idempotência; erros que não gravam nada não são.

### Idempotência (ADR-004)

- A chave é gravada em `idempotency_keys` **na mesma transação** da transferência, junto com o hash SHA-256 do pedido canônico e a resposta.
- A linha da chave é inserida **no início** da transação, antes das travas das contas (a resposta é preenchida no fim, na mesma transação). Ordem de travas, portanto: chave, depois contas em ordem crescente de id.
- Duas requisições simultâneas com a mesma chave: a segunda bloqueia no índice único até a primeira terminar; se a primeira confirmou, a segunda recebe erro de chave duplicada (1062), lê a linha existente, compara o hash e devolve a resposta armazenada ou `409`; se a primeira desfez, a segunda segue normalmente. O teste verifica o resultado (uma única transferência, respostas iguais), não o bloqueio em si.
- Expiração: 24 h. Uma chave expirada pode ser reutilizada: dentro da transação, a linha expirada é apagada (`DELETE ... WHERE idem_key = ? AND expires_at < agora`) antes do `INSERT`.

### Transação e concorrência

- Nível de isolamento `READ COMMITTED` na transação de transferência: as travas explícitas `SELECT ... FOR UPDATE` garantem a correção, e esse nível evita gap locks desnecessários do `REPEATABLE READ`. Justificativa entra no ADR-003.
- Ordem: gravar a chave de idempotência, resolver os UUIDs para ids internos, travar as duas contas com `FOR UPDATE` em ordem crescente de id, validar status e saldo, gravar transferência, partidas e saldos (`balance_cents` e `version + 1`), preencher a resposta na linha da idempotência, `COMMIT`.
- Marca d'água da Fase 5: com escritas concorrentes, ids autoincrementais podem ser confirmados fora de ordem, então `id > marca` pode pular uma linha confirmada tarde. A Fase 2 não serializa inserts; registra a consequência no ADR-003 e a correção (margem de atraso na marca d'água) fica para a Fase 5.
- Deadlock (1213) e lock wait timeout (1205): repetir a transação inteira até 3 vezes, com backoff exponencial e jitter. Esgotadas as tentativas, `503`.
- A conta `system` não é utilizável pela API (evita criar dinheiro); usá-la como origem ou destino é `422`.

### Consultas

- Keyset pelo `id` (mais recente primeiro), cursor opaco para o cliente.
- As consultas de `GET /transfers` por conta devem usar os índices existentes; se o `EXPLAIN` mostrar que não usam, criar índice adequado por nova migration.

### Operação

- Logs em JSON com `request_id` por requisição (aceita `X-Request-ID` do cliente ou gera um; devolve no header da resposta).
- `uv run poe api` sobe a API localmente.
- Serviço `api` no `docker-compose.yml` (imagem própria construída com uv), dependente do MySQL saudável, porta publicada só em `127.0.0.1`. As migrations continuam via `uv run poe migrate`.
- README ganha a seção da API.

### Testes

- **Concorrência:** dezenas de threads transferindo a partir da mesma conta (e entre um conjunto pequeno de contas em sentidos cruzados, para provocar deadlock); ao fim, nenhum saldo de cliente negativo, total de dinheiro conservado, `check_ledger` sem violações, e o número de `posted` coerente com o saldo inicial.
- **Propriedade (Hypothesis):** sequências aleatórias de transferências pela camada de serviço preservam os invariantes do ledger.
- **Idempotência:** repetição com mesmo pedido, pedido diferente (`409`), duas requisições simultâneas com a mesma chave (uma única transferência gravada), chave expirada.
- **API:** contratos de cada endpoint e de cada linha da tabela de respostas, incluindo paginação por keyset sem duplicar nem pular itens.
- **Retry:** como a ordem de travas evita deadlock entre transferências, o retry é testado no próprio wrapper: duas conexões cruas travam linhas em ordem inversa e provocam um 1213 real, e o teste mostra o wrapper repetindo a transação até ter sucesso (e desistindo com o erro após o limite). Nenhum gancho de teste entra no código de produção. Separadamente, o teste de concorrência com sentidos cruzados mostra que a ordenação de travas mantém o sistema correto.

## Deixado para quem implementa

- Formato exato dos corpos de resposta, do cursor opaco e dos parâmetros de filtro.
- Estrutura de módulos (ex.: `nexus.api`, `nexus.transfers`), formatter de log, tamanho do pool.
- Valores de backoff e jitter, limite máximo de `amount_cents`.
- Número de threads e de iterações nos testes, desde que a disputa seja real e o teste seja estável na CI.
