# ADR-007 — Sincronização incremental por marca d'água em vez de CDC

**Status:** aceito · **Data:** 2026-11-23

## Contexto
A camada analítica (BigQuery) é uma cópia derivada do MySQL, que continua sendo a única fonte da verdade (ADR-001). Ela precisa ser atualizada de forma incremental e poder ser reexecutada, inclusive depois de uma falha no meio, sem duplicar nem perder linhas. O ADR-003 deixou uma ressalva: ids autoincrementais são reservados no `INSERT` e ficam visíveis no `COMMIT`, que pode chegar fora de ordem, então ler `id > marca` pode pular uma linha confirmada depois de outra com id maior. O mesmo vale para `updated_at`, que o MySQL preenche quando o statement roda, não quando a transação confirma.

O volume é o de um projeto de portfólio, e a latência baixa não é objetivo. As tabelas sincronizadas são as do grafo da Fase 6 (`customers`, `accounts`, `devices`, `customer_identifiers`, `account_devices`, `transfers`, `ledger_entries`) mais `risk_alerts`; o catálogo está em `src/nexus/sync/catalog.py`.

## Decisão

### Marca d'água por tabela
- **Append-only** (`transfers`, `ledger_entries`, `devices`, `customer_identifiers`): marca por `id`. O projeto nunca faz `UPDATE` nelas.
- **Mutáveis** (`customers`, `accounts`, `risk_alerts`, `account_devices`): marca pela tupla `(updated_at, id)`, ou `(updated_at, account_id, device_id)` em `account_devices`, que tem PK composta. A leitura é por keyset de tupla (`tupla > marca`), então um empate de `updated_at` na fronteira de um lote não perde nem repete linhas.
- A marca vive em `sync_state` (`watermark_updated_at`, `watermark_id`, `watermark_id2`), junto do instantâneo pendente (`pending_max_id`, `pending_at`), de `last_run_at` e de `rows_synced` (`src/nexus/sync/state.py`).

### Margem de atraso sobre o `NOW(6)` do MySQL
A premissa é que **nenhuma transação que grava essas tabelas dura mais que a margem** (padrão de 5 minutos, `--lag`). A transferência é uma transação de milissegundos que repete até 3 vezes em deadlock ou lock wait timeout (ADR-003); mesmo com o `innodb_lock_wait_timeout` padrão de 50 s, as 4 tentativas somam ~3,3 min no pior caso.

A margem é medida em instantes do próprio MySQL (`SELECT NOW(6)`), nunca no relógio da aplicação (`_run`, `_append_plan` e `_mutable_plan` em `src/nexus/sync/pipeline.py`):
- **Append-only:** cada execução lê e faz `MERGE` de tudo o que está visível acima da marca (`extract` com `until_id` igual ao `MAX(id)` visível). Ela registra um *instantâneo pendente* `(max_id visível, NOW(6))`, com o `NOW(6)` lido depois do `MAX(id)`. A marca só avança até o `max_id` de um instantâneo com pelo menos a margem de idade (o "maduro"). Todo id ≤ `max_id` foi alocado antes do instantâneo; pela premissa, a transação dele já confirmou quando a margem passou. Um instantâneo ainda não maduro é mantido, nunca trocado por um mais novo, senão ele nunca amadureceria. As linhas entre a marca e o máximo visível são relidas na execução seguinte e o `MERGE` absorve a repetição: é a "janela abaixo da marca" do ADR-003, medida em tempo e não em ids.
- **Mutáveis:** a leitura é `updated_at <= NOW(6) − margem`, e a marca avança até a última linha lida. Como `updated_at` é preenchido pelo MySQL (`ON UPDATE CURRENT_TIMESTAMP(6)`), vale o mesmo raciocínio.

**Por que o `created_at` de `transfers` não serve de relógio.** Ele vem do relógio da aplicação (`src/nexus/transfers/service.py`), lido no início de cada tentativa e **antes** das travas das contas. Ele não cresce junto com o `id`: uma transação que leu o relógio antes pode esperar uma trava e receber um id maior. Uma regra `created_at <= agora − margem` pularia linhas.

**O que quebra a premissa:** uma transação longa que grave nessas tabelas (um lote manual aberto por mais que a margem, por exemplo). Se ela confirmar depois de a marca passar do id dela, a linha é pulada em silêncio. As cargas do gerador terminam antes de qualquer sincronização, e nada no código atual abre transações assim. Não há detecção: a defesa é a margem ser maior que a transação mais longa.

`--lag 0` só é aceito com `--quiet-db`, a confirmação explícita de que não há escrita em andamento (`UnsafeLagError`). É o modo usado antes do `verify`.

