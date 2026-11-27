# Benchmark — CTE recursiva × GQL

As mesmas quatro perguntas de grafo foram feitas ao MySQL, com CTE recursiva, e ao BigQuery Graph, com GQL, sobre o mesmo dado: o perfil `medium`, com 1,06M de transferências, sincronizado pela Fase 5. O modelo do grafo está no [ADR-010](../adr/010-grafo-sobre-visoes.md). Os números abaixo são da seção "Perfil medium". O texto desta conclusão é escrito à mão; o comando reescreve só a seção do perfil.

## Conclusão

**As duas bases responderam a mesma coisa.** Das 60 células, 58 terminaram nas duas bases, e todas as 58 deram conjuntos iguais, de 0 a 33.806 elementos. Nenhuma deu diferente. 17 dessas 58 deram vazio nas duas bases: 4 de Q1 e 13 de Q2, nas janelas curtas e nas profundidades sem anel. Por isso a suíte de equivalência no `tiny` exige resultado não vazio onde o `tiny` garante dados, para que "igual" não seja só dois vazios. As 2 células que não terminaram estouraram o teto de 120 s em uma das bases, uma em cada lado. É essa conferência que dá sentido aos tempos.

**Base dos tempos.** A comparação usa o tempo de job do BigQuery (o que o serviço gasta na consulta) contra o tempo de parede do MySQL (do envio ao último resultado no cliente). A parede do BigQuery soma cerca de 1–1,5 s a cada job, e 2,1–2,9 s em Q3 com 3 saltos, que baixa 25–34 mil linhas. Por isso, nas células curtas, a ordem pode virar quando se compara parede com parede. A tabela diz quando isso acontece.

**Nenhuma das duas vence sempre. Depende da pergunta:**

| Pergunta | Quem vence | Por quê |
| --- | --- | --- |
| Q1, anel temporal (a regra) | Depende da janela e da profundidade. **MySQL** em 1 dia, na profundidade 6 e na 5 do período inteiro. **BigQuery** em 30 dias (prof. 2–5) e no período inteiro (prof. 2–4). Em 7 dias empata: o BigQuery vence pelo job, o MySQL pela parede. | Pelo job, o BigQuery vence 12 das 20 células; pela parede, 7. Com 1 dia, o MySQL leva 0,2–0,3 s e o BigQuery 0,5–0,8 s de job, ou 1,6–2,1 s de parede. Com 7 dias, o MySQL leva 0,8–1,0 s e o BigQuery 0,5–0,9 s de job, ou 1,6–1,9 s de parede. Com 30 dias, até a profundidade 5, o MySQL leva 2,3–3,8 s e o BigQuery 0,7–1,7 s de job, ou 1,9–2,8 s de parede; na 6, o BigQuery vai a 5,1 s e o MySQL fica em 3,2 s. No período inteiro, o MySQL fica em 7–11 s em qualquer profundidade, porque a CTE só estende o caminho com uma transferência posterior e dentro de 72 h, e isso poda a árvore a cada passo. O GQL não tem como dizer "esta aresta depois da anterior" dentro do quantificador. Ele expande todos os caminhos simples e só filtra a ordem no tempo no fim. Até a profundidade 4, o BigQuery ainda ganha no período inteiro (0,7–2,1 s de job, 2,0–3,4 s de parede), mas sobe para 12,7 s na profundidade 5 e passa de 120 s na 6, onde o MySQL leva 10,6 s. |
| Q2, anel estrutural | **BigQuery** pelo job | O GQL fica em 0,7–2,0 s de job em todas as profundidades e janelas. O MySQL fica em 2,2–4,2 s até a profundidade 4, mas vai a 21,7 s na profundidade 5 do período inteiro e passa de 120 s na 6. Sem a ordem no tempo para podar, a CTE carrega o caminho numa string e testa repetição com `LOCATE`, e o número de caminhos explode. Pela parede, o MySQL vence 6 células curtas (profundidades 4 a 6, em 1 e 7 dias), por até 0,4 s. |
| Q3, vizinhança em 1–3 saltos | **BigQuery** (1,5–10x) | O BigQuery leva 1,4–9,5 s de job, crescendo com os saltos. O MySQL fica em 12,6–16,1 s, quase igual em 1, 2 ou 3 saltos, porque o custo é materializar a CTE `edges` (as transferências nos dois sentidos, as posses, os dispositivos e os identificadores, com `UNION DISTINCT`) antes do primeiro salto. Pela parede, o BigQuery também vence em todas as células. |
| Q4, componente por dispositivo e identificador | **MySQL** (8–12x) | O MySQL leva 0,6–0,8 s e o BigQuery 5,4–7,5 s. O GQL do BigQuery não aceita união de padrões dentro de um quantificador, então a consulta anda até 12 arestas `Uses\|Owns\|SharesIdentifier` em modo WALK e só depois descarta, por expressão regular sobre os rótulos, os caminhos que não são cadeias de ligações. A CTE junta as ligações prontas, uma por passo. |

