# Fase 5 — Pipeline incremental MySQL → BigQuery (design)

**Data:** 2026-11-23 · **Spec:** [`spec.md`](../../../spec.md) §4, §6 Módulo E (pipeline e controle de custos), §10 (ADR-007), §12 · **Base:** `main` com as Fases 1–4 e a fila de jobs (merge `896b8db`)

## Intenção

Este é um portfólio para vaga de MySQL + Python. A Fase 5 cria a camada analítica: uma cópia derivada dos dados do MySQL no BigQuery, atualizada de forma **incremental** e **reexecutável sem duplicar nada**. Ela é a base do Property Graph e do GQL da Fase 6, e também o lugar das agregações de período inteiro que o ADR-005 tirou do caminho transacional.

O MySQL continua sendo a única fonte da verdade (ADR-001). O que a fase quer demonstrar é a engenharia da sincronização:
- marca d'água;
- a correção para ids confirmados fora de ordem que o ADR-003 deixou pendente;
- `MERGE` idempotente;
- custo controlado e verificação por contagem e checksum.

O volume de dados não é o objetivo.

## Objetivos

- Comando `nexus sync`, que sincroniza as tabelas do grafo e dos alertas para um dataset do BigQuery, de forma incremental.
- Sincronização também como tipo de job da fila (`sync`), no mesmo mecanismo da Fase 3.
- Fluxo da spec: extração em lote → Parquet → **load job** (gratuito) para staging → `MERGE` no destino → `sync_state` atualizado **só depois do sucesso**.
- **Reexecutável sem duplicação:** rodar de novo, ou rodar depois de uma falha no meio, deixa o destino igual. Isso é verificado por contagem e checksum (spec §12).
- Marca d'água à prova de commits fora de ordem (ressalva do ADR-003).
- Custo controlado:
  - tabelas particionadas e clusterizadas;
  - `maximum_bytes_billed` em todas as consultas;
  - bytes processados registrados por execução;
  - alerta de orçamento no projeto.
- `nexus sync verify`, que compara MySQL e BigQuery tabela a tabela.
- Relatório versionado `docs/results/sync.md`, com uma sincronização do perfil `medium`: tempos, bytes processados, a reexecução sem duplicação e a verificação.
- **ADR-007:** sincronização incremental por marca d'água em vez de CDC.

## Não objetivos

- Property Graph, GQL e o benchmark 5 (Fase 6).
- CDC por binlog (Debezium, Datastream): fora do escopo da spec (§13). Fica registrado no ADR-007 como evolução.
- Propagar exclusões. Nenhuma tabela sincronizada sofre `DELETE` no MySQL. Se isso mudar, o ADR-007 registra o que faltaria.
- Agendador periódico. A sincronização roda pelo comando ou por um job enfileirado à mão, igual à detecção (o agendador já foi descartado no design da fila).
- Cloud Storage como etapa intermediária (abordagem B, descartada abaixo).
- Sincronizar `idempotency_keys`, `analysis_jobs`, `alert_evidence`, `risk_rules`, `ground_truth_*` e `sync_state`.

## Anti-objetivos

- **Duplicar ou perder linhas em silêncio.** A garantia vem do `MERGE` pela chave e da marca d'água avançando só depois do sucesso, e a verificação tem de conseguir mostrar uma falha.
- **Usar um projeto GCP que não seja o do Nexus.** O `gcloud` desta máquina tem como projeto ativo `dev-mapa-shared`, e também enxerga `sqa-mapa-shared`. O pipeline nunca usa o projeto padrão do `gcloud`: o projeto vem só de `NEXUS_BQ_PROJECT`, e sem essa variável o comando se recusa a rodar.
- **Exigir GCP para rodar o núcleo ou a CI.** `docker compose up`, `poe check` e a CI continuam funcionando sem credenciais (spec §4, princípio 2).
- **Gastar sem perceber.** Nenhuma consulta roda sem `maximum_bytes_billed`, e cada execução registra quanto processou.

## Restrições

- Tudo das fases anteriores:
  - Python 3.12, SQLAlchemy 2.0 Core síncrono (ADR-008), PyMySQL e MySQL 8.4;
  - mypy strict e Ruff;
  - testes de integração contra MySQL real (Testcontainers);
  - verificação sem `rtk`, e toda verificação nova vista falhando uma vez.