### `MERGE` idempotente e marca só depois do sucesso
Cada execução (`sync_table`, em `src/nexus/sync/pipeline.py`):
1. extrai em lotes (100 000 linhas por padrão) para arquivos Parquet temporários, com schema explícito;
2. faz load jobs, que não são cobrados, para **uma** tabela de staging da execução, de nome único (`_staging_<tabela>_<run_id>`) e com expiração de 1 dia (`src/nexus/sync/bigquery.py`);
3. executa **um** `MERGE` da staging no destino, pela chave da tabela (`merge_sql`, em `src/nexus/sync/warehouse.py`): `WHEN NOT MATCHED THEN INSERT ROW`, e nas mutáveis também `WHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE`. A staging é deduplicada por `QUALIFY ROW_NUMBER()`, ficando a versão de maior `updated_at`;
4. **só depois do `MERGE`** grava a nova marca em `sync_state` e apaga a staging.

Uma falha em qualquer ponto antes do passo 4 deixa a marca onde estava, e a execução seguinte relê o mesmo intervalo. Se o processo morrer entre o `MERGE` e a gravação da marca, o `MERGE` repetido não duplica nada. Uma staging órfã não atrapalha (o nome é único) e expira sozinha. Se a staging não puder ser apagada depois do sucesso, isso só gera um aviso (`sync_drop_staging_failed`).

Sem linhas novas, a execução não cria staging, não roda `MERGE` nem load job, atualiza `last_run_at` e devolve 0 linhas.

### Trava por tabela
Cada execução segura `GET_LOCK('nexus_sync:<tabela>', 0)` numa conexão dedicada durante toda a execução. Sem a trava, a execução levanta `SyncBusyError`: o comando pula a tabela e informa, e o job volta para a fila com backoff como erro transitório. Isso impede que duas execuções da mesma tabela avancem a marca ao mesmo tempo.

**Por que aqui `GET_LOCK` serve, ao contrário do ADR-006.** Lá ele foi descartado para jobs porque a trava de sessão não marca o estado do job na tabela: um worker que perde a conexão solta a trava sem registro. Aqui a trava protege um recurso (a marca de uma tabela), não o estado de um job. Se a conexão cair, a trava some e a próxima execução refaz o trabalho, e o `MERGE` torna isso inofensivo.

### O job `sync` e o teto de linhas
O job `sync` tem payload `{"table": "<nome>"}`, um por tabela (`_sync`, em `src/nexus/jobs/handlers.py`). Tabela desconhecida é erro permanente. Como a fila recupera como órfão um job `running` há mais de 10 minutos e nada renova a posse (ADR-006), uma carga grande pela fila seria recuperada no meio e terminaria `dead`. Por isso o job processa **no máximo 200 000 linhas** (`SYNC_JOB_MAX_ROWS`).

Se sobrarem linhas, `sync_table` devolve `SyncResult.resume_at`, e o job se reenfileira com `run_after = resume_at`:
- o `now` da execução, quando a marca avançou: pode seguir já;
- `pending.at + margem`, quando a marca não pôde avançar porque nenhum instantâneo estava maduro (append-only): voltar antes disso só releria e refaria o `MERGE` das mesmas linhas.

Sem isso, a fila giraria em laço apertado refazendo o `MERGE` das mesmas linhas. `resume_at` está no relógio do MySQL. A carga inicial completa pode ir direto por `nexus sync run`, que não tem teto.

### Destino com linhas e sem marca
`nexus seed --reset` trunca o `sync_state` e recomeça os ids em 1. Sem defesa, o `MERGE` das append-only acharia os ids antigos e não faria nada, deixando no destino o conteúdo do dataset anterior. Por isso, quando a tabela não tem linha em `sync_state` e o destino não está vazio (`Warehouse.is_empty`, pelo `num_rows` do metadado, sem consulta), a execução levanta `SyncTargetNotEmptyError` antes de extrair: o comando sai com erro e o job falha como erro permanente. `nexus sync init --recreate` apaga e recria as tabelas de destino e apaga a marca delas. Antes da primeira carga, a execução grava a linha da tabela com a marca zerada (`claim_state`), para que um processo morto entre o `MERGE` e a marca não deixe a tabela recusada na execução seguinte.

### Exclusões não são propagadas
Nenhuma tabela sincronizada sofre `DELETE` no MySQL, então o destino nunca precisa remover linhas. Uma exclusão feita no MySQL continuaria existindo no BigQuery. Se isso mudar, faltariam: marcação de exclusão (`deleted_at`) nas tabelas de origem e uma etapa de `DELETE` no `MERGE`, ou CDC.

### `verify` só com o banco parado
`nexus sync verify` compara, por tabela, a contagem e três somas (`src/nexus/sync/verify.py`): dos ids, das colunas monetárias (`amount_cents`, `balance_cents`) e de um termo de conteúdo (`SyncTable.content`, em `src/nexus/sync/catalog.py`). Nas mutáveis, o conteúdo é o `updated_at` em microssegundos desde a época, para pegar uma atualização perdida e não só linhas faltando ou repetidas. Nas append-only, é o `created_at` em microssegundos mais as FKs (`customer_id`; `source_account_id` e `destination_account_id`; `transfer_id` e `account_id`), para pegar um destino com o conteúdo de outro dataset sob os mesmos ids. As duas pontas usam a mesma aritmética inteira, sem funções de hash que diferem entre os bancos. As somas são embrulhadas em `IFNULL`, e no BigQuery são calculadas como `BIGNUMERIC`, porque a soma de microssegundos estoura `INT64` (`checksum_sql`, em `src/nexus/sync/warehouse.py`). A comparação vai só até a marca d'água.