**Onde a GQL perde:**
- **Quando a poda depende de comparar arestas consecutivas.** É o caso de Q1, justamente a pergunta da regra de produção, nas janelas longas com profundidade alta. O GQL do BigQuery não tem essa condição dentro do quantificador.
- **Quando o padrão é uma união de caminhos repetida,** como em Q4.
- **Em consultas pequenas e frequentes.** Cada consulta GQL paga cerca de 1–1,5 s de parede além do job (até ~3 s com resultados grandes), e a cobrança mínima de 10 MB por tabela lida deixa cada execução em 60 MiB, mesmo quando processa 1,8 MB.
- **No contorno da linguagem, que tem custo de leitura.** Q1 filtra a ordem com `EDGES(p)` e `UNNEST`, Q4 monta uma string de rótulos e usa uma expressão regular, e o limite de arestas de Q4 entra por `render()`, porque o quantificador não aceita expressão.

**Onde a GQL ganha:**
- **Nas perguntas puramente estruturais,** Q2 e Q3, em que o MySQL não tem uma condição barata para podar.
- **Em Q1 com janela média e profundidade rasa:** 30 dias até a profundidade 5 e o período inteiro até a 4, também pela parede.
- **Na legibilidade:** 8–16 linhas contra 27–36, sem estado de caminho escrito à mão. Q3 é um `ANY SHORTEST` de 8 linhas, contra 36 linhas de SQL, com sete `UNION DISTINCT`, seis só na lista de arestas.

**Para o Nexus,** a regra `circular_transfer` fica no MySQL. A regra busca anéis de 3 a 6 transferências em 72 h sobre o período detectado, então a consulta dela inclui os caminhos de 6 arestas. Na profundidade 6 do período inteiro, o MySQL leva 10,6 s e o GQL passa de 120 s. Nas profundidades rasas, o BigQuery é mais rápido, mas a regra não roda só nelas. A CTE também não depende de GCP. O grafo no BigQuery serve à investigação, ou seja, vizinhança e anéis estruturais em torno de uma conta alertada, sem carga no banco transacional.

**Custo:** 17,3 GiB cobrados em cerca de 300 execuções GQL da matriz, cerca de 1,7% da camada gratuita mensal de 1 TiB, medido sob demanda em novembro de 2026. O total não conta as 7 conferências de checksum do preflight, cada uma limitada por `maximum_bytes_billed`. A partir de 26/04/2027, o processamento de grafo do BigQuery pode exigir a edição Enterprise ([ADR-010](../adr/010-grafo-sobre-visoes.md)).