- **GCP:** um projeto novo, só do Nexus, com faturamento e alerta de orçamento. Quem cria o projeto e liga o faturamento é o usuário, porque isso exige a conta de cobrança dele. A operação dentro dele pode ser por `gcloud` e `bq`.
- Uso pensado para o nível gratuito: 1 TiB de consulta por mês e 10 GB de armazenamento. Load jobs a partir de arquivo local não são cobrados.
- `sync_state` já existe (Fase 1): `table_name` (PK), `watermark_updated_at`, `watermark_id`, `last_run_at` e `rows_synced`. Qualquer mudança no schema é por migration Alembic com `alembic check` verde.
- As datas no MySQL são `DATETIME(6)` em UTC, sem fuso.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **A. Parquet local → load job → staging → `MERGE`** | É o fluxo da spec, sem infraestrutura extra. Os arquivos são temporários. | **Escolhida** pelo usuário |
| B. A, com o Parquet passando por um bucket no Cloud Storage | Mais perto de produção, e permite recarregar sem voltar ao MySQL. Em troca, é mais um recurso para criar, dar permissão e pagar, sem ganho para o que o projeto demonstra. | Descartada |
| C. CDC (Datastream, Debezium) | A spec e o ADR-007 já escolheram marca d'água. O binlog está fora do escopo (§13). | Descartada |
| D. Streaming inserts / Storage Write API | É cobrado por volume e vai contra o nível gratuito. A latência baixa não é um objetivo. | Descartada |

O usuário também escolheu onde fica o BigQuery: um **projeto GCP novo com faturamento e alerta de orçamento**. As alternativas eram o sandbox sem cartão, com restrições que poderiam travar o `MERGE` e a Fase 6, e um emulador local, sem grafo e sem custo real para medir.

## Decisões

### Tabelas sincronizadas e marca d'água

São as tabelas que o grafo da Fase 6 usa (spec §5.4: nós Customer, Account e Device, e arestas Owns, Transfers, Uses e SharesIdentifier), mais os alertas, para a consulta "vizinhança de uma conta alertada".

| Tabela | Tipo | Marca d'água | Chave do `MERGE` |
| --- | --- | --- | --- |
| `transfers` | append-only | `id` | `id` |
| `ledger_entries` | append-only | `id` | `id` |
| `devices` | append-only (sem `updated_at`) | `id` | `id` |
| `customer_identifiers` | append-only (sem `updated_at`) | `id` | `id` |
| `customers` | mutável | `(updated_at, id)` | `id` |
| `accounts` | mutável (o saldo muda a cada transferência) | `(updated_at, id)` | `id` |
| `account_devices` | mutável, com PK composta | `(updated_at, account_id, device_id)` | `(account_id, device_id)` |
| `risk_alerts` | mutável (status de investigação) | `(updated_at, id)` | `id` |

A escolha de `devices`, `customer_identifiers` e `risk_alerts` é minha. As duas primeiras são append-only por natureza: o projeto nunca faz `UPDATE` nelas. Se isso mudar, elas passam a ter `updated_at`. O builder deve confirmar no código que não há `UPDATE` nelas.

`account_devices` precisa de três colunas de marca d'água, e `sync_state` só tem `watermark_updated_at` e `watermark_id`. Minha decisão: uma migration troca `watermark_id` por uma marca genérica, ou acrescenta uma segunda coluna de id. O builder escolhe a forma, desde que a comparação continue sendo lexicográfica por tupla e use o índice `(updated_at, account_id, device_id)`, que já existe.

### Commits fora de ordem: margem de atraso

Este é o problema do ADR-003. Ids autoincrementais, e também o `updated_at`, são definidos quando o statement roda, mas só ficam visíveis no `COMMIT`, que pode chegar fora de ordem. Uma leitura `id > marca` pode pular uma linha com id menor que ainda não estava confirmada.

**Premissa:** nenhuma transação que grava essas tabelas dura mais que a **margem** (padrão de 5 minutos, configurável por `--lag`).
- A transferência é uma transação de milissegundos, que repete até 3 vezes em deadlock ou lock wait timeout. Com o `innodb_lock_wait_timeout` padrão de 50 s, o pior caso fica em ~2,5 min.
- As cargas do gerador terminam antes de qualquer sincronização.
- O ADR-007 registra a premissa e o que a quebraria: uma transação longa que grava nessas tabelas.

