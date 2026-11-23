# ADR-006 — Fila de jobs em MySQL com `SKIP LOCKED` em vez de Celery/Redis

**Status:** aceito · **Data:** 2026-11-20

## Contexto
A detecção de risco e a limpeza das chaves de idempotência precisam rodar em segundo plano, em vários workers, sem que dois workers façam o mesmo trabalho e sem que a queda de um worker deixe trabalho preso. O volume é de dezenas a milhares de jobs por execução, não de milhões por segundo. O MySQL já é a fonte da verdade (ADR-001).

## Decisão
- A fila é a tabela `analysis_jobs` (`status`, `attempts`, `max_attempts`, `run_after`, `locked_by`, `locked_at`, `last_error`), com índice `(status, run_after, id)`.
- **Pegar um job** é uma transação curta em `READ COMMITTED`: `SELECT ... WHERE status = 'queued' AND run_after <= agora ORDER BY run_after, id LIMIT 1 FOR UPDATE SKIP LOCKED`, seguido de `UPDATE` para `running` com `locked_by`, `locked_at` e `attempts + 1`. `SKIP LOCKED` faz cada worker pular a linha que outro já travou, sem esperar por ela.
- **O job roda fora da transação.** A trava dura só o tempo do claim; segurar a transação durante a execução prenderia conexões e impediria a recuperação de órfãos.
- **Cerca na conclusão.** Sucesso e falha são gravados com `WHERE id = ? AND status = 'running' AND locked_by = ? AND locked_at = ?`. Se a linha não casa, o job foi recuperado como órfão enquanto rodava: o resultado é descartado e registrado (`job_lost`).
- **Falhas.** Erro permanente (tipo desconhecido, payload inválido) vai para `failed` sem nova tentativa. Outro erro volta para `queued` com `run_after = agora + min(5 s · 2^(n−1), 300 s) · (1 + até 25% de jitter)`, até `max_attempts` (padrão 5); depois, `dead`. `attempts` conta ao pegar o job, então um job que derruba o worker também esgota as tentativas.
- **Órfãos.** A cada volta, o worker devolve para a fila (ou `dead`) os jobs `running` com `locked_at` mais antigo que `lock_timeout` (padrão 10 min), também com `SKIP LOCKED`.
- **Encerramento gracioso.** SIGTERM e SIGINT fazem o worker terminar o job atual, gravar o resultado e sair sem pegar outro.
- **Entrega pelo menos uma vez.** Um job roda duas vezes só se um worker vivo passar do `lock_timeout`. Por isso os handlers são idempotentes: a detecção grava alertas com chave única por regra, versão, conta e dia, e a limpeza só apaga o que já venceu.

## Consequências
- Nenhuma infraestrutura nova: a fila vive nos mesmos backups e na mesma transação do resto dos dados, e enfileirar pode ser atômico com outras escritas.
- **Polling.** Com a fila vazia, cada worker consulta a tabela a cada segundo. A consulta usa o índice `(status, run_after, id)`, mas o custo do polling **não foi medido** (os benchmarks da Fase 4 não cobrem a fila). Também não é instantâneo como um broker com push.
- **Sem heartbeat.** O `lock_timeout` precisa ser maior que o job mais longo. Os jobs de detecção (uma regra num dia) levam frações de segundo; um job longo exigiria renovar `locked_at` periodicamente.
- **Vazão.** Cada claim é uma transação e trava uma linha. Os benchmarks não medem a vazão da fila, então a estimativa de "milhares de jobs por minuto" é uma ordem de grandeza, não um número medido. A referência mais próxima são as transações curtas com trava de linha da API, que chegam a ~229/s com 16 threads ([`bench-concurrency.md`](../results/bench-concurrency.md)). Para filas de mensagens de alto volume, isso não basta.
- Jobs `succeeded` se acumulam; uma limpeza deles fica para depois.

## Alternativas consideradas
- **Celery + Redis/RabbitMQ:** mais um serviço para operar e monitorar, e o enfileiramento deixa de ser atômico com o banco. A spec exclui essa opção (§5), e o projeto quer mostrar o padrão no MySQL.
- **Kafka:** feito para fluxos de eventos de alto volume, desproporcional aqui.
- **`GET_LOCK()` por job:** travas nomeadas por sessão não marcam o estado do job na tabela. Um worker que perde a conexão solta a trava sem registro, e o claim fica em duas etapas.
- **Segurar `FOR UPDATE` durante toda a execução:** simplifica a cerca, mas prende uma conexão por job e transforma qualquer job lento em lock wait para quem recupera órfãos.
