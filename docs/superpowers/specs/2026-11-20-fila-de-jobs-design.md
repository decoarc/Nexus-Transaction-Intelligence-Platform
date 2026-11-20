# Fila de jobs em MySQL com `SKIP LOCKED` (design)

**Data:** 2026-11-20 · **Spec:** [`spec.md`](../../../spec.md) §6 Módulo D, §7, §8, §12 (ADR-006) · **Base:** `main` com as Fases 1–3 (merge `4116eb7`)

## Intenção

Portfólio para vaga de MySQL + Python. Esta etapa mostra que uma fila de trabalho confiável cabe no próprio MySQL, sem Redis, Celery nem Kafka (spec §5): vários workers disputam a mesma tabela com `SELECT ... FOR UPDATE SKIP LOCKED`, nenhum job é processado por dois workers ao mesmo tempo, falhas são repetidas com espera crescente e um worker que morre não deixa trabalho preso. As regras de risco da Fase 3 passam a rodar como jobs, divididas em fatias que vários workers processam em paralelo.

Fica numa etapa própria entre a Fase 3 e a Fase 4 (decisão da Fase 3, abordagem A), para que o "projeto apresentável" da Fase 4 já tenha a fila.

## Objetivos

- Worker Python que busca jobs com `SELECT ... FOR UPDATE SKIP LOCKED` (spec §6 D).
- Vários workers em paralelo sem processamento duplicado, provado por teste contra MySQL real (spec §8).
- Novas tentativas com backoff, `max_attempts` e estado `dead`.
- Encerramento gracioso (SIGTERM/SIGINT) e recuperação de jobs órfãos por timeout de lock.
- Logs JSON com `job_id` (spec §7).
- Dois tipos de job: detecção de risco (regra × dia, ou regra × período para as de compartilhamento) e limpeza das chaves de idempotência vencidas (pendência da Fase 2).
- ADR-006: fila em MySQL em vez de Celery/Redis.

## Não objetivos

- Agendador periódico (o worker não cria jobs sozinho) e criação de jobs pela API — abordagens B e C, descartadas.
- Pipeline incremental para o BigQuery (Fase 5); o tipo de job dela entra depois, no mesmo mecanismo.
- Benchmarks de vazão da fila (Fase 4).
- Interface para reprocessar jobs `dead` além de um comando simples (fora do escopo; ver "Deixado para depois").

## Anti-objetivos

- Processamento duplicado silencioso: se um job puder rodar duas vezes (worker considerado morto que na verdade estava lento), isso precisa estar explícito no design e os handlers precisam ser idempotentes — não escondido.
- Segurar a transação (e a trava da linha) durante a execução do job: isso bloquearia a recuperação de órfãos e prenderia conexões. A trava dura só o tempo de marcar o job como `running`.
- Um job que falha para sempre girando na fila indefinidamente.

## Restrições

- Tudo das fases anteriores: Python 3.12, SQLAlchemy 2.0 Core síncrono (ADR-008), PyMySQL, MySQL 8.4, mypy strict, Ruff, testes de integração com Testcontainers, verificação sem `rtk`, toda verificação nova vista falhando uma vez.
- Tabela existente `analysis_jobs` (Fase 1): `id`, `job_type VARCHAR(48)`, `payload JSON`, `status` ∈ {`queued`, `running`, `succeeded`, `failed`, `dead`} (CHECK), `attempts`, `max_attempts` (padrão 5), `run_after`, `locked_by VARCHAR(64)`, `locked_at`, `last_error TEXT`, `created_at`, `updated_at`; índices `(status, run_after, id)` e `(updated_at, id)`. Mudança de schema só por migration Alembic com `alembic check` verde — este design não precisa de nenhuma.
- Datas em UTC sem fuso (`DATETIME(6)`), como no resto do projeto.
- Reusar `run_transaction` (retry de 1213/1205) e `JsonFormatter`.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **A. Lote sob demanda** — `nexus jobs enqueue detect --from --to` cria um job por regra × dia; `nexus worker` consome | Simples, testável, mostra bem vários workers dividindo o trabalho | **Escolhida** pelo usuário |
| B. A + agendador periódico no worker | Mais próximo de produção, mas exige marca d'água e evitar agendamento duplicado entre workers | Descartada |
| C. A API cria o job a cada transferência | Acopla a API à fila e gera milhares de jobs minúsculos | Descartada |

## Decisões