**O `created_at` não serve de relógio para isso.** Em `transfers`, ele vem do relógio da aplicação (`service.py`), lido no início de cada tentativa e **antes** das travas. Por isso ele não cresce junto com o `id`: uma transação que leu o relógio antes pode esperar uma trava e receber um id maior. Uma regra do tipo `created_at <= agora − margem` pularia linhas. Isso foi apontado na revisão do design e confirmado no código.

**Decisão (minha):** a margem é aplicada sobre **instantes do próprio MySQL** (`NOW(6)`), nunca sobre o relógio da aplicação, de dois jeitos:
- **Append-only (marca por `id`):**
  - Cada execução lê e faz `MERGE` de **tudo** o que está visível acima da marca.
  - Ela registra um *instantâneo* `(max_id visível, NOW(6))` em `sync_state`.
  - A marca só avança até o `max_id` de um instantâneo tirado há pelo menos a margem.
  - **Por que é correto:** todo id ≤ `max_id` do instantâneo foi alocado antes dele. Pela premissa, a transação dele já confirmou quando o instantâneo completa a margem.
  - **Consequência:** as linhas entre a marca segura e o máximo visível são relidas na execução seguinte, e o `MERGE` absorve as repetições. É a "janela abaixo da marca" do ADR-003, só que medida em tempo e não em ids.
- **Mutáveis (marca por `updated_at`):**
  - `updated_at` é preenchido pelo próprio MySQL no statement (`ON UPDATE CURRENT_TIMESTAMP(6)`). Conferido: nenhum código em `src/nexus` grava essa coluna explicitamente.
  - A leitura é `updated_at <= NOW(6) − margem`, e a marca avança até a última linha lida.

A migration de `sync_state` (seção anterior) também guarda o instantâneo pendente: id máximo visto e instante.

### Fluxo de uma execução (por tabela)

1. **Trava por tabela:** `GET_LOCK('nexus_sync:<tabela>', 0)` numa conexão dedicada, segura durante toda a execução. Se a trava não for obtida, a execução daquela tabela é pulada e registrada (no comando) ou falha como erro transitório (no job, que volta para a fila com backoff). Isso impede que duas sincronizações da mesma tabela avancem a marca ao mesmo tempo. É uma decisão minha: o ADR-006 descartou `GET_LOCK` para *jobs*, mas aqui a trava protege um recurso, não o estado do job.
2. **Extração em lotes** por keyset a partir da marca de `sync_state`, com o filtro da margem. Cada lote, de 100 000 linhas por padrão, vira um arquivo Parquet temporário (`pyarrow`), com o schema explícito da tabela.
3. **Load jobs** de todos os lotes para **uma** tabela de staging da execução, com nome único (`_staging_<tabela>_<run_id>`) e expiração de 1 dia. Usar uma staging por execução, e não por lote, faz cada execução pagar um `MERGE` só (decisão minha).
4. **`MERGE`** da staging no destino:
   - append-only: `WHEN NOT MATCHED THEN INSERT`;
   - mutáveis: além disso, `WHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE`.

   Se a staging tiver a mesma chave mais de uma vez (o que pode acontecer numa mutável), vale a versão de maior `updated_at`, deduplicada com `QUALIFY ROW_NUMBER()`.
5. **Só depois do `MERGE` concluído:** grava em `sync_state` a nova marca, `last_run_at` e `rows_synced`, e apaga a staging e os arquivos temporários.

Se houver falha em qualquer ponto antes do passo 5, a marca não se move, e a próxima execução relê o mesmo intervalo. O `MERGE` torna essa releitura inofensiva. Isso é o "reexecutável sem duplicar" da spec, e é testado com uma falha injetada entre o `MERGE` e a gravação da marca.

### BigQuery: dataset, schema e custo

- **Configuração por ambiente:**
  - `NEXUS_BQ_PROJECT` (obrigatória para o pipeline);
  - `NEXUS_BQ_DATASET` (padrão `nexus`);
  - `NEXUS_BQ_LOCATION` (padrão `US`);
  - `NEXUS_BQ_MAX_BYTES_BILLED` (padrão 10 GB por consulta).