### Ressalvas
- **Uma máquina só:** um notebook com 22 CPUs e 32 GB e o MySQL no Docker Desktop (o cabeçalho diz "não informada" porque a rodada não passou `NEXUS_BENCH_HOST_RAM_GB`), contra o BigQuery sob demanda, com slots compartilhados. Os tempos do BigQuery variam com a carga do serviço.
- **O MySQL é sensível ao buffer pool.** Numa rodada descartada com o padrão de 0,12 GiB (o banco tem 626 MB), Q3 passou de 120 s em todas as contas, e Q1 no período inteiro ficou em 13–28 s. Os números acima usam 4 GiB, como os outros benchmarks.
- **Outra rodada também foi descartada.** Nela, as janelas de 1, 7 e 30 dias terminavam em 23/11/2026, por causa de 20 transferências avulsas do teste de fumaça da Fase 5, e mediam uma cauda vazia. O benchmark agora usa o período do perfil (90 dias a partir de 01/01/2026) recortado pelos dados.
- **A janela de Q2 é uma aproximação, a mesma nas duas bases.** Um par entra se tiver alguma transferência na janela, mas a aresta agrega o período inteiro ([ADR-010](../adr/010-grafo-sobre-visoes.md)).
- **Q3 e Q4 partem de 5 contas alertadas cada uma.** Q2 parte de 20 sementes. São amostras, não o grafo inteiro.

## Como reproduzir

Veja [docs/gcp-setup.md](../gcp-setup.md), seção 8. Com o `medium` carregado, os alertas detectados, tudo sincronizado e `nexus graph init` feito:

```bash
NEXUS_BENCH_HOST_RAM_GB=32 uv run nexus bench graph --profile medium --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
```

O benchmark só roda no perfil `medium`; outro `--profile` é recusado antes de qualquer consulta ao BigQuery.

<!-- profile:medium -->
## Perfil medium

| Item | Valor |
| --- | --- |
| MySQL | 8.4.13 |
| Buffer pool | 4.00 GiB (ajustado para 4294967296 bytes (4.00 GiB)) |
| transfers | 1064736 |
| ledger_entries | 1974140 |
| accounts | 59954 |
| Host | Windows-11-10.0.26200-SP0 Intel64 Family 6 Model 170 Stepping 4, GenuineIntel |
| CPUs | 22 |
| RAM (GB) | não informada |
| Commit | 6d6a90b |
| Data | 2026-11-26 |

Período medido: 2026-01-01 00:00:04 a 2026-04-01 00:00:00 (perfil medium, 90 dias); transferências fora dele não entram em Q1 e Q2. Q1 usa `min_length = max_length = profundidade`, `hours = 72` e `lookback = início − 72 h`. Tempos são medianas de `--repeat` execuções (MySQL: 1 aquecimento antes; BigQuery: sem aquecimento e sem cache). Célula com erro não é repetida e fica "sem comparação".

### 1. Legibilidade

| Pergunta | Texto | Linhas | JOINs / arestas | Recursiva | Estado de caminho à mão |
| --- | --- | --- | --- | --- | --- |
| Q1 | SQL (CTE recursiva) | 29 | 1 | sim | sim |
| Q1 | GQL | 16 | 1 | não | não |
| Q2 | SQL (CTE recursiva) | 33 | 1 | sim | sim |
| Q2 | GQL | 11 | 1 | não | não |
| Q3 | SQL (CTE recursiva) | 36 | 2 | sim | não |
| Q3 | GQL | 8 | 1 | não | não |
| Q4 | SQL (CTE recursiva) | 27 | 5 | sim | não |
| Q4 | GQL | 13 | 1 | não | não |

### 2. Q1 e Q2 por profundidade e janela

Sementes de Q2 (20): 2960, 5328, 2006, 3211, 13233, 19795, 10456, 10719, 9826, 1819, 41917, 7303, 1641, 48610, 18035, 16060, 14639, 9151, 48277, 6724.

