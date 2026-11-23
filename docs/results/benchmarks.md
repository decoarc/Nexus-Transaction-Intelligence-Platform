# Benchmarks — resumo

Os resultados abaixo são do perfil `medium`: 50 000 clientes, 90 dias, 1,06M de transferências e 1,97M de partidas, com MySQL 8.4 e buffer pool de 4 GiB. Rodou num notebook com Windows 11, 22 CPUs e 32 GB, com o MySQL no Docker Desktop. Cada relatório traz o ambiente, todas as repetições (mediana, p95, mínimo e máximo) e os `EXPLAIN ANALYZE`. A seção do perfil `large` (~10M de transferências) ainda não foi medida.

| Benchmark | Pergunta | Conclusão (`medium`) | `large` | Relatório |
| --- | --- | --- | --- | --- |
| 1. Índices | Quanto os índices compostos valem nas consultas reais da API e das regras? | Extrato e transferências da conta no período ficam 150–250x mais rápidos (~1 ms com índice, 135–270 ms sem). Em `janela_envios` (1,1x) e `contas_por_dispositivo` (1,0x), o índice escondido não entra no plano. A janela de envios lê o período pelo índice de data, e a regra de dispositivo varre todas as contas (~400 ms com ou sem índice). Essas duas consultas não justificam esses índices. O de `source_account_id` é usado pelas consultas por conta. | pendente | [bench-index.md](bench-index.md) |
| 2. Keyset × OFFSET | Quanto custa paginar fundo? | Na lista global, na profundidade 1.000.000, keyset leva 2,4 ms e OFFSET 121 ms (50x). Até 10.000 linhas, a diferença é pequena. No extrato, até a profundidade 1.000, não há diferença. | pendente | [bench-pagination.md](bench-pagination.md) |
| 3. Carga em massa | Qual estratégia carrega o dataset? | `LOAD DATA` carrega 1M de transferências e 2M de partidas em 49 s, contra 99 s do `executemany` em lotes (2x). Sem checagens de unicidade e FK, cai para 40 s. Inserts individuais com commit levariam ~6 h (extrapolado). | pendente | [bench-load.md](bench-load.md) |
| 4. Concorrência | Qual a vazão de transferências e quanto deadlock há? | A vazão satura em 16 threads: ~229/s com contas espalhadas e ~147/s com as 10 contas mais disputadas, onde o p95 chega a 478 ms com 32 threads. Houve zero deadlocks e zero lock wait timeouts, e o ledger fechou sem violações. | pendente | [bench-concurrency.md](bench-concurrency.md) |
| Particionamento × FKs | Vale trocar as FKs por partição mensal? | A partição só vence na soma de um mês (2,3x) e no descarte de um mês (28 ms contra 8 s). No caminho transacional, empata. Decisão: manter as FKs ([ADR-005](../adr/005-particionamento-x-foreign-keys.md)). | pendente | [bench-partition.md](bench-partition.md) |
| 6. Precisão e recall | As regras de risco encontram os cenários plantados? | As regras de compartilhamento têm 32–38% de precisão e 100% de recall. As de transferência chegam a 100%, com a ressalva do ruído sintético. | — | [precision-recall.md](precision-recall.md) |

O benchmark 5 (CTE recursiva × GQL) é da Fase 6, que é opcional.

## Como reproduzir

```bash
docker compose up -d mysql
uv run poe migrate
NEXUS_BENCH_HOST_RAM_GB=32 uv run nexus bench all --profile medium --reset \
  --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus     # dezenas de minutos
# --profile large: horas, ~15 GB no volume do Docker
# um benchmark só: nexus bench index --profile medium
```

- `--admin-url` permite ajustar o buffer pool para 4 GiB. Sem ele, o relatório registra que ficou no valor atual.
- `NEXUS_BENCH_HOST_RAM_GB` só aparece no cabeçalho do relatório.
- Rodar um perfil reescreve só a seção dele em cada relatório.
- O dataset gerado fica em `.bench-cache/` e é reaproveitado entre as execuções.
