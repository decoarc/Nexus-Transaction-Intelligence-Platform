# Benchmark — particionamento × foreign keys

<!-- profile:medium -->
## Perfil medium

| Item | Valor |
| --- | --- |
| MySQL | 8.4.13 |
| Buffer pool | 4.00 GiB (ajustado para 4294967296 bytes (4.00 GiB)) |
| transfers | 1064716 |
| ledger_entries | 1974100 |
| accounts | 59954 |
| Host | Windows-11-10.0.26200-SP0 Intel64 Family 6 Model 170 Stepping 4, GenuineIntel |
| CPUs | 22 |
| RAM (GB) | 32 |
| Commit | 96d7f35 |
| Data | 2026-11-22 |

### Particionamento × foreign keys

Cópias de `transfers`: `bench_transfers_flat` (`LIKE`, sem FK e sem partição) e `bench_transfers_part` (`PARTITION BY RANGE COLUMNS(created_at)`, 3 partições mensais + `pmax`). `transfers` mantém as FKs para `accounts`.

**O que a partição custou:** a PK virou `(id, created_at)` (composta; `id` segue AUTO_INCREMENT e na frente) e `public_id` deixou de ser único globalmente — a chave única passou a `(public_id, created_at)`, então o mesmo `public_id` pode repetir em instantes diferentes. Tabela particionada no InnoDB não tem FK nem pode ser alvo de uma (`ledger_entries.transfer_id`, `idempotency_keys.transfer_id`).

#### Montagem (INSERT ... SELECT, uma vez)

| Tabela | tempo (ms) |
| --- | --- |
| bench_transfers_part | 14127.3 |
| bench_transfers_flat | 14056.8 |

#### Consultas

Mês de referência 2026-01; conta com mais envios (id 1); janela de 7 dias até 2026-03-31 09:50. A coluna `partitions` do EXPLAIN tradicional mostra a poda em `bench_transfers_part`. `busca_public_id` procura uma transferência fixa (a primeira a partir da metade dos ids). Consultas sem filtro de data (`ultimas_50_conta`, `busca_public_id`) leem todas as partições, e a partição não ajuda nelas; o ganho aparece nas consultas limitadas ao mês e no descarte de um mês.

| Consulta | Tabela | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | partitions (EXPLAIN) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| soma_mes_posted | transfers | 160.8 | 165.5 | 159.0 | 165.5 | 5 | — |
| soma_mes_posted | bench_transfers_flat | 162.3 | 163.2 | 157.5 | 163.2 | 5 | — |
| soma_mes_posted | bench_transfers_part | 71.4 | 72.8 | 69.2 | 72.8 | 5 | p202601 |
| ultimas_50_conta | transfers | 1.7 | 1.9 | 1.6 | 1.9 | 5 | — |
| ultimas_50_conta | bench_transfers_flat | 2.0 | 2.3 | 1.5 | 2.3 | 5 | — |
| ultimas_50_conta | bench_transfers_part | 1.2 | 1.3 | 1.0 | 1.3 | 5 | p202601,p202602,p202603,pmax |
| conta_7_dias | transfers | 1.1 | 1.3 | 1.1 | 1.3 | 5 | — |
| conta_7_dias | bench_transfers_flat | 1.1 | 1.1 | 1.0 | 1.1 | 5 | — |
| conta_7_dias | bench_transfers_part | 1.1 | 1.2 | 1.0 | 1.2 | 5 | p202603 |
| busca_public_id | transfers | 0.6 | 0.8 | 0.6 | 0.8 | 5 | — |
| busca_public_id | bench_transfers_flat | 0.6 | 0.7 | 0.6 | 0.7 | 5 | — |
| busca_public_id | bench_transfers_part | 0.6 | 0.8 | 0.6 | 0.8 | 5 | p202601,p202602,p202603,pmax |

`soma_mes_posted` em `bench_transfers_part`:

```text
-> Aggregate: sum(bench_transfers_part.amount_cents)  (cost=43020 rows=1) (actual time=102..102 rows=1 loops=1)
    -> Filter: ((bench_transfers_part.`status` = 'posted') and (bench_transfers_part.created_at >= TIMESTAMP'2026-01-01 00:00:00') and (bench_transfers_part.created_at < TIMESTAMP'2026-02-01 00:00:00'))  (cost=40999 rows=20215) (actual time=0.0458..85.3 rows=384550 loops=1)
        -> Table scan on bench_transfers_part  (cost=40999 rows=404294) (actual time=0.0438..45.7 rows=406356 loops=1)
```

`ultimas_50_conta` em `bench_transfers_part`:

```text
-> Limit: 50 row(s)  (cost=14838 rows=50) (actual time=0.0489..0.127 rows=50 loops=1)
    -> Index lookup on bench_transfers_part using ix_transfers_source_account_id_created_at (source_account_id=1) (reverse)  (cost=14838 rows=116598) (actual time=0.0198..0.0957 rows=50 loops=1)
```

