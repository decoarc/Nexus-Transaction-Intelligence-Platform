# Benchmarks — resumo

Os testes rodaram em dois perfis, os dois com MySQL 8.4 e buffer pool de 4 GiB:
- **`medium`:** 50 000 clientes, 90 dias, 1,06M de transferências e 1,97M de partidas.
- **`large`:** 300 000 clientes, 180 dias, 10,4M de transferências e 19,1M de partidas.

A máquina foi um notebook com Windows 11, 22 CPUs e 32 GB, com o MySQL no Docker Desktop. Cada relatório traz o ambiente, todas as repetições (mediana, p95, mínimo e máximo) e os `EXPLAIN ANALYZE`.

| Benchmark | Pergunta | `medium` (1M) | `large` (10M) | Relatório |
| --- | --- | --- | --- | --- |
| 1. Índices | Quanto os índices compostos valem nas consultas reais da API e das regras? | Extrato e transferências da conta no período: ~1 ms com índice, 135–270 ms sem (150–250x). | Os mesmos ~1–2 ms com índice. Sem índice, 0,7–2,7 s (800–1 650x): o custo sem índice cresce com a tabela, o com índice não. | [bench-index.md](bench-index.md) |
| 1. Índices: onde não ajudam | Há índice que não serve à consulta que deveria servir? | `janela_envios` (1,1x) e `contas_por_dispositivo` (1,0x): o índice escondido não entra no plano. A janela lê o período pelo índice de data, e a regra de dispositivo varre todas as contas (~400 ms). | Mesmo resultado (0,9x e 1,0x). A regra de dispositivo vai a ~4,3 s, crescendo 10x com 6x mais clientes, porque varre todas as contas. | [bench-index.md](bench-index.md) |
| 2. Keyset × OFFSET | Quanto custa paginar fundo? | Na profundidade 1.000.000, keyset leva 2,4 ms e OFFSET 121 ms (50x). | Na profundidade 5.000.000, keyset leva 1,2 ms e OFFSET 461 ms (399x). O keyset fica constante, e o OFFSET cresce com a profundidade. | [bench-pagination.md](bench-pagination.md) |
| 2. Keyset × OFFSET: extrato | E no extrato de uma conta? | Até a profundidade 1.000, não há diferença. | Até a profundidade 1.000, não há diferença, mesmo na conta com 365 mil partidas. O benchmark não mede páginas mais fundas do extrato. | [bench-pagination.md](bench-pagination.md) |
| 3. Carga em massa | Qual estratégia carrega o dataset? | `LOAD DATA` 49 s, `executemany` em lotes 99 s (2x), sem checagens 40 s. Inserts individuais com commit: ~6 h (extrapolado). | `LOAD DATA` 13 min, `executemany` 20 min (1,6x), sem checagens 11 min. Inserts individuais: ~74 h (extrapolado). Execução única. | [bench-load.md](bench-load.md) |
| 4. Concorrência | Qual a vazão de transferências e quanto deadlock há? | A vazão satura em 16 threads: ~229/s com contas espalhadas e ~147/s com contas quentes. Zero deadlocks e zero lock wait timeouts. | ~215/s com contas espalhadas e ~149/s com contas quentes, com p95 de 515 ms em 32 threads. Zero deadlocks e zero timeouts, e o ledger fechou sem violações. | [bench-concurrency.md](bench-concurrency.md) |
| Particionamento × FKs | Vale trocar as FKs por partição mensal? | A partição vence na soma de um mês (2,3x) e no descarte de um mês (28 ms contra 8 s). No caminho transacional, empata. | A partição vence na soma de um mês (4,6x: 346 ms contra 1,6 s) e no descarte (31 ms contra 67 s). No caminho transacional, empata. A decisão de manter as FKs vale nos dois perfis ([ADR-005](../adr/005-particionamento-x-foreign-keys.md)). | [bench-partition.md](bench-partition.md) |
| 5. CTE recursiva × GQL | O BigQuery Graph responde melhor que a CTE do MySQL às perguntas de grafo? | As duas bases deram os mesmos conjuntos em todas as 58 células em que terminaram. Depende da pergunta. Os tempos comparam o job do BigQuery com a parede do MySQL; a parede do BigQuery soma cerca de 1–1,5 s. O MySQL vence o anel temporal na configuração da regra (10,6 s contra mais de 120 s na profundidade 6 do período inteiro), embora o BigQuery vença 12 das 20 células de Q1 pelo job, nas janelas de 7 e 30 dias e nas profundidades rasas. O MySQL vence também o componente por dispositivo (0,6 s contra 6 s). O GQL vence o anel estrutural (2 s contra mais de 120 s na profundidade 6) e a vizinhança (1,4–9,5 s contra 12,6–16,1 s). O benchmark cobrou 17,3 GiB. | — | [bench-graph.md](bench-graph.md) |
| 6. Precisão e recall | As regras de risco encontram os cenários plantados? | Compartilhamento: 32–38% de precisão, 100% de recall. Transferência: até 100%, com a ressalva do ruído sintético. | — | [precision-recall.md](precision-recall.md) |

O benchmark 5 precisa do GCP e fica fora do `nexus bench all`. A preparação está em [gcp-setup.md](../gcp-setup.md), seção 8.

## Como reproduzir

```bash
docker compose up -d mysql
uv run poe migrate
NEXUS_BENCH_HOST_RAM_GB=32 uv run nexus bench all --profile medium --reset \
  --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus     # dezenas de minutos
# --profile large: algumas horas, ~15 GB no volume do Docker e bastante RAM livre
# um benchmark só: nexus bench index --profile medium
```

- `--admin-url` permite ajustar o buffer pool para 4 GiB. Sem ele, o relatório registra que ficou no valor atual.
- `NEXUS_BENCH_HOST_RAM_GB` só aparece no cabeçalho do relatório.
- Rodar um perfil reescreve só a seção dele em cada relatório.
- O dataset gerado fica em `.bench-cache/` e é reaproveitado entre as execuções.