### Ciclo de vida de um job

```
            enqueue
               │
               ▼
 ┌────────► queued ──claim──► running ──ok──► succeeded
 │  backoff    ▲                │
 │             │                ├── erro transitório, attempts < max ──► queued (run_after = agora + backoff)
 │             │                ├── erro transitório, attempts = max ──► dead
 │             │                └── erro permanente ───────────────────► failed
 │             │
 └── órfão: running com locked_at vencido ──► queued (ou dead, se attempts = max)
```

- **`failed`** = erro permanente, sem nova tentativa: tipo de job desconhecido ou payload inválido (`InvalidJobError`). Repetir não mudaria nada.
- **`dead`** = esgotou `max_attempts` com erros transitórios (qualquer outra exceção).
- `attempts` é incrementado **ao pegar** o job, não ao falhar. Assim um worker que morre no meio também conta uma tentativa, e um job que derruba o worker toda vez acaba em `dead` em vez de girar para sempre.

### Pegar um job (claim)

Uma transação curta em `READ COMMITTED`, via `run_transaction`:

```sql
SELECT id, job_type, payload, attempts, max_attempts
  FROM analysis_jobs
 WHERE status = 'queued' AND run_after <= :now
 ORDER BY run_after, id
 LIMIT 1
 FOR UPDATE SKIP LOCKED;

UPDATE analysis_jobs
   SET status = 'running', locked_by = :worker, locked_at = :now, attempts = attempts + 1
 WHERE id = :id;
-- COMMIT
```

`SKIP LOCKED` faz cada worker pular as linhas que outro já travou, em vez de esperar por elas: dois workers nunca pegam o mesmo job e nenhum fica bloqueado. O índice `(status, run_after, id)` cobre o filtro e a ordem. Depois do commit a trava some; o job é executado **fora** dessa transação.

### Concluir o job (com cerca)

Sucesso e falha são gravados com uma condição de posse:

```sql
UPDATE analysis_jobs SET status = 'succeeded', locked_by = NULL, locked_at = NULL, last_error = NULL
 WHERE id = :id AND status = 'running' AND locked_by = :worker AND locked_at = :claimed_at;
```

Se `rowcount = 0`, o job foi recuperado como órfão e talvez já esteja com outro worker: o resultado é descartado e registrado em log (`job_lost`). `locked_at` entra na condição para distinguir duas posses sucessivas do mesmo worker.

**Garantia:** entrega *pelo menos uma vez*. Um job só roda duas vezes se um worker passar do timeout de lock ainda vivo; por isso os handlers são idempotentes (a detecção já é — chave única em `risk_alerts`, e fatias dão o mesmo resultado que o período inteiro; a limpeza de chaves vencidas também).

### Falhas e backoff

- Exceção do handler → `last_error` recebe o tipo e a mensagem (cortado em 2 000 caracteres).
- Se `attempts < max_attempts`: `status = 'queued'`, `run_after = agora + backoff(attempts)`.
- `backoff(n) = min(base · 2^(n−1), teto) · (1 + jitter)`, com `base = 5 s`, `teto = 300 s`, `jitter` uniforme em [0, 0,25]. Valores configuráveis no `Worker` (os testes usam relógio e aleatoriedade injetados).
- Se `attempts >= max_attempts`: `status = 'dead'`.
- Erros 1213/1205 dentro do handler são repetidos pelo `run_transaction` que a detecção passa a usar (ver "Ajustes na detecção da Fase 3"); se ainda assim escaparem, contam como erro transitório comum.

### Recuperação de órfãos

- Um job `running` com `locked_at < agora − lock_timeout` é considerado órfão (worker morto, máquina reiniciada).
- A cada volta do laço, antes de pegar trabalho, o worker recupera órfãos numa transação com `SELECT ... WHERE status = 'running' AND locked_at < :cutoff FOR UPDATE SKIP LOCKED` (até 100 por vez) e os devolve para `queued` com `run_after = agora`, ou `dead` se já tiverem `attempts >= max_attempts`. `last_error` registra `"órfão: worker <locked_by> não concluiu em <lock_timeout>"`.
- `lock_timeout` padrão: **10 minutos**, configurável. Precisa ser maior que a duração do job mais longo; um job de detecção (uma regra × um dia) leva frações de segundo no perfil `small`. Sem *heartbeat*: com jobs curtos ele não se paga — fica registrado como limite (ver ADR-006).

### O worker