`conta_7_dias` em `bench_transfers_part`:

```text
-> Limit: 50 row(s)  (cost=47.1 rows=50) (actual time=0.0107..0.0715 rows=50 loops=1)
    -> Index range scan on bench_transfers_part using ix_transfers_source_account_id_created_at over (source_account_id = 1 AND '2026-03-24 09:50:48.565836' < created_at <= '2026-03-31 09:50:48.565836') (reverse), with index condition: ((bench_transfers_part.source_account_id = 1) and (bench_transfers_part.created_at > TIMESTAMP'2026-03-24 09:50:48.565836') and (bench_transfers_part.created_at <= TIMESTAMP'2026-03-31 09:50:48.565836'))  (cost=47.1 rows=104) (actual time=0.00958..0.0678 rows=50 loops=1)
```

`busca_public_id` em `bench_transfers_part`:

```text
-> Index lookup on bench_transfers_part using uq_bench_part_public_id (public_id=0x2933392c8bf549f69d0126ef42963e07), with index condition: (bench_transfers_part.public_id = 0x2933392c8bf549f69d0126ef42963e07)  (cost=0.35 rows=1) (actual time=0.00911..0.0107 rows=1 loops=1)
```

#### Inserção (executemany em lotes de 5.000, sem aquecimento)

100000 linhas por execução.

| Tabela | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | linhas/s (mediana) |
| --- | --- | --- | --- | --- | --- | --- |
| transfers | 3147.2 | 3291.4 | 2663.5 | 3291.4 | 3 | 31.774 |
| bench_transfers_flat | 2658.9 | 2663.2 | 2271.6 | 2663.2 | 3 | 37.610 |
| bench_transfers_part | 2962.4 | 3054.5 | 2412.5 | 3054.5 | 3 | 33.756 |

#### Descarte do mês mais antigo (sem aquecimento)

Mês descartado: 2026-01 (406356 linhas). O `setup` recompõe o mês nas duas cópias (REORGANIZE PARTITION + INSERT ... SELECT) e confere a contagem.

| Tabela | Operação | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções |
| --- | --- | --- | --- | --- | --- | --- |
| bench_transfers_part | ALTER TABLE ... DROP PARTITION p202601 | 28.0 | 153.6 | 27.0 | 153.6 | 3 |
| bench_transfers_flat | DELETE ... WHERE created_at < :fim LIMIT 10000 em laço | 7953.2 | 8128.8 | 7745.8 | 8128.8 | 3 |
<!-- /profile:medium -->

<!-- profile:large -->
## Perfil large

| Item | Valor |
| --- | --- |
| MySQL | 8.4.13 |
| Buffer pool | 4.00 GiB (ajustado para 4294967296 bytes (4.00 GiB)) |
| transfers | 10378839 |
| ledger_entries | 19071598 |
| accounts | 359815 |
| Host | Windows-11-10.0.26200-SP0 Intel64 Family 6 Model 170 Stepping 4, GenuineIntel |
| CPUs | 22 |
| RAM (GB) | 32 |
| Commit | 3b838af |
| Data | 2026-11-23 |

### Particionamento × foreign keys

Cópias de `transfers`: `bench_transfers_flat` (`LIKE`, sem FK e sem partição) e `bench_transfers_part` (`PARTITION BY RANGE COLUMNS(created_at)`, 6 partições mensais + `pmax`). `transfers` mantém as FKs para `accounts`.

**O que a partição custou:** a PK virou `(id, created_at)` (composta; `id` segue AUTO_INCREMENT e na frente) e `public_id` deixou de ser único globalmente — a chave única passou a `(public_id, created_at)`, então o mesmo `public_id` pode repetir em instantes diferentes. Tabela particionada no InnoDB não tem FK nem pode ser alvo de uma (`ledger_entries.transfer_id`, `idempotency_keys.transfer_id`).

#### Montagem (INSERT ... SELECT, uma vez)

| Tabela | tempo (ms) |
| --- | --- |
| bench_transfers_part | 193748.5 |
| bench_transfers_flat | 267420.3 |

#### Consultas

Mês de referência 2026-01; conta com mais envios (id 1); janela de 7 dias até 2026-06-29 07:57. A coluna `partitions` do EXPLAIN tradicional mostra a poda em `bench_transfers_part`. `busca_public_id` procura uma transferência fixa (a primeira a partir da metade dos ids). Consultas sem filtro de data (`ultimas_50_conta`, `busca_public_id`) leem todas as partições, e a partição não ajuda nelas; o ganho aparece nas consultas limitadas ao mês e no descarte de um mês.

