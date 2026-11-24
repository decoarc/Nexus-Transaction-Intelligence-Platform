# ADR-003 — Ledger de partidas dobradas, saldo materializado, transferências imutáveis e isolamento

**Status:** aceito · **Data:** 2026-11-19

## Contexto
Só atualizar `accounts.balance` não deixa trilha auditável nem permite provar que o dinheiro foi conservado. A sincronização incremental com o BigQuery (Fase 5) também precisa de uma marca d'água simples.

## Decisão
- Cada transferência `posted` gera duas `ledger_entries` (débito negativo, crédito positivo) que somam zero. Uma conta `system` origina os depósitos e é a única que pode ter saldo negativo (`CHECK`).
- `accounts.balance_cents` é materializado para leituras rápidas e conferido contra a soma das partidas (`nexus.db.invariants.check_ledger`).
- **Sem estado `pending`:** a transferência é inserida já como `posted` ou `rejected`, na mesma transação das partidas. `transfers` e `ledger_entries` nunca sofrem `UPDATE`, então o `id` serve de base para a marca d'água (ver ressalva abaixo).
- Transferências rejeitadas são gravadas com `rejection_reason`, porque tentativas sem saldo também são um sinal de risco.

### Isolamento e travas (Fase 2)
- A transação de transferência roda em **`READ COMMITTED`** e trava as duas contas com `SELECT ... FOR UPDATE` **em ordem crescente de id**. Quem decide o saldo é a leitura travada, então o nível de isolamento não precisa impedir anomalias de leitura: as travas explícitas já serializam quem mexe na mesma conta.
- Por que não `REPEATABLE READ` (padrão do InnoDB): ele adiciona *gap locks* e *next-key locks* em buscas por faixa, que aumentam a chance de bloqueio e deadlock sem proteger nada que as travas de linha já não protejam aqui.
- Por que não `SERIALIZABLE`: transforma toda leitura em leitura compartilhada travada, aumentando a disputa sem ganho de correção para este fluxo.
- A ordem crescente de id evita deadlock entre duas transferências opostas (A→B e B→A). Deadlocks e *lock wait timeouts* que ainda ocorrerem (erros 1213 e 1205) fazem a transação inteira ser repetida até 3 vezes, com backoff exponencial e jitter (`nexus.db.retry.run_transaction`); esgotadas as tentativas, a API responde `503`.
- Provas: `tests/integration/test_transfer_concurrency.py` (50 transferências simultâneas da mesma conta: exatamente as que cabem no saldo são efetivadas; sem o `FOR UPDATE` o teste falha) e `tests/integration/test_retry.py` (deadlock real absorvido pelo retry).

## Consequências
- Os invariantes ficam verificáveis por SQL e testáveis por propriedade.
- O saldo materializado exige travar as contas na transferência (Fase 2, `SELECT ... FOR UPDATE`).
- **Custo medido das travas** ([`bench-concurrency.md`](../results/bench-concurrency.md), perfis `medium` e `large`, 1M e 10M de transferências):
  - Com contas espalhadas, a vazão sobe de ~50 transferências/s (1 thread) para ~229/s em 1M e ~215/s em 10M (16 threads), e para de crescer a partir daí.
  - Com as 10 contas de maior saldo disputadas, satura em ~147–149/s, e o p95 da latência chega a 478 ms em 1M e 515 ms em 10M com 32 threads.
  - Em nenhum cenário houve deadlock nem lock wait timeout (0 retries por 100 tentativas), o que é coerente com a trava em ordem crescente de id.
  - O benchmark não compara com `REPEATABLE READ`. O argumento sobre *gap locks* acima continua qualitativo.
- Um estorno é uma nova transferência no sentido inverso, nunca a edição da original.
- **Ressalva para a marca d'água (Fase 5):** com escritas concorrentes, ids autoincrementais são reservados no `INSERT` e confirmados no `COMMIT`, que pode acontecer fora de ordem. Uma sincronização que lê `id > marca` pode pular uma linha confirmada depois de outra com id maior. A Fase 5 deve usar uma margem de atraso (reler uma janela abaixo da marca, com `MERGE` idempotente no destino). Resolvido no [ADR-007](007-sync-incremental-por-marca-dagua.md): a margem é medida em tempo, sobre o `NOW(6)` do MySQL, com um instantâneo pendente.
