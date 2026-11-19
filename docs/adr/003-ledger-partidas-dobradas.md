# ADR-003 — Ledger de partidas dobradas, saldo materializado e transferências imutáveis

**Status:** aceito · **Data:** 2026-11-19

## Contexto
Só atualizar `accounts.balance` não deixa trilha auditável nem permite provar que o dinheiro foi conservado. A sincronização incremental com o BigQuery (Fase 5) também precisa de uma marca d'água simples.

## Decisão
- Cada transferência `posted` gera duas `ledger_entries` (débito negativo, crédito positivo) que somam zero. Uma conta `system` origina os depósitos e é a única que pode ter saldo negativo (`CHECK`).
- `accounts.balance_cents` é materializado para leituras rápidas e conferido contra a soma das partidas (`nexus.db.invariants.check_ledger`).
- **Sem estado `pending`:** a transferência é inserida já como `posted` ou `rejected`, na mesma transação das partidas. `transfers` e `ledger_entries` nunca sofrem `UPDATE`, então o `id` serve de marca d'água.
- Transferências rejeitadas são gravadas com `rejection_reason`, porque tentativas sem saldo também são um sinal de risco.

## Consequências
- Os invariantes ficam verificáveis por SQL e testáveis por propriedade.
- O saldo materializado exige travar as contas na transferência (Fase 2, `SELECT ... FOR UPDATE`).
- Um estorno é uma nova transferência no sentido inverso, nunca a edição da original.