| Consulta | Tabela | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | partitions (EXPLAIN) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| soma_mes_posted | transfers | 1595.6 | 1677.4 | 1586.3 | 1677.4 | 5 | — |
| soma_mes_posted | bench_transfers_flat | 1500.0 | 1598.4 | 1474.1 | 1598.4 | 5 | — |
| soma_mes_posted | bench_transfers_part | 345.8 | 357.2 | 339.7 | 357.2 | 5 | p202601 |
| ultimas_50_conta | transfers | 1.9 | 2.0 | 1.7 | 2.0 | 5 | — |
| ultimas_50_conta | bench_transfers_flat | 2.0 | 2.2 | 1.8 | 2.2 | 5 | — |
| ultimas_50_conta | bench_transfers_part | 1.3 | 1.6 | 1.1 | 1.6 | 5 | p202601,p202602,p202603,p202604,p202605,p202606,pmax |
| conta_7_dias | transfers | 1.2 | 1.6 | 1.1 | 1.6 | 5 | — |
| conta_7_dias | bench_transfers_flat | 1.6 | 1.8 | 1.3 | 1.8 | 5 | — |
| conta_7_dias | bench_transfers_part | 1.5 | 1.6 | 1.3 | 1.6 | 5 | p202606 |
| busca_public_id | transfers | 0.8 | 0.9 | 0.7 | 0.9 | 5 | — |
| busca_public_id | bench_transfers_flat | 0.8 | 0.8 | 0.7 | 0.8 | 5 | — |
| busca_public_id | bench_transfers_part | 0.9 | 1.1 | 0.9 | 1.1 | 5 | p202601,p202602,p202603,p202604,p202605,p202606,pmax |

`soma_mes_posted` em `bench_transfers_part`:

```text
-> Aggregate: sum(bench_transfers_part.amount_cents)  (cost=220560 rows=1) (actual time=518..518 rows=1 loops=1)
    -> Filter: ((bench_transfers_part.`status` = 'posted') and (bench_transfers_part.created_at >= TIMESTAMP'2026-01-01 00:00:00') and (bench_transfers_part.created_at < TIMESTAMP'2026-02-01 00:00:00'))  (cost=210194 rows=103659) (actual time=0.0352..439 rows=1.98e+6 loops=1)
        -> Table scan on bench_transfers_part  (cost=210194 rows=2.07e+6) (actual time=0.0322..238 rows=2.09e+6 loops=1)
```

`ultimas_50_conta` em `bench_transfers_part`:

```text
-> Limit: 50 row(s)  (cost=121181 rows=50) (actual time=0.043..0.158 rows=50 loops=1)
    -> Index lookup on bench_transfers_part using ix_transfers_source_account_id_created_at (source_account_id=1) (reverse)  (cost=121181 rows=744490) (actual time=0.0344..0.148 rows=50 loops=1)
```

`conta_7_dias` em `bench_transfers_part`:

```text
-> Limit: 50 row(s)  (cost=46.6 rows=50) (actual time=0.0217..0.153 rows=50 loops=1)
    -> Index range scan on bench_transfers_part using ix_transfers_source_account_id_created_at over (source_account_id = 1 AND '2026-06-22 07:57:51.306847' < created_at <= '2026-06-29 07:57:51.306847') (reverse), with index condition: ((bench_transfers_part.source_account_id = 1) and (bench_transfers_part.created_at > TIMESTAMP'2026-06-22 07:57:51.306847') and (bench_transfers_part.created_at <= TIMESTAMP'2026-06-29 07:57:51.306847'))  (cost=46.6 rows=103) (actual time=0.0195..0.149 rows=50 loops=1)
```

`busca_public_id` em `bench_transfers_part`:

```text
-> Index lookup on bench_transfers_part using uq_bench_part_public_id (public_id=0x16358ebcd3a34c38ac519324e7bcbb23), with index condition: (bench_transfers_part.public_id = 0x16358ebcd3a34c38ac519324e7bcbb23)  (cost=0.369 rows=1) (actual time=0.0157..0.0193 rows=1 loops=1)
```

#### Inserção (executemany em lotes de 5.000, sem aquecimento)

100000 linhas por execução.

| Tabela | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | linhas/s (mediana) |
| --- | --- | --- | --- | --- | --- | --- |
| transfers | 3294.3 | 11733.2 | 2908.7 | 11733.2 | 3 | 30.355 |
| bench_transfers_flat | 2849.2 | 3674.2 | 2644.3 | 3674.2 | 3 | 35.098 |
| bench_transfers_part | 3484.0 | 5972.1 | 2938.4 | 5972.1 | 3 | 28.702 |

#### Descarte do mês mais antigo (sem aquecimento)

Mês descartado: 2026-01 (2085121 linhas). O `setup` recompõe o mês nas duas cópias (REORGANIZE PARTITION + INSERT ... SELECT) e confere a contagem.

| Tabela | Operação | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções |
| --- | --- | --- | --- | --- | --- | --- |
| bench_transfers_part | ALTER TABLE ... DROP PARTITION p202601 | 30.7 | 106.5 | 30.1 | 106.5 | 3 |
| bench_transfers_flat | DELETE ... WHERE created_at < :fim LIMIT 10000 em laço | 66964.0 | 101116.9 | 65116.5 | 101116.9 | 3 |
<!-- /profile:large -->