| Pergunta | Prof. | Janela / conta | MySQL (s) | BigQuery job (s) | BigQuery parede (s) | Bytes processados | Bytes cobrados | Comparação |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Q1 | 2 | 1 dia | 0.239 | 0.512 | 1.739 | 1796092 | 62914560 | igual (1) |
| Q1 | 2 | 7 dias | 0.781 | 0.537 | 1.810 | 4486796 | 62914560 | igual (2) |
| Q1 | 2 | 30 dias | 2.320 | 0.671 | 1.944 | 14785566 | 62914560 | igual (4) |
| Q1 | 2 | período inteiro | 6.859 | 0.715 | 2.005 | 42743972 | 62914560 | igual (10) |
| Q1 | 3 | 1 dia | 0.309 | 0.532 | 1.612 | 1796092 | 62914560 | igual (0) |
| Q1 | 3 | 7 dias | 0.903 | 0.619 | 1.586 | 4486796 | 62914560 | igual (2) |
| Q1 | 3 | 30 dias | 3.501 | 0.806 | 1.957 | 14785566 | 62914560 | igual (3) |
| Q1 | 3 | período inteiro | 10.450 | 0.965 | 2.257 | 42743972 | 62914560 | igual (10) |
| Q1 | 4 | 1 dia | 0.328 | 0.694 | 1.907 | 1796092 | 62914560 | igual (1) |
| Q1 | 4 | 7 dias | 1.031 | 0.705 | 1.844 | 4486796 | 62914560 | igual (1) |
| Q1 | 4 | 30 dias | 3.772 | 1.064 | 2.340 | 14785566 | 62914560 | igual (4) |
| Q1 | 4 | período inteiro | 10.307 | 2.088 | 3.388 | 42743972 | 62914560 | igual (10) |
| Q1 | 5 | 1 dia | 0.316 | 0.783 | 2.057 | 1796092 | 62914560 | igual (1) |
| Q1 | 5 | 7 dias | 1.029 | 0.853 | 1.901 | 4486796 | 62914560 | igual (2) |
| Q1 | 5 | 30 dias | 3.578 | 1.675 | 2.812 | 14785566 | 62914560 | igual (4) |
| Q1 | 5 | período inteiro | 10.494 | 12.704 | 13.992 | 42743972 | 62914560 | igual (18) |
| Q1 | 6 | 1 dia | 0.292 | 0.819 | 1.863 | 1796092 | 62914560 | igual (0) |
| Q1 | 6 | 7 dias | 0.954 | 0.814 | 1.792 | 4486796 | 62914560 | igual (0) |
| Q1 | 6 | 30 dias | 3.248 | 5.081 | 6.265 | 14785566 | 62914560 | igual (0) |
| Q1 | 6 | período inteiro | 10.571 | > 120 s | > 120 s | 0 | 42743972 | sem comparação |
| Q2 | 2 | 1 dia | 2.487 | 0.896 | 1.887 | 34706516 | 62914560 | igual (0) |
| Q2 | 2 | 7 dias | 2.511 | 0.993 | 2.196 | 34706516 | 62914560 | igual (0) |
| Q2 | 2 | 30 dias | 2.978 | 0.893 | 1.965 | 34706516 | 62914560 | igual (0) |
| Q2 | 2 | período inteiro | 3.692 | 0.744 | 1.774 | 34706516 | 62914560 | igual (0) |
| Q2 | 3 | 1 dia | 2.280 | 1.039 | 2.071 | 34706516 | 62914560 | igual (0) |
| Q2 | 3 | 7 dias | 2.322 | 1.234 | 2.286 | 34706516 | 62914560 | igual (0) |
| Q2 | 3 | 30 dias | 2.685 | 1.038 | 2.003 | 34706516 | 62914560 | igual (0) |
| Q2 | 3 | período inteiro | 3.194 | 1.211 | 2.201 | 34706516 | 62914560 | igual (2) |
| Q2 | 4 | 1 dia | 2.261 | 1.339 | 2.449 | 34706516 | 62914560 | igual (0) |
| Q2 | 4 | 7 dias | 2.265 | 1.304 | 2.481 | 34706516 | 62914560 | igual (0) |
| Q2 | 4 | 30 dias | 2.546 | 1.430 | 2.526 | 34706516 | 62914560 | igual (1) |
| Q2 | 4 | período inteiro | 4.213 | 1.489 | 2.542 | 34706516 | 62914560 | igual (25) |
| Q2 | 5 | 1 dia | 2.204 | 1.393 | 2.464 | 34706516 | 62914560 | igual (0) |
| Q2 | 5 | 7 dias | 2.299 | 1.477 | 2.718 | 34706516 | 62914560 | igual (0) |
| Q2 | 5 | 30 dias | 2.702 | 1.449 | 2.681 | 34706516 | 62914560 | igual (1) |
| Q2 | 5 | período inteiro | 21.689 | 1.510 | 2.889 | 34706516 | 62914560 | igual (321) |
| Q2 | 6 | 1 dia | 2.508 | 1.555 | 2.805 | 34706516 | 62914560 | igual (0) |
| Q2 | 6 | 7 dias | 2.775 | 1.854 | 3.049 | 34706516 | 62914560 | igual (0) |
| Q2 | 6 | 30 dias | 3.668 | 1.726 | 3.042 | 34706516 | 62914560 | igual (6) |
| Q2 | 6 | período inteiro | > 120 s | 1.994 | 3.412 | 34706516 | 62914560 | sem comparação |

