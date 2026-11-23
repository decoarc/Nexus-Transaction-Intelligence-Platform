# Fase 4 — Benchmarks do MySQL, ADRs e README (design)

**Data:** 2026-11-20 · **Spec:** [`spec.md`](../../../spec.md) §5.5, §6 Módulo A, §9 (benchmarks 1–4), §10 (ADR-005, ADR-009), §11, §12 · **Base:** `main` com Fases 1–3 e fila de jobs (merge `44c5b8a`)

## Intenção

Portfólio para vaga de MySQL + Python. A Fase 4 fecha o marco **"projeto apresentável"** da spec: toda afirmação de desempenho que o README e os ADRs fazem passa a ter número versionado e reproduzível (spec §12: "Toda afirmação de desempenho tem `EXPLAIN ANALYZE` ou benchmark versionado"). Quem avalia o projeto lê os resultados em `docs/results/` sem rodar nada, e quem quiser reproduz com um comando.

## Objetivos

- Benchmarks 1–4 da spec, cada um em **1M e 10M de transferências** (perfis `medium` e `large`) — decisão do usuário (abordagem A da pergunta de volume).
- Carga em massa com `LOAD DATA LOCAL INFILE` como estratégia do `nexus seed`, pré-requisito para carregar o `large` em tempo razoável e assunto do benchmark 3.
- Benchmark de particionamento × foreign keys e a decisão no **ADR-005**.
- **ADR-009** (hash de dados pessoais, já implementado em `nexus.pii`, sem ADR escrito).
- README final de projeto apresentável, com o resumo dos resultados.

## Não objetivos

- Benchmark 5 (CTE × GQL) e o pipeline para o BigQuery (Fases 5–6).
- Otimizar o código só para os números ficarem bonitos: o benchmark mede o código como ele é, e uma otimização só entra se o benchmark mostrar que vale e ela for documentada.
- Tuning fino do servidor MySQL além do tamanho do buffer pool (documentado).
- Benchmark da API por HTTP (uvicorn + rede local). A concorrência é medida no serviço `post_transfer`, que é onde estão a trava e o retry — decisão minha; o custo HTTP é ruído para a pergunta do benchmark 4.

## Anti-objetivos

- Números sem contexto: todo resultado leva hardware, versão do MySQL, tamanho do buffer pool, volume e número de repetições.
- Escolher o resultado que favorece a tese: o relatório mostra mediana e p95 de todas as repetições, e os casos em que o índice ou a partição **não** ajudam.
- Extrapolação escondida: se algo é medido em amostra e extrapolado, o relatório diz isso na mesma linha do número.

## Restrições

- Tudo das fases anteriores: Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, mypy strict, Ruff, verificação sem `rtk`, toda verificação nova vista falhando uma vez. **Sem dependências novas.**
- Perfis existentes: `medium` = 50 000 clientes, 90 dias, 11 111 transferências/dia (~1M); `large` = 300 000 clientes, 180 dias, 55 556/dia (~10M, com ~20M partidas). Determinísticos pela seed.
- `local_infile=1` já está em `docker/mysql/conf.d/nexus.cnf`. O cliente PyMySQL precisa de `local_infile=True` na conexão usada pela carga.
- Máquina do autor: Intel Core Ultra 9 185H (16 núcleos), 32 GB RAM, Windows 11 + Docker Desktop (WSL2). Números variam entre rodadas; por isso repetição e mediana.
- A CI não roda os benchmarks (volume e tempo); roda só os testes de corretude do código de benchmark em perfil `tiny`.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **A. Scripts Python em `benchmarks/` com núcleo comum** (preparo do banco, repetições, `EXPLAIN ANALYZE`, markdown em `docs/results/`) | Reaproveita CLI, config e o estilo do relatório de precisão/recall; reproduzível com `uv run poe bench-*` | **Escolhida** pelo usuário |
| B. pytest-benchmark | Feito para microbenchmarks de funções Python; preparo de 10M linhas e relatórios ficariam por fora; dependência nova | Descartada |
| C. Scripts SQL + shell | Não mede a carga pelo Python nem a concorrência do serviço; shell frágil no Windows | Descartada |

Volume: abordagem **A — tudo em 1M e 10M** (escolha do usuário entre "tudo", "10M só em índices e particionamento" e "só 1M").

## Decisões

### Estrutura