- **Credenciais:** Application Default Credentials. A documentação de setup orienta criar uma configuração separada do `gcloud` para o Nexus, para não misturar com os projetos de trabalho.
- **Localização `US`** (decisão minha): é onde os recursos novos do BigQuery costumam chegar primeiro, para não limitar a Fase 6. O status do BigQuery Graph é verificado no começo da Fase 6, como manda a spec.
- **`nexus sync init`:** cria o dataset e as tabelas de destino com schema explícito, e pode rodar de novo sem efeito.
  - `transfers` e `ledger_entries` são particionadas por `DATE(created_at)`.
  - `transfers` é clusterizada por `source_account_id, destination_account_id`, e `ledger_entries` por `account_id`.
  - As demais são clusterizadas pela chave. Particionar tabelas de dezenas de milhares de linhas não ajuda.
- **Tipos** (decisão minha):
  - `DATETIME(6)` UTC → `TIMESTAMP`;
  - `BIGINT` → `INT64`;
  - os UUIDs `BINARY(16)` → `STRING` no formato canônico, para as consultas e o grafo lerem sem conversão;
  - os hashes `BINARY(32)` → `BYTES`;
  - `JSON` → `JSON`.
- **Custo:** todo `QueryJobConfig` leva `maximum_bytes_billed`, e cada execução registra os bytes processados e cobrados do `MERGE`, no log e no relatório. O alerta de orçamento é criado no setup (`gcloud billing budgets create`, ou pelo console), com um valor baixo, por exemplo US$ 5.

### Comandos e job

```
nexus sync init                       # dataset e tabelas (idempotente)
nexus sync run [--table T ...] [--lag 5m] [--batch-size N]
nexus sync verify [--table T ...]     # contagem e checksum, MySQL × BigQuery
nexus sync status                     # marca d'água, última execução, linhas por tabela
nexus jobs enqueue sync [--table T ...]   # um job por tabela
```

- O job `sync` tem payload `{"table": "<nome>"}`. Um job por tabela permite que vários workers sincronizem tabelas diferentes em paralelo, enquanto a trava impede duas execuções na mesma tabela. Tabela desconhecida é erro permanente (`failed`), seguindo o padrão do design da fila.
- **O job tem teto de linhas por execução** (decisão minha), por padrão 200 000.
  - **O problema:** a fila considera órfão um job `running` há mais de 10 min (`lock_timeout`), e nada renova a posse durante a execução. Uma carga inicial grande pela fila seria recuperada no meio e terminaria `dead`.
  - **A solução:** o job sincroniza até o teto, avança a marca e, se ainda houver linhas, enfileira o próximo job da mesma tabela antes de terminar.
  - Assim a fila do ADR-006 não muda. A carga inicial completa também pode ir direto por `nexus sync run`, que não tem teto.
- Os logs são JSON, com `job_id` quando a execução vem da fila, e trazem tabela, linhas, lotes, bytes processados e duração.

### Verificação (`nexus sync verify`)

- Compara, por tabela, a **contagem** e um **checksum**. O checksum soma:
  - os ids;
  - as colunas monetárias, onde existirem (`amount_cents`, `balance_cents`);
  - nas mutáveis, o `updated_at` em microssegundos desde a época, para pegar uma atualização perdida e não só linhas faltando ou repetidas.

  As duas pontas calculam isso com a mesma aritmética inteira, sem depender de funções de hash que diferem entre MySQL e BigQuery. Decisão minha.
- **O `verify` compara um banco parado** (decisão minha):
  - Nas tabelas mutáveis, uma linha atualizada depois da última sincronização sempre diverge, porque o BigQuery ainda tem a versão anterior. `accounts` muda a cada transferência.
  - Um `verify` correto sob tráfego exigiria comparar chave a chave, um custo que a fase não justifica.
  - O procedimento documentado é: parar as escritas (API e workers), rodar `nexus sync run --lag 0` e rodar `nexus sync verify`.
  - `--lag 0` só é aceito com `--quiet-db`, uma confirmação explícita de que não há escrita em andamento.
  - O relatório `sync.md` segue esse procedimento.