### 3. Q3 (saltos 1 a 3) e Q4 (profundidade 4)

| Pergunta | Prof. | Janela / conta | MySQL (s) | BigQuery job (s) | BigQuery parede (s) | Bytes processados | Bytes cobrados | Comparação |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Q3 | 1 | conta 42 | 14.699 | 1.669 | 2.906 | 45703588 | 62914560 | igual (45) |
| Q3 | 2 | conta 42 | 14.663 | 4.864 | 6.267 | 53162849 | 62914560 | igual (1485) |
| Q3 | 3 | conta 42 | 14.227 | 7.627 | 10.351 | 53162849 | 62914560 | igual (33806) |
| Q3 | 1 | conta 916 | 13.849 | 1.376 | 2.824 | 45703588 | 62914560 | igual (41) |
| Q3 | 2 | conta 916 | 13.925 | 4.439 | 5.893 | 53162849 | 62914560 | igual (1336) |
| Q3 | 3 | conta 916 | 14.753 | 9.452 | 11.950 | 53162849 | 62914560 | igual (31269) |
| Q3 | 1 | conta 1091 | 14.315 | 1.641 | 2.937 | 45703588 | 62914560 | igual (37) |
| Q3 | 2 | conta 1091 | 13.393 | 4.727 | 5.897 | 53162849 | 62914560 | igual (1148) |
| Q3 | 3 | conta 1091 | 14.548 | 8.001 | 10.142 | 53162849 | 62914560 | igual (27754) |
| Q3 | 1 | conta 1214 | 16.118 | 1.715 | 3.008 | 45703588 | 62914560 | igual (35) |
| Q3 | 2 | conta 1214 | 14.099 | 4.843 | 6.418 | 53162849 | 62914560 | igual (1053) |
| Q3 | 3 | conta 1214 | 14.408 | 8.177 | 10.522 | 53162849 | 62914560 | igual (26053) |
| Q3 | 1 | conta 1252 | 12.580 | 1.928 | 3.350 | 45703588 | 62914560 | igual (33) |
| Q3 | 2 | conta 1252 | 15.157 | 3.982 | 5.549 | 53162849 | 62914560 | igual (1004) |
| Q3 | 3 | conta 1252 | 14.105 | 7.724 | 10.614 | 53162849 | 62914560 | igual (24835) |
| Q4 | 4 | conta 77 | 0.592 | 6.847 | 8.714 | 9890501 | 62914560 | igual (4) |
| Q4 | 4 | conta 88 | 0.775 | 6.336 | 7.724 | 9890501 | 62914560 | igual (3) |
| Q4 | 4 | conta 231 | 0.610 | 6.464 | 7.970 | 9890501 | 62914560 | igual (3) |
| Q4 | 4 | conta 240 | 0.664 | 7.528 | 8.925 | 9890501 | 62914560 | igual (8) |
| Q4 | 4 | conta 287 | 0.596 | 5.411 | 6.890 | 9890501 | 62914560 | igual (5) |

### 4. Totais

| Item | Valor |
| --- | --- |
| Bytes cobrados (BigQuery) | 18602539172 (17.325 GiB) |
| Teto de custo | 53687091200 (50 GiB) |
| Células "sem comparação" | 2 |
| Células "diferente" | 0 |
| Células medidas | 60 |