- Pacote `benchmarks/` na raiz (ao lado de `src/` e `tests/`), importável como `benchmarks.*` (mesmo arranjo de `tests.*`: `pythonpath` e `mypy_path` já incluem `.`). Um módulo por benchmark e um núcleo `benchmarks/core.py`.
- Comando `nexus bench <nome> --profile medium|large [--repeat N] [--output DIR]`, com `<nome>` ∈ `load`, `index`, `pagination`, `concurrency`, `partition`, `all`. O comando `nexus bench` importa `benchmarks.*` sob demanda (o pacote não vai na imagem Docker; o comando informa isso se não encontrar o pacote).
- Tarefas poe: `bench-medium` e `bench-large` (`nexus bench all --profile ...`).

### Núcleo comum (`benchmarks/core.py`)

- **Preparo do banco:** `ensure_profile(engine, profile, seed=42)` — se o banco já contém exatamente o perfil pedido (marca gravada numa tabela `bench_state` criada pelo próprio benchmark, fora do `metadata` do schema: perfil, seed, contagem de transferências, data da carga), reaproveita; senão recarrega com `LOAD DATA` e `--reset`. Benchmarks que alteram o schema (índices, cópias particionadas) desfazem o que fizeram no fim, também em caso de erro (`try/finally`).
- **Banco usado:** o de `NEXUS_DATABASE_URL`. Recarregar destrói os dados existentes; o comando exige `--reset` se o banco tiver dados que não sejam do perfil pedido (mesmo comportamento do `nexus seed`).
- **Medição:** `measure(fn, repeat=5, warmup=1) -> Timing(median, p95, min, max, runs)` com `time.perf_counter`. Padrão de 5 repetições após 1 aquecimento para consultas; o relatório mostra os quatro números e `runs` **em cada linha**.
- **Medições caras ou destrutivas usam menos repetições, declaradas** (decisão minha): carga completa (`executemany`, `LOAD DATA` e a variante sem checagens) 3 vezes no `medium` e 1 no `large`; montagem das cópias particionadas 1 vez; inserção de 100 000 transferências e `DROP PARTITION` × `DELETE` 3 vezes, reconstruindo o mês descartado (ou a cópia) entre as repetições, fora da medição. Com `runs = 1`, o relatório mostra só o valor, sem mediana/p95.
- **Plano:** `explain_analyze(conn, sql, params) -> str` guarda o texto do `EXPLAIN ANALYZE` (formato TREE) no relatório, em bloco de código, cortado nas primeiras 40 linhas.
- **Ambiente:** `environment(conn) -> dict` com `VERSION()`, `innodb_buffer_pool_size`, contagens das tabelas, CPU/RAM do host (via `platform` e `os.cpu_count()`; RAM informada por variável `NEXUS_BENCH_HOST_RAM_GB` opcional, sem dependência nova), commit do git e data. Vai no topo de cada relatório.
- **Buffer pool:** antes de medir, o núcleo faz `SET GLOBAL innodb_buffer_pool_size = 4 GiB` (redimensionável a quente no MySQL 8) e registra o valor; com o padrão de 128 MB, o `large` mediria só disco. Precisa de `SUPER`/`SYSTEM_VARIABLES_ADMIN`: o comando aceita `--admin-url` (ex.: `root`), e sem ele registra no relatório que o buffer pool ficou no valor atual. Decisão minha.
- **Relatórios:** um arquivo por benchmark, `docs/results/bench-<nome>.md`, com uma seção por perfil; rodar um perfil reescreve só a seção dele (marcadores `<!-- profile:medium -->` … `<!-- /profile:medium -->`). Mais um índice `docs/results/benchmarks.md` com a tabela-resumo das conclusões e links.

### Benchmark 3 — carga em massa (`load`)