- As tabelas append-only são comparadas só até a marca d'água.
- Sai com código diferente de zero se houver divergência. Os testes mostram que ele acusa os três casos: linha removida do destino, linha duplicada e atualização que não chegou.

### Testes sem GCP na CI

- O acesso ao BigQuery fica atrás de uma interface pequena (`Warehouse`: criar tabela, carregar Parquet em staging, executar `MERGE`, consultar agregados e apagar staging).
- A implementação real usa `google-cloud-bigquery`. Nos testes, uma implementação falsa em memória aplica as mesmas semânticas de `MERGE` (inserir se não existe; atualizar se `updated_at` for maior).
- **Integração com MySQL real (Testcontainers), contra o falso:**
  - incremental;
  - margem de atraso, incluindo uma transferência com id menor confirmada depois de outra com id maior (o cenário de `service.py`), que não pode ser perdida;
  - reexecução sem duplicar;
  - falha injetada antes de avançar a marca;
  - trava por tabela;
  - verificação acusando divergência;
  - job `sync` na fila.
- **Testes contra o BigQuery real**, com o marcador `bigquery`, pulados sem `NEXUS_BQ_PROJECT`: `init`, `run` e `verify` de ponta a ponta com o perfil `tiny`, num dataset de teste descartável. Eles não rodam na CI e rodam localmente antes do merge. Decisão minha.
- O SQL do `MERGE` gerado é testado como texto (unidade) e executado de verdade só nos testes `bigquery`. O builder precisa saber que o falso não prova a sintaxe do BigQuery.

### Dependências

`google-cloud-bigquery` e `pyarrow` entram como dependências normais, importadas só pelo módulo de sync, para o mypy e os testes da CI as enxergarem. A imagem Docker da API fica maior. Se isso incomodar, um extra opcional fica para depois (decisão minha).

### Entregáveis de documentação

- **ADR-007:**
  - marca d'água em vez de CDC;
  - a margem de atraso e a premissa sobre a duração das transações;
  - por que não propagar exclusões;
  - a evolução para CDC.
- **`docs/gcp-setup.md`:** criar o projeto, ligar o faturamento, criar o alerta de orçamento, a configuração separada do `gcloud`, ADC e as variáveis.
- **`docs/results/sync.md`:**
  - a carga inicial do perfil `medium` (linhas, tempo e bytes por tabela);
  - uma execução incremental depois de transferências novas pela API;
  - uma reexecução sem mudanças (0 linhas novas e contagens iguais);
  - a saída do `verify`.
- **README:** a seção "Camada analítica" e a Fase 5 retirada da lista de "próximas fases".

## Ordem do trabalho (decidida pelo usuário)

O projeto GCP do Nexus ainda não existe. **Primeiro vem tudo o que não depende dele**:
- migration;
- extração;
- marca d'água;
- orquestração contra o `Warehouse` falso;
- comandos;
- job;
- verificação;
- ADR-007;
- `docs/gcp-setup.md`.

Essa parte é testada contra MySQL real e verde na CI.

**Uma pausa no fim do plano** para o usuário criar o projeto e ligar o faturamento, seguindo o `docs/gcp-setup.md`.

**Depois da pausa**, o que precisa do projeto:
- o alerta de orçamento, a configuração separada do `gcloud` e o ADC (por linha de comando, com o usuário);
- os testes `bigquery` contra o BigQuery real;
- a sincronização do `medium`;
- o `docs/results/sync.md`;
- a seção do README.

A fase só termina com essa segunda parte feita.

## Deixado para o builder

- A forma da migration de `sync_state` para a marca de três colunas.
- O schema exato de cada tabela no BigQuery (seguindo os tipos acima) e o mapeamento das colunas para `pyarrow`.
- Os tamanhos padrão (lote, margem, bytes máximos), se os números do `medium` pedirem outro valor.
- A estrutura do módulo (sugestão: `src/nexus/sync/`, com extração, warehouse e orquestração separados) e os nomes internos.

## Deixado para depois

- Um agendador periódico de `sync`.
- Exclusões e CDC.
- Cloud Storage como etapa intermediária e recarga sem o MySQL.
- Um extra opcional para não levar as dependências do BigQuery na imagem da API.
