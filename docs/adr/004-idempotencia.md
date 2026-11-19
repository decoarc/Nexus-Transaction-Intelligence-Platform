# ADR-004 — Idempotência por tabela dedicada e hash do pedido

**Status:** aceito · **Data:** 2026-11-19

## Contexto
Um cliente que não recebe a resposta de um `POST /transfers` (timeout, queda de rede) precisa poder repetir o pedido sem transferir duas vezes. A repetição pode chegar enquanto o primeiro pedido ainda está em andamento.

## Decisão
- `POST /transfers` exige o header `Idempotency-Key` (1 a 128 caracteres ASCII imprimíveis, sem espaço); sem ele, `400`.
- A chave é gravada em `idempotency_keys` **na mesma transação** da transferência e **como primeira escrita**, antes de travar as contas. A linha guarda o SHA-256 do pedido em JSON canônico, o status e o corpo da resposta e o id da transferência.
- Mesma chave e mesmo pedido: devolve a resposta original (status e corpo), com o header `Idempotent-Replayed: true`, sem gravar nada. Mesma chave e pedido diferente: `409`.
- Requisições simultâneas com a mesma chave: a segunda bloqueia no índice único até a primeira terminar. Se a primeira confirmou, a segunda recebe o erro de chave duplicada (1062), lê a linha e devolve a resposta gravada (ou `409`). Se a primeira desfez, a segunda segue normalmente.
- Só são armazenadas respostas que gravaram uma transferência (`201` efetivada e `422` rejeitada por regra de negócio). Erros que não gravam nada (`404`, validação, `409`) desfazem a transação, inclusive a chave.
- A coluna `idem_key` usa `CHARACTER SET ascii COLLATE ascii_bin`: a comparação é exata. Com a collation padrão do banco (`utf8mb4_0900_ai_ci`), `abc` e `ABC` seriam a mesma chave, e o cliente de uma receberia a resposta da outra.
- Validade de 24 h. Uma chave expirada pode ser reutilizada: a linha expirada é apagada dentro da transação, logo antes do `INSERT`. A limpeza periódica das chaves expiradas fica para a fila de jobs (Fase 5).

## Alternativas consideradas
- **Cache externo (Redis):** fora do escopo da spec e não é atômico com a transferência. Uma queda entre gravar a transferência e gravar a chave produziria duplicidade.
- **Chave única na própria `transfers`:** misturaria uma preocupação de protocolo HTTP no ledger e não guardaria a resposta de rejeições de forma uniforme.

## Consequências
- Atomicidade: ou a transferência e a chave existem juntas, ou nenhuma das duas existe.
- A chave vira um ponto de serialização por cliente: repetições simultâneas esperam em vez de correr em paralelo, o que é o comportamento desejado.
- Provas: `tests/integration/test_idempotency.py` e `test_transfer_service.py` (10 requisições simultâneas com a mesma chave geram uma única transferência).