Células BigQuery que falharam (timeout, teto de bytes ou erro) entram no total como max(bytes cobrados reportados, estimativa do dry run).

### 5. Texto das consultas

#### Q1 — GQL

```sql
-- Anel temporal: transferências posted que saem de `a` e voltam a `a`, sem repetir conta.
-- A condição entre transferências consecutivas (cada uma depois da anterior) não cabe
-- dentro do quantificador: é verificada depois, sobre a lista ordenada EDGES(p).
GRAPH nexus_graph
MATCH p = (a:Account WHERE a.id <> @sys)
          (-[t:Transfers WHERE t.status = 'posted'
                           AND t.created_at >= @lookback AND t.created_at < @end]->
           (n:Account WHERE n.id <> @sys)){@min_length, @max_length}
          (a)
WHERE IS_SIMPLE(p)
LET es = EDGES(p), opened_at = MIN(t.created_at), closed_at = MAX(t.created_at)
FILTER closed_at >= @start
   AND closed_at <= TIMESTAMP_ADD(opened_at, INTERVAL @hours HOUR)
   AND (SELECT LOGICAL_AND(es[OFFSET(i)].created_at > es[OFFSET(i - 1)].created_at)
        FROM UNNEST(GENERATE_ARRAY(1, ARRAY_LENGTH(es) - 1)) AS i)
RETURN a.id AS origin, closed_at, ARRAY_LENGTH(es) AS depth,
       ARRAY(SELECT x.id FROM UNNEST(NODES(p)) AS x WITH OFFSET AS o ORDER BY o) AS accounts,
       ARRAY(SELECT e.id FROM UNNEST(es) AS e WITH OFFSET AS o ORDER BY o) AS transfer_ids
ORDER BY closed_at, origin
```

#### Q1 — SQL

```sql

WITH RECURSIVE paths (origin, current, started_at, last_at, depth, accounts, transfer_ids, closed)
AS (
    SELECT t.source_account_id, t.destination_account_id, t.created_at, t.created_at, 1,
           CAST(CONCAT(',', t.source_account_id, ',', t.destination_account_id, ',') AS CHAR(512)),
           CAST(t.id AS CHAR(512)), 0
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys AND t.created_at >= :lookback AND t.created_at < :end
    UNION ALL
    SELECT p.origin, t.destination_account_id, p.started_at, t.created_at, p.depth + 1,
           CONCAT(p.accounts, t.destination_account_id, ','),
           CONCAT(p.transfer_ids, ',', t.id),
           t.destination_account_id = p.origin
    FROM paths p
    JOIN transfers t ON t.source_account_id = p.current
    WHERE p.closed = 0 AND p.depth < :max_length
      AND t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
      AND t.created_at > p.last_at
      AND t.created_at <= p.started_at + INTERVAL :hours HOUR
      AND t.created_at < :end
      AND (
          t.destination_account_id = p.origin
          OR (p.depth + 1 < :max_length
              AND LOCATE(CONCAT(',', t.destination_account_id, ','), p.accounts) = 0)
      )
)
SELECT origin, last_at AS closed_at, depth, accounts, transfer_ids
FROM paths
WHERE closed = 1 AND depth >= :min_length AND last_at >= :start
ORDER BY closed_at, origin
```

#### Q2 — GQL

```sql
-- Anel estrutural: exatamente @k pares TransfersTo (já sem rejected e sem a conta de
-- sistema) ativos na janela, saindo da semente e voltando a ela sem repetir conta.
GRAPH nexus_graph
MATCH p = (s:Account WHERE s.id IN UNNEST(@seeds))
          (-[e:TransfersTo WHERE e.last_at >= @start AND e.first_at < @end]->
           (n:Account WHERE n.id <> @sys)){@k}
          (s)
WHERE IS_SIMPLE(p)
LET ns = NODES(p)
RETURN s.id AS origin, ARRAY_LENGTH(e) AS depth,
       ARRAY(SELECT x.id FROM UNNEST(ns) AS x WITH OFFSET AS o WHERE o < @k ORDER BY o)
         AS accounts
ORDER BY origin
```