Ele só é correto com o banco parado. Numa mutável, uma linha atualizada depois da última sincronização sempre diverge (`accounts` muda a cada transferência), e um `verify` correto sob tráfego exigiria comparar chave a chave. O procedimento é: parar as escritas, rodar `nexus sync run --lag 0 --quiet-db` e rodar `nexus sync verify`. Ele sai com código 1 se houver divergência. Para uma tabela com marca zero mas com linhas no MySQL, informa `nunca sincronizada` (ou `marca ainda não avançou (instantâneo pendente)`, se uma rodada com margem já copiou as linhas) e também sai com 1, em vez de comparar dois conjuntos vazios e dar `ok` (`sync_verify`, em `src/nexus/cli.py`).

## Consequências
- Nenhuma infraestrutura além do BigQuery: o pipeline roda pelo comando ou pela fila já existente, e o MySQL não precisa de binlog em formato `ROW`.
- **Reexecução segura.** A releitura causada por margem, falha ou instantâneo pendente é absorvida pelo `MERGE`, e o `verify` consegue acusar falha (linha removida do destino, duplicada, atualização que não chegou e conteúdo de append-only diferente sob a mesma chave).
- **Re-seed é barrado, não corrigido.** Depois de `nexus seed --reset`, o sync recusa um destino com linhas e sem marca; é preciso rodar `nexus sync init --recreate` antes da nova carga.
- **Custo do `MERGE`.** A cláusula `ON` não tem predicado de partição, então cada `MERGE` varre o destino inteiro, mesmo em `transfers` e `ledger_entries`, que são particionadas por `DATE(created_at)`. O custo fica limitado por `maximum_bytes_billed` (padrão 10 GB, `NEXUS_BQ_MAX_BYTES_BILLED`) em toda consulta, e o quanto ele custa de fato é medido em [`sync.md`](../results/sync.md), produzido numa etapa posterior. Os bytes processados e cobrados de cada `MERGE` ficam no log.
- **Deriva de schema não é detectada.** `ensure_tables` usa `create_table(exists_ok=True)`, que mantém como está uma tabela de destino que já existe. Se o schema do MySQL mudar, ou a tabela de destino for alterada à mão, nada acusa a diferença: o load ou o `MERGE` falha, ou carrega colunas erradas. Hoje a correção é recriar a tabela de destino e ressincronizar.
- **Latência.** Os dados no BigQuery ficam atrás do MySQL por pelo menos a margem (5 min), e por mais que isso até a próxima execução.
- A premissa da duração das transações é uma garantia por convenção, sem detecção. Uma transação longa pode perder uma linha em silêncio, e só o `verify` (com o banco parado) acusa a diferença.
- **Jobs `sync` podem terminar `dead` com a trava ocupada.** `SyncBusyError` consome tentativas com backoff (5 tentativas, ~75 s no total), então uma execução manual longa da mesma tabela segurando a trava (`nexus sync run` numa tabela grande) pode esgotar as tentativas do job. Nada se perde: basta rodar `nexus jobs enqueue sync` de novo.
- **A extração segura uma visão REPEATABLE READ** durante toda a leitura da tabela. É o que torna os lotes consistentes entre si, mas numa tabela grande isso pode durar minutos e atrasa o purge do InnoDB (o *history list length* cresce) no banco transacional.
- A imagem Docker da API leva `google-cloud-bigquery` e `pyarrow`, importados só pelo módulo de sync.
- Tempos e custos reais do pipeline ficam em [`sync.md`](../results/sync.md); este ADR não estima valores.

## Alternativas consideradas
- **CDC por binlog (Debezium, Datastream):** é a evolução natural. Propagaria exclusões, dispensaria a premissa da duração das transações e teria latência de segundos. Em troca, exige binlog em formato `ROW` e um conector ou serviço gerenciado para operar (e pagar), e fica fora do escopo da spec (§13). Se o projeto passar a precisar de exclusões ou de latência baixa, é o caminho.
- **Streaming inserts / Storage Write API:** é cobrado por volume, vai contra o nível gratuito, e a latência baixa não é objetivo.
- **Cloud Storage como etapa intermediária:** permitiria recarregar sem voltar ao MySQL e fica mais perto de produção, mas é mais um recurso para criar, dar permissão e pagar, sem ganho para o que o projeto demonstra.
- **Janela em ids (reler os últimos N ids abaixo da marca):** é o que o ADR-003 sugeria. N é um chute sem relação com a causa do problema, que é o tempo que uma transação leva para confirmar, e um id alocado por uma transação lenta pode ficar além de qualquer N. A margem em tempo, sobre o relógio do MySQL, ataca a causa.
- **Marca pelo `created_at` de `transfers`:** o relógio é o da aplicação, lido antes das travas, e não é monotônico com o `id` (ver acima).
