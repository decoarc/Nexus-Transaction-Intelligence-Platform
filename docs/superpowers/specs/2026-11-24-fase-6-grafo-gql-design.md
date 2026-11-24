# Fase 6 — Property Graph, GQL e benchmark 5 (design)

**Data:** 2026-11-24 · **Spec:** [`spec.md`](../../../spec.md) §5.4 (vínculos para o grafo), §6 Módulo E (Property Graph, GQL, comparação SQL × GQL, custos), §9 item 5, §12 · **Base:** `main` com as Fases 1–5 (merge do PR #7)

## Intenção

Este é um portfólio para vaga de MySQL + Python. A Fase 6 responde, com números versionados, a pergunta da spec: **o GQL do BigQuery Graph ganha da CTE recursiva do MySQL na análise de redes de contas, e em quê?** A hipótese da spec é que o GQL ganha em expressividade, não necessariamente em desempenho, porque é uma camada de consulta sobre tabelas, sem armazenamento nativo de grafo. A conclusão tem de ser honesta, inclusive onde o GQL perde (spec §12).

O que a fase quer demonstrar é o julgamento técnico: modelar o grafo sobre as tabelas que o sync da Fase 5 já mantém, escrever as mesmas perguntas nas duas linguagens, provar que elas devolvem o mesmo resultado e medir legibilidade, tempo, bytes e custo.

## Estado atual (o que já existe)

- **Sync da Fase 5:** 8 tabelas no dataset `nexus` (`customers`, `accounts`, `devices`, `customer_identifiers`, `account_devices`, `transfers`, `ledger_entries`, `risk_alerts`), com `maximum_bytes_billed` em toda consulta e o projeto vindo só de `NEXUS_BQ_PROJECT`. `transfers` é particionada por `DATE(created_at)` e clusterizada por `source_account_id, destination_account_id`. Os UUIDs viram `STRING`, os hashes viram `BYTES`.
- **Regra `circular_transfer`** (`src/nexus/risk/rules/cycles.py`, parâmetros `min_length=3, max_length=6, max_hours=72`): CTE recursiva sobre `transfers` `posted`, sem a conta de sistema (`id = 1`), com cada transferência posterior à anterior, o anel inteiro dentro de `max_hours` e nenhuma conta repetida. Precisão e recall de 100% contra os 5 casos `cycle` (27 contas-membro) de `ground_truth_cases` do perfil `small`; o `medium` tem 50 casos `cycle` (`docs/results/precision-recall.md`).
- **Regras `shared_device` e `shared_identifier`:** self-joins em `account_devices` e `customer_identifiers` (mesmo `value_hash`).
- **Gerador:** os anéis plantados têm de 3 a 6 contas, espalhados em até 48 h (`scenarios.py`).
- **Runner de benchmarks** (`benchmarks/runner.py`): `REGISTRY` de `BenchSpec`, `ORDER` para o `all`, relatórios em `docs/results/`.
- **BigQuery Graph:** GA desde 31/08/2026; GQL sob cobrança sob demanda desde 06/11/2026. Uma nota de 27/08/2026 diz que, a partir de 26/04/2027, o "core graph processing" passa a exigir as edições Enterprise ou Enterprise Plus. As notas se contradizem sobre o sob demanda depois dessa data.

## Objetivos

1. **Property Graph `nexus.nexus_graph`** sobre as tabelas sincronizadas, com os nós e arestas da spec §5.4 (detalhe abaixo).
2. **Quatro perguntas**, cada uma escrita em GQL (BigQuery) e em SQL (MySQL), com teste de que as duas devolvem o mesmo resultado:
   - **Q1, ciclo temporal:** exatamente a pergunta da regra `circular_transfer`.
   - **Q2, ciclo estrutural:** anéis de contas no grafo agregado por par, sem a ordem no tempo.
   - **Q3, vizinhança de uma conta alertada:** o que está a até N saltos de uma conta com alerta aberto.
   - **Q4, componente por dispositivo ou identificador:** as contas ligadas a uma conta por cadeias de dispositivo compartilhado ou identificador compartilhado.
3. **Benchmark 5** (`nexus bench graph`): Q1 e Q2, variando profundidade (2 a 6 saltos) e volume (janela de tempo), nas duas bases. Q3 e Q4 medidas uma vez no `medium`.
4. **Relatório versionado** `docs/results/bench-graph.md`: legibilidade, tempo, bytes processados e cobrados, custo, a conferência de resultados iguais e a conclusão.
5. **ADR-010:** modelagem do grafo sobre visões e a ressalva de cobrança de abril de 2027.
6. **README:** seção da Fase 6 e a conclusão em duas ou três linhas.

## Não objetivos

- Dashboard e grafo visual da conta (Fase 7).
- Algoritmos de grafo que o GQL não tem (componentes conexos completos, PageRank). Q4 é limitada por profundidade, nas duas linguagens.
- Recarregar os perfis `tiny`, `small` e `medium` para variar o volume: o volume varia pela janela de tempo sobre o `medium` (decisão minha, aceita pelo usuário).
- Mudar o schema do MySQL para o benchmark (por exemplo, uma tabela de pares de contas). Fica descartado pelo ADR-001.
- Semantic graph (`MEASURE`, `GRAPH_EXPAND`).
- Rodar o benchmark 5 na CI.

## Anti-objetivos

- **Comparar perguntas diferentes.** Se a GQL e o SQL não devolvem o mesmo conjunto de resultados na mesma janela, o número de tempo não vale nada. A conferência é parte do benchmark, não um extra.
- **Esconder custo.** As visões são recalculadas a cada consulta e os bytes cobrados entram no relatório como estão. Nada de cache de consulta nas medições.
- **Exigir GCP para o núcleo ou a CI.** Igual à Fase 5: os testes reais têm o marcador `bigquery` e são pulados sem `NEXUS_BQ_PROJECT`.
- **Usar outro projeto GCP.** O projeto vem só de `NEXUS_BQ_PROJECT`, nunca do padrão do `gcloud`.
- **Uma conclusão que só repete a hipótese.** Se o GQL ganhar em tempo em algum ponto, isso é dito; se perder em legibilidade em algum ponto (Q1), também.

## Restrições

- Tudo das fases anteriores: Python 3.12, SQLAlchemy 2.0 Core síncrono, PyMySQL, MySQL 8.4, mypy strict, Ruff, testes de integração com Testcontainers, verificação sem `rtk`, toda verificação nova vista falhando uma vez.
- `google-cloud-bigquery` importado tarde, como na Fase 5.
- Toda consulta no BigQuery com `maximum_bytes_billed` (`NEXUS_BQ_MAX_BYTES_BILLED`) e `use_query_cache=False` nas medições.
- Nível gratuito: 1 TiB de consulta por mês. Orçamento do benchmark inteiro: **até 50 GiB cobrados** (5% da cota). O runner estima e para antes de passar disso.
- Sem schema novo no MySQL. Se algo precisar de migration, é sinal de que o design está errado.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **1. Visões sobre as tabelas sincronizadas** | O grafo é sempre o último sync, sem passo extra nem armazenamento. Cada consulta GQL recalcula as visões, e os bytes do benchmark incluem esse recálculo: no `medium`, as colunas de `transfers` que o grafo lê somam ~40–50 MB por leitura (a leitura completa do sync processou 93 MB). Cabe no orçamento, mas não é de graça. | **Escolhida** pelo usuário |
| 2. Tabelas derivadas recriadas por `nexus graph refresh` | Consultas leem menos, mas há um passo que pode ficar defasado do sync, mais tabelas e uma releitura completa por refresh. O ganho não aparece nessa escala. | Descartada |
| 3. Pares de contas pré-calculados também no MySQL | Mexe no schema transacional só para o benchmark, contra o ADR-001. | Descartada |

O usuário também escolheu **a pergunta do benchmark**: responder as duas, lado a lado (Q1, a pergunta temporal da regra, e Q2, a pergunta estrutural). As alternativas eram só a temporal (justa, mas o GQL fica verboso) e só a estrutural (onde o GQL brilha, mas a pergunta deixa de ser a da regra).

## Decisões

### O grafo

`CREATE OR REPLACE PROPERTY GRAPH <projeto>.<dataset>.nexus_graph`, criado por `nexus graph init` (idempotente). As visões ficam no mesmo dataset e são criadas antes do grafo pelo mesmo comando.

| Elemento | Tabela ou visão | Chave | Observações |
| --- | --- | --- | --- |
| Nó `Customer` | `customers` | `id` | |
| Nó `Account` | `accounts` | `id` | inclui a conta de sistema; as consultas a excluem |
| Nó `Device` | `devices` | `id` | |
| Aresta `Owns` | `accounts` | `id` | `customer_id` → `Customer`, `id` → `Account`; contas sem cliente (sistema) não geram aresta |
| Aresta `Uses` | `account_devices` | `(account_id, device_id)` | `Account` → `Device` |
| Aresta `Transfers` | `transfers` | `id` | **uma aresta por transferência** `Account` → `Account`, com `created_at`, `amount_cents`, `status`. É a que Q1 usa. |
| Aresta `TransfersTo` | visão `graph_transfer_pairs` | `(source_account_id, destination_account_id)` | **uma aresta por par**, só `posted` e sem a conta de sistema, com `transfer_count`, `amount_cents`, `first_at`, `last_at`. É a que Q2 usa. |
| Aresta `SharesIdentifier` | visão `graph_shared_identifiers` | `(customer_a, customer_b, type)` | `Customer` → `Customer`, um par por tipo de identificador, com `customer_a < customer_b` (o GQL percorre a aresta nos dois sentidos com `-[]-`). |

A spec §5.4 diz "Conta → transfere para → Conta (agregado a partir de `transfers`)". Ter **as duas** arestas de transferência é decisão minha: a agregada responde Q2, mas apaga a ordem no tempo que Q1 precisa.

O filtro de janela de Q2 (benchmark de volume) não pode ir para dentro da visão `graph_transfer_pairs`, porque visão não tem parâmetro. Minha decisão: a visão agrega o período inteiro, e a variação de volume de Q2 filtra pelos atributos `first_at`/`last_at` da aresta, o que é uma aproximação (um par com transferências dentro e fora da janela entra). **O SQL de Q2 usa exatamente a mesma definição** (par existe se `last_at >= início` e `first_at < fim`), para que as duas respondam a mesma pergunta. Se o builder encontrar um jeito limpo de filtrar transferências por janela antes de agregar no GQL (por exemplo, sobre a aresta `Transfers` com agregação na consulta), ele pode trocar, desde que o SQL acompanhe e o relatório diga qual definição foi medida.

### As quatro perguntas

As consultas ficam em `src/nexus/graph/queries/` como arquivos `.gql` e `.sql` lado a lado (`q1_cycles_temporal.gql`, `q1_cycles_temporal.sql`, …). Arquivos e não strings Python, porque a legibilidade é uma das métricas: o relatório conta linhas e mostra os textos como estão. O SQL de Q1 é **o mesmo texto** da regra `circular_transfer` (o builder extrai `RINGS` para o arquivo e a regra passa a ler dele, ou o benchmark importa a constante, sem duplicar o texto).

| Pergunta | Entrada | Saída comparável |
| --- | --- | --- |
| Q1, ciclo temporal | janela `[início, fim)`, `max_hours`, profundidade `min..max` | conjunto de anéis, cada um como a tupla ordenada de ids de transferência (igual à evidência `path` da regra) |
| Q2, ciclo estrutural | janela, profundidade `k`, conjunto de contas-semente | conjunto de anéis simples que passam pela semente, cada um como a sequência de contas normalizada (rotação que começa pela menor conta) |
| Q3, vizinhança | conta alertada, N saltos (1 a 3) por `Transfers`, `Uses` e `Owns`/`SharesIdentifier` | conjunto de nós alcançados (tipo, id) com a menor distância |
| Q4, componente | conta, profundidade máxima (padrão 4) por cadeias `Account–Device–Account` e `Account–Customer–SharesIdentifier–Customer–Account` | conjunto de contas alcançadas |

- **Q2 precisa de sementes** porque a contagem de caminhos explode: no `medium` cada conta envia para ~17 contas distintas, e 6 saltos a partir de todas as contas é impraticável nas duas bases. As sementes são **20 contas**: uma conta-membro de cada um de 10 casos `cycle` de `ground_truth_cases` (os 10 primeiros por id) e 10 contas sorteadas com semente fixa (42). Com isso o benchmark mede tanto o caso "há anel" quanto o caso "não há", e 20 é pouco o bastante para as profundidades baixas terminarem (decisão minha).
- **Q1 não precisa de sementes:** a ordem no tempo e o `max_hours` podam a árvore, que é o que faz a regra rodar hoje.
- **Profundidade 2:** Q1 da regra começa em 3 (`min_length`). O benchmark mede de 2 a 6 nas duas bases, chamando a consulta com `min_length = max_length = k`. A regra em produção continua com os parâmetros do catálogo.
- **Estouro:** cada consulta tem teto de tempo (MySQL `MAX_EXECUTION_TIME` de 120 s; BigQuery `job_timeout_ms` de 120 s). Estourar, ou um erro de recursos do BigQuery, é um resultado registrado na tabela ("> 120 s" ou o erro), não uma falha do benchmark. **A conferência de conjuntos iguais vale para as células em que as duas bases terminam**; a célula em que só uma termina é marcada como "sem comparação" e o relatório diz quantas são. É esperado que Q2 nas profundidades 5 e 6 do período inteiro estoure em pelo menos uma base, e isso é parte do resultado (decisão minha).
- **Janela de Q1:** Q1 segue o comportamento da regra: lê transferências desde `início − max_hours` e exige que a transferência que fecha o anel caia em `[início, fim)`. Assim o resultado de Q1 é o que a regra produziria rodando naquela janela.
- **Q3, o que conta como salto:** cada aresta é um salto, percorrida nos dois sentidos, sobre `TransfersTo` (pares `posted`, sem a conta de sistema), `Owns`, `Uses` e `SharesIdentifier`; o caminho atravessa nós `Customer` e `Device`. A aresta `Transfers` por transferência não entra em Q3 (multiplicaria os caminhos sem mudar os nós alcançados). N = 1, 2 e 3; se N = 3 alcançar quase o grafo inteiro ou estourar, isso é registrado como está.
- **Q4, o que conta como profundidade:** profundidade é o número de **ligações conta–conta**: `Account–Device–Account` (2 arestas) e `Account–Customer–SharesIdentifier–Customer–Account` (3 arestas) contam uma ligação cada. Profundidade 4 = até 4 ligações.

### Comando e código

- **`src/nexus/graph/`:**
  - `ddl.py`: o SQL das visões e do `CREATE PROPERTY GRAPH`, gerado a partir do dataset e do projeto configurados.
  - `queries/`: os pares `.gql`/`.sql` e um carregador que lê o texto e informa a contagem de linhas.
  - `bigquery.py`: cliente com teto de bytes, sem cache, com timeout; devolve linhas, segundos, bytes processados e cobrados. Extrai de `make_warehouse` (Fase 5) uma fábrica de cliente compartilhada, que só lê o projeto de `NEXUS_BQ_PROJECT`; `make_warehouse` passa a usá-la. O protocolo `Warehouse` não expõe o cliente, então não serve como está.
  - `compare.py`: normaliza a saída das duas bases para os conjuntos da tabela acima e devolve a diferença.
- **CLI:** `nexus graph init` (visões e grafo) e `nexus graph query q1|q2|q3|q4 [--engine mysql|bigquery|both] [opções]`, que imprime o resultado, o tempo, os bytes e, com `both`, se os conjuntos batem (exit 1 se não batem).
- **Benchmark:** `benchmarks/graph.py`, registrado no `REGISTRY` como `graph`, **fora** do `ORDER` do `all` (precisa de GCP). Antes de medir:
  1. confere que `nexus sync verify` passa para as tabelas do grafo e que `customers` tem a contagem do perfil `medium`, e se recusa a medir caso contrário. O `BenchSpec` do `graph` usa `needs_profile=False`: o `bench_state` só é escrito por `ensure_profile`, e passar por ele recarregaria o banco (apagando os alertas e dessincronizando o BigQuery) ou falharia com `DatabaseNotEmptyError` num banco carregado por `nexus seed`;
  2. confere que há alertas `circular_transfer` abertos para Q3.
- **Medição:** cada célula roda uma vez para aquecer e `--repeat` vezes medidas (o padrão do `nexus bench`, 5); o relatório usa a mediana. Uma célula que estoura no aquecimento não é repetida. No BigQuery, o tempo é o do job (`ended − started`), além do tempo de parede do cliente. No MySQL, o tempo de parede da consulta.
- **Matriz do benchmark 5:** Q1 e Q2 × profundidade 2..6 × janela de 1, 7 e 30 dias e o período inteiro × duas bases. A janela termina no fim do período do `medium`. Q3 (N = 1, 2, 3) e Q4 (profundidade 4) para 5 contas alertadas.

### Legibilidade

O relatório mostra os textos lado a lado e conta, para cada par: linhas não vazias, número de `JOIN`s ou padrões, e se a consulta precisa de estado acumulado à mão (caminho em string, `LOCATE`, profundidade). É uma métrica simples e declarada como tal, não uma nota.

### Preparo dos dados

Documentado no relatório e em `docs/gcp-setup.md`:

1. `nexus seed --profile medium` (já carregado da Fase 5, ou recarregado);
2. `nexus detect` no período inteiro, para haver alertas;
3. `nexus sync run --lag 0 --quiet-db` e `nexus sync verify`;
4. `nexus graph init`;
5. `nexus bench graph`.

Se o `medium` for recarregado, vale o `nexus sync init --recreate` da Fase 5.

### Testes

- **Sem GCP (CI):**
  - SQL de Q2, Q3 e Q4 contra MySQL real em grafos montados à mão nos testes (anel de 3, anel de 6, um anel que repete conta e não pode contar, par com transferência só `rejected`, conta de sistema no caminho, dispositivo compartilhado em cadeia de 2), com o resultado esperado escrito no teste.
  - Q1 SQL já é coberta pelos testes da regra; um teste garante que o benchmark usa o mesmo texto.
  - `compare.py`: normalização (rotação de anel, ordem dos conjuntos) e diferença.
  - DDL gerado: projeto e dataset vindos da configuração, nunca do padrão do `gcloud`.
- **Com GCP (marcador `bigquery`):** um dataset temporário com o perfil `tiny` sincronizado, `nexus graph init`, e as quatro perguntas nas duas bases com conjuntos iguais. Esse é o teste que prova que a GQL responde a mesma pergunta.
- **Teto de custo:** com `NEXUS_BQ_MAX_BYTES_BILLED=1`, uma consulta GQL é recusada (visto falhando uma vez, como na Fase 5).

### ADR-010

"Grafo sobre visões das tabelas sincronizadas". Registra:
- as duas arestas de transferência e por quê;
- visões em vez de tabelas derivadas;
- o recálculo pago a cada consulta (~40–50 MB de `transfers` no `medium`);
- a aproximação de janela de Q2;
- a ressalva de cobrança: o benchmark foi medido sob demanda em novembro de 2026, e a partir de 26/04/2027 o processamento de grafo pode exigir Enterprise; reproduzir pode deixar de ser gratuito.

## O que fica com o builder

- O texto exato das consultas GQL, incluindo como expressar "cada transferência posterior à anterior" e "anel dentro de `max_hours`" em Q1 (padrão quantificado com condição sobre a lista de arestas, ou um padrão por comprimento unidos). A forma que sair é dado do relatório de legibilidade.
- A forma das consultas SQL de Q2, Q3 e Q4 (CTE recursiva, no estilo da regra).
- Como o carregador lê os arquivos de consulta e como os parâmetros são passados em cada base.
- A ordem e o nome dos testes, o formato da tabela do relatório e o texto da conclusão, a partir dos números.
- O nome exato das visões e das propriedades, mantendo os nomes de nós e arestas da tabela acima.

## Critérios de pronto

- `nexus graph init` cria visões e grafo no projeto do Nexus, e rodar de novo não muda nada.
- As quatro perguntas devolvem os mesmos conjuntos nas duas bases no teste com GCP e no `medium`.
- `docs/results/bench-graph.md` com a matriz completa, custo total abaixo de 50 GiB cobrados e a conclusão.
- ADR-010 e README atualizados.
- `uv run poe check` verde sem GCP e com GCP.