- Nova estratégia no loader: `load_dataset(..., strategy="executemany" | "load-data")`, exposta em `nexus seed --strategy` (padrão continua `executemany` para não mudar o comportamento atual; `poe seed` igual). Para `load-data`: cada lote vira um CSV temporário (módulo `csv`, `\N` para NULL, binários em hex com `UNHEX` no `SET` do `LOAD DATA`, datas ISO) e `LOAD DATA LOCAL INFILE ... INTO TABLE ... (cols) SET ...`. Mesma ordem de tabelas e mesmo cálculo de saldos no fim.
- **Equivalência obrigatória:** carregar o perfil `tiny` (e `small`) pelas duas estratégias produz exatamente as mesmas linhas — mesmos checksums de tabela que o teste `test_reset_reload_is_identical` já usa — e o `check_ledger` passa.
- **O que é medido é só o banco.** Gerar os dados em Python é caro em 10M e encobriria a diferença entre as estratégias. Por isso o benchmark materializa o perfil uma vez em CSVs num diretório de cache ignorado pelo git (`.bench-cache/<perfil>-<seed>/`, um arquivo por tabela), com o tempo de geração medido e relatado à parte. As duas estratégias leem desses mesmos arquivos em fluxo (o `executemany` lê lotes de 5 000 linhas do CSV, sem carregar tudo em memória). Decisão minha.
- Medições, por perfil: `executemany` (lotes de 5 000) e `LOAD DATA` em volume completo; **inserts individuais (um `INSERT` + commit por linha) numa amostra fixa — as primeiras 100 000 transferências e suas partidas, inseridas em tabelas de transferências e partidas vazias, depois de carregadas as demais tabelas —, extrapolados linearmente para o volume do perfil**, marcados como extrapolados (decisão minha: 30M de inserts individuais levariam horas e não mudam a conclusão). Métrica: linhas/s e tempo total por tabela de transferências e partidas.
- Variante extra medida: `LOAD DATA` com `SET unique_checks=0, foreign_key_checks=0` na sessão (técnica clássica de carga), com a ressalva de que só vale para carga inicial confiável.

### Benchmark 1 — índices (`index`)

- Consultas críticas, cada uma com e sem o índice que a atende, com `EXPLAIN ANALYZE` antes e depois e tempo (mediana/p95):

| Consulta | De onde vem | Índice comparado |
| --- | --- | --- |
| Extrato de uma conta (`list_entries`, keyset por id) | API, Fase 2 | `ledger_entries (account_id, id)` |
| Transferências de uma conta num período (`build_transfers_query` com `account_id` e datas) | API, Fase 2 | `transfers (source_account_id, created_at)` e `(destination_account_id, created_at)` |
| Transferências de um período (`created_from`/`created_to` sem conta) | API, Fase 2 | `transfers (created_at)` |
| Janela de envios por conta (`high_frequency`) | Regras, Fase 3 | `transfers (source_account_id, created_at)` |
| Contas por dispositivo (`shared_device`) | Regras, Fase 3 | `account_devices (device_id, account_id)` |

- "Sem índice" = `ALTER TABLE ... ALTER INDEX ... INVISIBLE` (instantâneo, sem reconstruir 10M linhas), e de volta a `VISIBLE` no `finally`. Se o MySQL recusar tornar invisível um índice exigido por foreign key, o benchmark compara com o melhor índice restante e o relatório diz qual foi usado (o builder verifica na primeira execução).
- Contas e períodos de consulta escolhidos de forma determinística (seed) entre contas com muitas, médias e poucas transferências.

### Benchmark 2 — keyset × OFFSET (`pagination`)

- Lista global de transferências ordenada por `(created_at DESC, id DESC)` (a mesma ordem da API), páginas de 50, começando nas profundidades (em linhas) 0, 10⁴, 10⁵, 10⁶ e, no `large`, também 5·10⁶.
- Keyset: `WHERE (created_at, id) < (:c, :i)` com o cursor real da linha anterior (obtido uma vez, fora da medição). OFFSET: `LIMIT 50 OFFSET :n`. Mesmo resultado verificado nas duas (o benchmark falha se as páginas diferirem).
- Também o extrato de uma conta com muitas partidas (keyset por id × OFFSET), onde as páginas são curtas e a diferença deve ser pequena — relatado como tal.

### Benchmark 4 — concorrência (`concurrency`)

- `post_transfer` chamado por N threads (N = 1, 4, 8, 16, 32), cada uma com sua conexão, por 20 s por configuração, em dois cenários:
  - **Contas espalhadas:** pares aleatórios entre todas as contas com saldo (pouca disputa).
  - **Contas quentes:** todas as transferências entre 10 contas (disputa alta, provoca deadlocks e lock waits).
