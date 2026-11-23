# ADR-005 — Particionamento × foreign keys: manter as FKs, sem partição

**Status:** aceito · **Data:** 2026-11-21

## Contexto
`transfers` e `ledger_entries` são as tabelas que crescem com o volume. Particioná-las por data (`PARTITION BY RANGE COLUMNS(created_at)`) é a resposta clássica a tabelas grandes: as consultas limitadas a um período leem só as partições do período, e descartar um mês vira um `DROP PARTITION`. Só que, no InnoDB, uma tabela particionada não tem foreign keys nem pode ser alvo de uma, e toda chave única precisa conter a coluna de partição (spec §5.5).

A decisão foi tomada com base no benchmark [`bench-partition.md`](../results/bench-partition.md), que compara três versões da mesma tabela. São elas:
- `transfers`, com as FKs;
- uma cópia sem FK e sem partição (`flat`);
- uma cópia particionada por mês (`part`).

A tabela mostra as medianas em dois perfis, ambos com buffer pool de 4 GiB. O `medium` tem 1,06M de transferências em 3 meses. O `large` tem 10,4M em 6 meses.

| Operação | `transfers` (FKs) medium / large | `flat` medium / large | `part` medium / large |
| --- | --- | --- | --- |
| Soma do volume `posted` de um mês | 160,8 ms / 1 596 ms | 162,3 ms / 1 500 ms | **71,4 ms / 346 ms** (poda para um mês) |
| Últimas 50 da conta (sem filtro de data) | 1,7 / 1,9 ms | 2,0 / 2,0 ms | 1,2 / 1,3 ms (lê todas as partições) |
| Conta em janela de 7 dias | 1,1 / 1,2 ms | 1,1 / 1,6 ms | 1,1 / 1,5 ms |
| Busca por `public_id` | 0,6 / 0,8 ms | 0,6 / 0,8 ms | 0,6 / 0,9 ms (lê todas as partições) |
| Inserir 100 000 (executemany, lotes de 5 000) | 3 147 / 3 294 ms | 2 659 / 2 849 ms | 2 962 / 3 484 ms |
| Descartar o mês mais antigo (406 mil / 2,1M de linhas) | — | 7,95 s / 67,0 s (`DELETE` em lotes) | **28 / 31 ms** (`DROP PARTITION`) |

## Decisão
**Manter `transfers` e `ledger_entries` sem partição, com as foreign keys e os índices compostos atuais.**

- **O ganho de partição aparece onde o sistema não precisa dele.**
  - A partição só vence em dois casos. O primeiro é a agregação de um mês inteiro, 2,3x mais rápida em 1M e 4,6x em 10M. O segundo é o descarte de um mês, que fica em ~30 ms enquanto o `DELETE` vai de 8 s a 67 s. As duas vantagens crescem com o volume.
  - O ledger é append-only e auditável (ADR-003). Transferências nunca são apagadas, então o descarte por mês não tem uso.
  - Agregações de período inteiro são trabalho da camada analítica (BigQuery, ADR-001), não do caminho transacional.
- **Nas consultas do caminho transacional, a partição empata, nos dois volumes.** Extrato, transferências da conta, janela das regras de risco e busca por `public_id` são todas servidas por índice. Nelas, a diferença fica abaixo de 1 ms, inclusive nas que leem as 7 partições do `large`.
- **O que a partição custaria:**
  - As FKs `ledger_entries.transfer_id → transfers.id` e `idempotency_keys.transfer_id → transfers.id` deixariam de existir. Também sairiam as FKs de `transfers` para `accounts`. A integridade que hoje o banco garante passaria a depender do código.
  - A PK viraria `(id, created_at)`, e `UNIQUE (public_id)` viraria `UNIQUE (public_id, created_at)`. O UUID público, que a API usa para identificar transferências, perderia a garantia de unicidade global.
- **As FKs custam pouco na escrita.** `transfers` com FKs insere 31,8 mil linhas/s em 1M e 30,4 mil em 10M, contra 37,6 e 35,1 mil da cópia sem FK (~14–16% a menos). Em 10M, a cópia particionada insere menos que a tabela com FKs (28,7 mil linhas/s), ou seja, trocar FK por partição não ganha escrita. A carga de 1M leva 49 s por `LOAD DATA` com as checagens ligadas, e a de 10M leva 13 min ([`bench-load.md`](../results/bench-load.md)), e a vazão da API é limitada pelas travas de conta, não pelas FKs ([`bench-concurrency.md`](../results/bench-concurrency.md)).
- **`ledger_entries` nem é particionável por data sem desnormalizar.** `ledger_entries.created_at` é o instante da gravação da partida, não a data da transferência. Nos dados carregados, todas as partidas têm a data da carga. Particionar o ledger pela data da transferência exigiria copiar essa data para cada partida.

## Consequências
- O banco continua garantindo a integridade referencial do ledger e a unicidade global de `public_id`.
- A soma de um mês inteiro no MySQL custa ~160 ms em 1M de transferências e ~1,6 s em 10M, crescendo com a tabela. Um índice de cobertura `(status, created_at, amount_cents)` provavelmente reduziria esse custo sem partição, mas **não foi medido**. Relatórios de período inteiro devem ir para o BigQuery (Fase 5).
- **Quando revisitar:**
  - surgir uma política de retenção que apague transferências antigas (o caso em que `DROP PARTITION` vence por duas ordens de grandeza);
  - consultas por período sem índice seletivo virarem parte do caminho transacional.

  Nesse caso, a migração seria do schema inteiro: PKs compostas, FKs trocadas por checagens no código e `public_id` com unicidade garantida pela aplicação. Esse trabalho fica para depois, não para esta fase.

## Alternativas consideradas
- **Particionar `transfers` por mês:** vence nos dois cenários que o sistema não usa e custa as FKs e a unicidade global de `public_id`. Rejeitada pelos números acima.
- **Particionar `transfers` e `ledger_entries` com a data desnormalizada no ledger:** soma ao custo anterior uma coluna redundante em ~2 partidas por transferência e a obrigação de mantê-la coerente.
- **Particionar por `HASH(id)` ou `KEY`:** não ajuda nenhuma consulta por período nem o descarte por mês, e tem o mesmo custo de FKs.
- **Arquivar meses antigos em outra tabela ou no BigQuery:** é a resposta para retenção se ela surgir, e funciona sem particionar a tabela quente.