- `Worker(engine, handlers, *, worker_id, clock, poll_interval=1.0, lock_timeout, backoff…)` com `run(*, until_empty=False)` e `stop()`.
- Laço: recupera órfãos → tenta pegar um job → se pegou, executa e conclui; se não, espera `poll_interval` (espera interrompível por `stop()`) — ou, com `until_empty`, termina quando não há job `queued` pronto nem `running`.
- `worker_id` = `"<hostname>:<pid>:<4 hex aleatórios>"`, cabe em 64 caracteres (cortado se preciso).
- **Encerramento gracioso:** SIGTERM e SIGINT chamam `stop()`. O worker termina o job em andamento, grava o resultado, não pega outro e sai com código 0. Um segundo sinal não muda nada: o job em andamento sempre termina (decisão minha, para manter simples; `stop_grace_period` do Compose é o limite externo).
- Um processo = um worker. Paralelismo = vários processos (`docker compose up --scale worker=3`) ou vários terminais. Os testes usam várias threads, cada uma com seu `Worker` e suas conexões.
- Logs JSON, um evento por mudança de estado (`job_claimed`, `job_succeeded`, `job_retry`, `job_dead`, `job_failed`, `job_lost`, `jobs_reclaimed`, `worker_stopping`), com `job_id`, `job_type`, `attempt` e `worker_id`. `job_id` vira um `ContextVar` ao lado de `request_id` no `JsonFormatter`, para que logs emitidos dentro do handler também o carreguem.

### Tipos de job

| `job_type` | Payload | O que faz |
| --- | --- | --- |
| `risk_detection` | `{"rule": "<code>", "from": "<ISO>", "to": "<ISO>"}` | `run_detection(engine, Period(from, to), codes=[rule])` |
| `purge_idempotency_keys` | `{}` | apaga `idempotency_keys` com `expires_at < agora`, em lotes de 1 000 (`DELETE ... ORDER BY id LIMIT 1000` até zerar), cada lote numa transação curta |

### Ajustes na detecção da Fase 3

A revisão do design mostrou que, como está, a detecção não roda em paralelo de verdade. Decisões minhas para corrigir isso, sem mudar o resultado (os testes de equivalência da Fase 3 continuam valendo):

- **`sync_catalog` sem travar no estado estável.** Hoje ele executa `UPDATE risk_rules SET is_active = ... WHERE code = ...` para as 5 regras dentro da transação da regra; o InnoDB segura essas linhas até o commit, e dois jobs de detecção ficam em fila um atrás do outro (ou estouram 1205). Passa a atualizar só as linhas cujo `is_active` está errado (`WHERE code = :code AND is_active <> (version = :version)`); em `READ COMMITTED` linhas que não casam não ficam travadas. `nexus jobs enqueue detect` sincroniza o catálogo uma vez antes de criar os jobs.
- **`run_detection` usa `run_transaction`** (uma transação por regra, `READ COMMITTED`, retry de 1213/1205) em vez de `engine.begin()`.
- **Granularidade por tipo de regra.** As regras de transferência (`high_frequency`, `destination_concentration`, `circular_transfer`) disparam dentro de `[from, to)` e ganham **um job por regra × dia**. As regras de compartilhamento (`shared_device`, `shared_identifier`) olham o estado acumulado até `to` e ignoram `from`: um job por dia recalcularia todo o histórico a cada dia (custo quadrático) e faria jobs simultâneos inserirem as mesmas chaves. Elas ganham **um job por regra para o período inteiro**. O conjunto fica numa constante `STATE_RULES` em `nexus.risk.detect`.
- Com isso, jobs simultâneos não disputam as mesmas chaves de `risk_alerts`: regras diferentes têm `rule_id` diferente e, nas regras de transferência, dias diferentes produzem `window_start` diferentes. Só um enqueue repetido do mesmo período causa disputa, e o retry absorve.

### Registro de handlers

- Registro `HANDLERS: dict[str, Handler]`, `Handler = Callable[[Engine, Mapping[str, object]], None]`. O payload é validado por um modelo pydantic por tipo; falha de validação → `InvalidJobError` → `failed`.
- Regra desconhecida no payload → `failed` (mesma validação que `run_detection` já faz, convertida em `InvalidJobError`).

### Comandos