#### Q2 — SQL

```sql
WITH RECURSIVE pairs (src, dst)
AS (
    -- mesma definição da visão graph_transfer_pairs: o par existe na janela se
    -- last_at >= :start e first_at < :end, agregando TODAS as transferências posted do par
    SELECT t.source_account_id, t.destination_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    GROUP BY t.source_account_id, t.destination_account_id
    HAVING MAX(t.created_at) >= :start AND MIN(t.created_at) < :end
),
paths (origin, current, depth, accounts, closed)
AS (
    SELECT pr.src, pr.dst, 1,
           CAST(IF(pr.dst = pr.src, CONCAT(',', pr.src, ','),
                   CONCAT(',', pr.src, ',', pr.dst, ',')) AS CHAR(512)),
           pr.dst = pr.src
    FROM pairs pr
    WHERE pr.src IN :seeds
    UNION ALL
    SELECT p.origin, pr.dst, p.depth + 1,
           IF(pr.dst = p.origin, p.accounts, CONCAT(p.accounts, pr.dst, ',')),
           pr.dst = p.origin
    FROM paths p
    JOIN pairs pr ON pr.src = p.current
    WHERE p.closed = 0 AND p.depth < :k
      AND (
          (pr.dst = p.origin AND p.depth + 1 = :k)
          OR (p.depth + 1 < :k
              AND LOCATE(CONCAT(',', pr.dst, ','), p.accounts) = 0)
      )
)
SELECT origin, depth, accounts
FROM paths
WHERE closed = 1 AND depth = :k
ORDER BY origin, accounts
```

#### Q3 — GQL

```sql
-- Vizinhança: o caminho mais curto até cada nó em até @hops arestas, nos dois sentidos, por
-- TransfersTo, Owns, Uses e SharesIdentifier. A própria conta entra com distância 0.
GRAPH nexus_graph
MATCH ANY SHORTEST (a:Account WHERE a.id = @account_id)
      -[e:TransfersTo|Owns|Uses|SharesIdentifier]-{1, @hops}(x)
WHERE x <> a
RETURN LABELS(x)[OFFSET(0)] AS node_type, x.id AS node_id, ARRAY_LENGTH(e) AS distance
UNION ALL
MATCH (a:Account WHERE a.id = @account_id)
RETURN 'Account' AS node_type, a.id AS node_id, 0 AS distance
```

#### Q3 — SQL

```sql
WITH RECURSIVE edges (a_type, a_id, b_type, b_id)
AS (
    -- TransfersTo (visão graph_transfer_pairs): pares posted sem a conta de sistema, nos dois sentidos
    SELECT 'Account', t.source_account_id, 'Account', t.destination_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    UNION DISTINCT
    SELECT 'Account', t.destination_account_id, 'Account', t.source_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    -- Owns: conta <-> cliente (só customer_id não nulo)
    UNION DISTINCT
    SELECT 'Account', a.id, 'Customer', a.customer_id FROM accounts a WHERE a.customer_id IS NOT NULL
    UNION DISTINCT
    SELECT 'Customer', a.customer_id, 'Account', a.id FROM accounts a WHERE a.customer_id IS NOT NULL
    -- Uses: conta <-> dispositivo
    UNION DISTINCT
    SELECT 'Account', ad.account_id, 'Device', ad.device_id FROM account_devices ad
    UNION DISTINCT
    SELECT 'Device', ad.device_id, 'Account', ad.account_id FROM account_devices ad
    -- SharesIdentifier: cliente <-> cliente com o mesmo (type, value_hash), nos dois sentidos
    UNION DISTINCT
    SELECT 'Customer', i1.customer_id, 'Customer', i2.customer_id
    FROM customer_identifiers i1
    JOIN customer_identifiers i2
      ON i1.type = i2.type AND i1.value_hash = i2.value_hash AND i1.customer_id <> i2.customer_id
),
reached (node_type, node_id, distance)
AS (
    -- só se a conta existe (como o MATCH do GQL): conta inexistente devolve nada
    SELECT CAST('Account' AS CHAR(16)), a.id, 0 FROM accounts a WHERE a.id = :account_id
    UNION DISTINCT
    SELECT e.b_type, e.b_id, r.distance + 1
    FROM reached r
    JOIN edges e ON e.a_type = r.node_type AND e.a_id = r.node_id
    WHERE r.distance < :hops
)
SELECT node_type, node_id, MIN(distance) AS distance
FROM reached
GROUP BY node_type, node_id
ORDER BY distance, node_type, node_id
```