- Métricas: transferências/s (`posted` + `rejected`), latência mediana e p95, retries por 100 transferências (1213 e 1205 separados), 503 por retry esgotado. A contagem de retries vem de um contador em `nexus.db.retry` (`RetryStats`, opcional, passado por parâmetro ou registrado por contexto; decisão do builder entre os dois) — o código de produção ganha só esse gancho.
- No fim, `check_ledger` deve passar (o benchmark falha se não passar).
- As transferências do benchmark são apagadas no fim? Não: o benchmark roda depois dos outros e marca `bench_state` como "sujo", forçando recarga na próxima rodada. Decisão minha (apagar 10M-scale de partidas é mais lento que recarregar com `LOAD DATA`).

### Particionamento × foreign keys (`partition`, ADR-005)

- Cria a cópia `transfers_part` particionada por `RANGE COLUMNS(created_at)` mensal, sem foreign keys, e a preenche com `INSERT ... SELECT` de `transfers`.
- **Só `transfers` é particionada** (decisão minha): `ledger_entries.created_at` é o instante da gravação, não a data da transferência — nos dados carregados, todas as partidas têm a data da carga. Particionar o ledger por data exigiria copiar a data da transferência para cada partida (desnormalização), e esse custo entra no ADR-005 como argumento, não como medição.
- **Chaves únicas:** o MySQL exige a coluna de partição em toda chave única. Na cópia, a PK vira `(id, created_at)` e `UNIQUE (public_id)` vira `UNIQUE (public_id, created_at)` — o que **perde a unicidade global do `public_id`**, além das FKs. O ADR-005 pesa essa perda junto com os números. Os índices secundários são os mesmos de `transfers`. Decisão minha.
- Compara as duas versões em:
  - soma do volume de um mês (poda de partições deve ajudar);
  - extrato por conta sem filtro de data (deve piorar: consulta em todas as partições);
  - transferências de uma conta num período curto;
  - inserção de 100 000 transferências novas (sem a checagem de FK);
  - **descarte de um mês antigo:** `ALTER TABLE ... DROP PARTITION` × `DELETE ... WHERE created_at < ...` em lotes (o ganho clássico de partição).
- Remove a cópia no fim. O ADR-005 registra a decisão com os números; a hipótese a testar é "manter as FKs e índices compostos" — a decisão é o que os números mostrarem, e se a partição vencer, a migração do schema vira trabalho registrado para depois, não desta fase (decisão minha, para a fase não crescer).

### ADRs e README

- **ADR-005** (com números do benchmark de partição), **ADR-009** (hash de PII: HMAC-SHA256 com pepper, normalização, por que não hash puro nem criptografia reversível), e uma revisão dos ADRs 003 e 006 apenas onde citarem desempenho sem número (link para o benchmark).
- **README:** abertura para quem avalia (o que o projeto demonstra em 5 linhas), arquitetura (diagrama em texto da spec), como rodar, tabela-resumo dos benchmarks com links, precisão/recall, ADRs, e o que fica para as fases opcionais.

## Testes

Em perfil `tiny` contra MySQL real (Testcontainers), rodando na CI:

- **Carga:** `LOAD DATA` × `executemany` com checksums idênticos (`tiny` e `small`); `check_ledger` limpo; NULLs, binários e datas com microssegundos preservados; banco não vazio sem `reset` recusa igual à estratégia atual; CLI `nexus seed --strategy load-data`.
- **Núcleo:** `measure` com função de tempo controlado (mediana/p95 corretos); `ensure_profile` reaproveita quando a marca confere e recarrega quando não; seção de perfil substituída no markdown sem tocar na outra.
- **Cada benchmark** roda de ponta a ponta em `tiny` com `repeat=1` e duração curta, gera o markdown esperado (seções e tabelas presentes) e **deixa o schema como estava** (índices visíveis, sem tabelas `_part`), inclusive quando a medição levanta exceção no meio.
- **Paginação:** keyset e OFFSET devolvem as mesmas páginas.
- **Concorrência:** contador de retries conta um deadlock real (reaproveitar a técnica do teste de deadlock da Fase 2); `check_ledger` limpo depois.
- Os resultados de `medium` e `large` são gerados localmente pelo autor e versionados; não são testados.

## Deixado para quem constrói

- Formato exato das tabelas markdown; nomes internos das funções além das citadas.
- Escolha das contas e períodos de consulta (desde que determinísticos e descritos no relatório).
- Se o `LOAD DATA` usa um CSV por lote ou um por tabela.

## Deixado para depois

- Migrar o schema para partições, se o ADR-005 concluir que vale.
- Benchmark da API por HTTP.
- Benchmark 5 (Fase 6).