- `nexus jobs enqueue detect [--from --to] [--rule CODE ...]` — período padrão = `data_period` (como `nexus detect`); cria **um job por regra de transferência × dia UTC** que intersecta `[from, to)`, recortado nas bordas (o primeiro e o último dia podem ser parciais), mais **um job por regra de compartilhamento** com o período inteiro. Insere tudo numa transação (insert em lote). Imprime quantos jobs criou.
- `nexus jobs enqueue purge-idempotency` — cria um job de limpeza.
- `nexus jobs status` — contagem por `status` e por `job_type`, e os últimos 5 `dead`/`failed` com `last_error`.
- `nexus worker [--until-empty] [--poll-interval S] [--lock-timeout S]` — roda um worker.
- Enfileirar duas vezes o mesmo período cria jobs repetidos; como a detecção é idempotente, o efeito é só trabalho extra. Sem deduplicação na fila (decisão minha: evita uma coluna nova e uma migration).
- Erros de entrada (data inválida, período invertido, regra desconhecida) → `erro: ...` e saída 1, como em `nexus detect`.

### Docker Compose

- Serviço `worker` com a mesma imagem da API, comando `nexus worker`, `stop_signal: SIGTERM`, `stop_grace_period: 30s`, sem porta exposta. Escala com `--scale worker=N`.

### Documentação

- ADR-006 "Fila em MySQL com `SKIP LOCKED` em vez de Celery/Redis": por que cabe aqui, a garantia *pelo menos uma vez*, a cerca na conclusão, e os limites (polling a cada segundo, sem heartbeat, vazão limitada por uma linha travada por claim).
- README, seção "Fila de jobs": ciclo de vida, comandos, exemplo com 3 workers.

## Testes

Contra MySQL real (Testcontainers):

- **Sem duplicação:** 4 workers em threads, 60 jobs de um handler de teste que grava `(job_id, worker_id)` numa tabela de teste com chave única em `job_id` dentro da própria execução; ao final, 60 linhas, 60 `succeeded`, e cada job executado exatamente uma vez. Visto falhando com uma versão sem `SKIP LOCKED`/`FOR UPDATE` (prova de que o teste pega o defeito).
- **SKIP LOCKED não bloqueia:** com um job travado por uma transação aberta, outro worker pega o próximo job imediatamente (sem esperar o `innodb_lock_wait_timeout`).
- **Backoff:** handler que falha → `queued`, `attempts = 1`, `run_after` = agora + 5 s (relógio e jitter fixos), `last_error` preenchido; não é pego antes de `run_after`.
- **Dead:** com `max_attempts = 3`, três falhas → `dead`.
- **Failed:** tipo desconhecido e payload inválido → `failed` na primeira tentativa.
- **Órfão:** job `running` com `locked_at` vencido volta para `queued` e é concluído por outro worker; com `attempts = max_attempts` vai para `dead`.
- **Cerca:** worker A pega, o job é recuperado e pego por B; A tenta concluir → nada muda, log `job_lost`; B conclui normalmente.
- **Encerramento gracioso:** `signal.raise_signal(SIGTERM)` durante um handler lento → o job termina `succeeded`, nenhum outro é pego, `run()` retorna.
- **Detecção via fila:** perfil `tiny` → `enqueue detect` + 3 workers `until_empty` → alertas idênticos aos de `run_detection` sobre o período inteiro (mesma comparação de conteúdo da Fase 3).
- **Catálogo sem trava:** uma transação aberta que chamou `sync_catalog` sem commit não bloqueia outra que chama `sync_catalog` (com `innodb_lock_wait_timeout = 1`, a segunda termina sem 1205). Visto falhando com o `sync_catalog` atual.
- **Enqueue:** número de jobs = regras de transferência × dias + regras de compartilhamento, bordas parciais corretas, período vazio cria 0 jobs, regra desconhecida → erro.
- **Limpeza:** apaga só chaves vencidas, em mais de um lote.
- **CLI:** `enqueue`, `status`, `worker --until-empty`, erros sem traceback.
- **Unitários:** `backoff`, `worker_id`, validação de payload, `job_id` no log.

## Deixado para quem constrói

- Nomes de módulos (proposta: `src/nexus/jobs/{queue,worker,handlers}.py`).
- Formato exato da saída de `nexus jobs status`.
- Como a espera interrompível é feita (`threading.Event.wait`).

## Deixado para depois

- Comando para reenfileirar jobs `dead`/`failed`.
- Agendador periódico (abordagem B) e marca d'água de detecção.
- Limpeza de jobs `succeeded` antigos.