#### Q4 — GQL (depth = 4)

```sql
-- Componente por dispositivo/identificador. O GQL do BigQuery não tem união de caminhos
-- dentro de um quantificador, então o padrão anda por arestas Uses/Owns/SharesIdentifier e
-- a sequência de rótulos dos nós precisa ser feita só de ligações conta-dispositivo-conta
-- (A D A) e conta-cliente-cliente-conta (A C C A). Profundidade = número de ligações.
-- O caminho é WALK (o padrão): duas ligações por identificador seguidas passam duas vezes
-- pelo cliente do meio e pela aresta Owns da conta dele (A C X A1 X C' A), e duas contas do
-- mesmo cliente se alcançam por um parceiro (A0 C X A1 X C A0'); ACYCLIC e TRAIL perderiam
-- essas contas, que o SQL alcança.
-- O limite em arestas (3 por ligação) entra por render(), que aplica str.format ao arquivo
-- INTEIRO: chaves literais do GQL precisam ser escritas dobradas ({ e }).
GRAPH nexus_graph
MATCH p = (a:Account WHERE a.id = @account_id)
          -[:Uses|Owns|SharesIdentifier]-{1, 12}(b:Account)
LET kinds = ARRAY_TO_STRING(ARRAY(
      SELECT IF(x.id = @sys AND LABELS(x)[OFFSET(0)] = 'Account', 'X',
                SUBSTR(LABELS(x)[OFFSET(0)], 1, 1))
      FROM UNNEST(NODES(p)) AS x WITH OFFSET AS o ORDER BY o), '')
FILTER REGEXP_CONTAINS(kinds, r'^A(DA|CCA)+$')
   AND LENGTH(kinds) - LENGTH(REPLACE(kinds, 'A', '')) - 1 <= @depth
RETURN DISTINCT b.id AS account_id
UNION DISTINCT
MATCH (a:Account WHERE a.id = @account_id)
RETURN a.id AS account_id
```

#### Q4 — SQL

```sql
WITH RECURSIVE links (a_id, b_id)
AS (
    -- Account-Device-Account (2 arestas = 1 ligação)
    SELECT x.account_id, y.account_id
    FROM account_devices x
    JOIN account_devices y ON y.device_id = x.device_id AND y.account_id <> x.account_id
    WHERE x.account_id <> :sys AND y.account_id <> :sys
    -- Account-Customer-SharesIdentifier-Customer-Account (3 arestas = 1 ligação);
    -- duas contas do MESMO cliente não se ligam por aqui (i1.customer_id <> i2.customer_id)
    UNION DISTINCT
    SELECT a.id, b.id
    FROM customer_identifiers i1
    JOIN customer_identifiers i2
      ON i1.type = i2.type AND i1.value_hash = i2.value_hash AND i1.customer_id <> i2.customer_id
    JOIN accounts a ON a.customer_id = i1.customer_id
    JOIN accounts b ON b.customer_id = i2.customer_id
    WHERE a.id <> :sys AND b.id <> :sys
),
reached (account_id, depth)
AS (
    -- só se a conta existe (como o MATCH do GQL): conta inexistente devolve nada
    SELECT a.id, 0 FROM accounts a WHERE a.id = :account_id
    UNION DISTINCT
    SELECT l.b_id, r.depth + 1
    FROM reached r
    JOIN links l ON l.a_id = r.account_id
    WHERE r.depth < :depth
)
SELECT DISTINCT account_id
FROM reached
ORDER BY account_id
```
<!-- /profile:medium -->
