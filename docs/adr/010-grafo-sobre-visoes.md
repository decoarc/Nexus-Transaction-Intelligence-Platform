# ADR-010 — Grafo sobre visões das tabelas sincronizadas

**Status:** aceito · **Data:** 2026-11-26

## Contexto
A Fase 6 compara as CTEs recursivas do MySQL com GQL no BigQuery Graph (spec §5.4, §6 Módulo E, §9 item 5). O BigQuery já tem uma cópia das tabelas transacionais, que o sync incremental da Fase 5 mantém (ADR-007). O Property Graph precisa de tabelas de nós e de arestas. A pergunta é de onde elas vêm: das tabelas do sync como estão, de visões sobre elas ou de tabelas derivadas recriadas por um passo próprio. Duas perguntas do benchmark puxam em sentidos opostos. Q1, o anel temporal da regra `circular_transfer`, precisa de cada transferência com o seu instante, porque a ordem no tempo é o que define o anel. Q2, o anel estrutural, só precisa saber se um par de contas transferiu: uma aresta por transferência multiplicaria os caminhos sem mudar a resposta.

## Decisão
- **O grafo `nexus_graph` é criado por `nexus graph init`** (`src/nexus/graph/ddl.py`) direto sobre as tabelas do sync e sobre duas visões no mesmo dataset. O comando é idempotente (`CREATE OR REPLACE`).
- **Nós:** `Customer` (`customers`), `Account` (`accounts`, incluindo a conta de sistema, que as consultas excluem) e `Device` (`devices`).
- **Arestas:**
  - `Owns`: sobre `accounts`, de `customer_id` para `id`. A conta de sistema, sem cliente, não gera aresta, e o BigQuery aceita a chave nula.
  - `Uses`: sobre `account_devices`.
  - `SharesIdentifier`: sobre a visão `graph_shared_identifiers`, com um par de clientes por tipo de identificador e `customer_a < customer_b`. O GQL percorre a aresta nos dois sentidos com `-[]-`.
  - **Duas arestas de transferência.** A primeira é `Transfers`, uma por transferência, com `id`, `created_at`, `amount_cents` e `status`. É a que Q1 usa. A segunda é `TransfersTo`, sobre a visão `graph_transfer_pairs`: uma por par de contas, só `posted` e sem a conta de sistema, com `transfer_count`, `amount_cents`, `first_at` e `last_at`. É a que Q2, Q3 e o filtro de janela usam. A spec §5.4 fala só na agregada, mas ela apaga a ordem no tempo de que Q1 precisa.
- **Visões, não tabelas derivadas.** O grafo é sempre o último sync, sem passo extra, sem armazenamento extra e sem risco de um refresh esquecido deixar o grafo defasado.
- **Janela de Q2 pelos atributos da aresta.** Visão não tem parâmetro, então `graph_transfer_pairs` agrega o período inteiro. Um par entra na janela se `last_at >= início` e `first_at < fim`. O SQL de Q2 usa exatamente a mesma definição, para as duas bases responderem a mesma pergunta.

## Consequências
- **Cada consulta GQL recalcula as visões, e isso é pago.** No `medium`, Q1 processou cerca de 43 MB e Q2 cerca de 35 MB por execução. O cobrado ficou em 60 MiB por consulta, porque o BigQuery cobra no mínimo 10 MB por tabela lida. O benchmark inteiro cobrou cerca de 17 GiB (`docs/results/bench-graph.md`). Isso cabe no teto de 50 GiB, mas não é de graça.
- **A janela de Q2 é uma aproximação.** Um par com transferências dentro e fora da janela entra inteiro. Para o benchmark isso não importa, porque as duas bases medem a mesma definição, mas não é "anéis formados só por transferências da janela". Q1, sobre `Transfers`, é exata.
- **O GQL do BigQuery impôs formas que o relatório mostra como estão:**
  - Quantificadores não aceitam expressões e não aceitam união de caminhos. Por isso Q4 anda por `Uses|Owns|SharesIdentifier` com um limite de 3 arestas por ligação, montado por `render()`, e filtra a sequência de rótulos por expressão regular.
  - Não há como exigir uma condição entre arestas consecutivas. Por isso Q1 confere a ordem no tempo depois de expandir o caminho, sobre `EDGES(p)`.
  - Q4 usa o modo de caminho WALK, porque ACYCLIC e TRAIL perdiam contas alcançadas por ligações de identificador encadeadas.
- **A ressalva de cobrança.** O benchmark foi medido em novembro de 2026, sob demanda. O BigQuery Graph é GA desde 31/08/2026 e o GQL é cobrado sob demanda desde 06/11/2026. A partir de 26/04/2027, o processamento de grafo pode passar a exigir a edição Enterprise. Reproduzir este benchmark pode deixar de ser possível no modo sob demanda, ou ficar mais caro.
- **Mudar o schema de uma tabela sincronizada exige revisar o grafo.** As visões e o `CREATE PROPERTY GRAPH` nomeiam colunas. Depois de um `nexus sync init --recreate`, é preciso rodar `nexus graph init` de novo.

## Alternativas consideradas
- **Tabelas derivadas recriadas por `nexus graph refresh`:** as consultas leriam menos bytes, mas haveria um passo que pode ficar defasado do sync, mais tabelas e uma releitura completa a cada refresh. Na escala do `medium`, o ganho não aparece.
- **Só a aresta agregada `TransfersTo`, como diz a spec:** Q1 deixaria de ser a pergunta da regra, porque a agregação apaga a ordem no tempo.
- **Só a aresta por transferência `Transfers`:** Q2 e Q3 percorreriam todas as transferências de cada par, o que multiplica os caminhos sem mudar os nós alcançados.
- **Pares de contas pré-calculados também no MySQL:** mexeria no schema transacional só para o benchmark, contra o ADR-001.
