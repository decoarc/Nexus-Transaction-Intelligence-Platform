# Benchmark — índices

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

### Índices

Cada caso mede o statement principal capturado da chamada real (API ou regra de risco), com o índice e sem ele. Sem índice = `ALTER INDEX ... INVISIBLE` (o otimizador deixa de vê-lo, sem reconstruir nada), revertido no fim; se o MySQL recusar, o statement medido leva `IGNORE INDEX (...)` em cada referência à tabela. Contas sorteadas (seed 42) por tercil de número de transferências; período curto: 2026-02-15 00:00 a 2026-02-22 00:00.

#### extrato

Tabela `ledger_entries`; índices escondidos: `ix_ledger_entries_account_id_id`; mecanismo: **INVISIBLE**.

| Conta (tercil) | transferências da conta | Índice | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | sem/com (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pesada | 42 | com | 1.3 | 1.6 | 1.2 | 1.6 | 5 |  |
| pesada | 42 | sem | 271.5 | 272.3 | 267.5 | 272.3 | 5 | 211.1x |
| média | 35 | com | 1.1 | 1.3 | 1.1 | 1.3 | 5 |  |
| média | 35 | sem | 265.3 | 277.5 | 264.2 | 277.5 | 5 | 236.5x |
| leve | 29 | com | 1.1 | 1.1 | 1.0 | 1.1 | 5 |  |
| leve | 29 | sem | 265.3 | 271.9 | 260.1 | 271.9 | 5 | 251.5x |

EXPLAIN ANALYZE com índice da conta pesada:

```text
-> Limit: 51 row(s)  (cost=42 rows=40) (actual time=1.2..1.51 rows=40 loops=1)
    -> Nested loop inner join  (cost=42 rows=40) (actual time=0.886..1.19 rows=40 loops=1)
        -> Nested loop inner join  (cost=28 rows=40) (actual time=0.519..0.741 rows=40 loops=1)
            -> Index lookup on ledger_entries using ix_ledger_entries_account_id_id (account_id=35351) (reverse)  (cost=14 rows=40) (actual time=0.433..0.541 rows=40 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=ledger_entries.transfer_id)  (cost=0.253 rows=1) (actual time=0.00295..0.00297 rows=1 loops=40)
        -> Filter: (cp.id = (case when (ledger_entries.amount_cents < 0) then transfers.destination_account_id else transfers.source_account_id end))  (cost=0.253 rows=1) (actual time=0.00228..0.00233 rows=1 loops=40)
            -> Single-row index lookup on cp using PRIMARY (id=(case when (ledger_entries.amount_cents < 0) then transfers.destination_account_id else transfers.source_account_id end))  (cost=0.253 rows=1) (actual time=0.00215..0.00216 rows=1 loops=40)
```

EXPLAIN ANALYZE sem índice da conta pesada:

```text
-> Limit: 51 row(s)  (cost=30575 rows=5.1) (actual time=26.4..332 rows=40 loops=1)
    -> Nested loop inner join  (cost=30575 rows=5.1) (actual time=26.4..332 rows=40 loops=1)
        -> Nested loop inner join  (cost=30566 rows=5.1) (actual time=26.4..332 rows=40 loops=1)
            -> Filter: (ledger_entries.account_id = 35351)  (cost=30558 rows=5.1) (actual time=26.4..331 rows=40 loops=1)
                -> Index scan on ledger_entries using PRIMARY (reverse)  (cost=30558 rows=51) (actual time=0.0312..267 rows=1.97e+6 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=ledger_entries.transfer_id)  (cost=0.253 rows=1) (actual time=0.011..0.011 rows=1 loops=40)
        -> Filter: (cp.id = (case when (ledger_entries.amount_cents < 0) then transfers.destination_account_id else transfers.source_account_id end))  (cost=0.253 rows=1) (actual time=0.00853..0.00864 rows=1 loops=40)
            -> Single-row index lookup on cp using PRIMARY (id=(case when (ledger_entries.amount_cents < 0) then transfers.destination_account_id else transfers.source_account_id end))  (cost=0.253 rows=1) (actual time=0.00809..0.00814 rows=1 loops=40)
```

#### transferencias_conta_periodo

Tabela `transfers`; índices escondidos: `ix_transfers_source_account_id_created_at`, `ix_transfers_destination_account_id_created_at`; mecanismo: **INVISIBLE**.

| Conta (tercil) | transferências da conta | Índice | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | sem/com (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pesada | 42 | com | 0.9 | 0.9 | 0.8 | 0.9 | 5 |  |
| pesada | 42 | sem | 135.6 | 137.0 | 134.9 | 137.0 | 5 | 153.9x |
| média | 35 | com | 0.8 | 0.9 | 0.8 | 0.9 | 5 |  |
| média | 35 | sem | 142.5 | 189.2 | 132.1 | 189.2 | 5 | 171.6x |
| leve | 29 | com | 0.8 | 1.0 | 0.8 | 1.0 | 5 |  |
| leve | 29 | sem | 133.8 | 148.6 | 132.8 | 148.6 | 5 | 162.2x |

EXPLAIN ANALYZE com índice da conta pesada:

```text
-> Nested loop inner join  (cost=14.6 rows=4) (actual time=0.0638..0.0743 rows=3 loops=1)
    -> Nested loop inner join  (cost=12.9 rows=4) (actual time=0.0612..0.0711 rows=3 loops=1)
        -> Nested loop inner join  (cost=11.3 rows=4) (actual time=0.0578..0.0628 rows=3 loops=1)
            -> Sort: `page`.created_at DESC, `page`.id DESC  (cost=9.62..9.62 rows=4) (actual time=0.0522..0.0523 rows=3 loops=1)
                -> Table scan on page  (cost=6.51..8.42 rows=4) (actual time=0.0281..0.0283 rows=3 loops=1)
                    -> Materialize  (cost=5.87..5.87 rows=4) (actual time=0.0279..0.0279 rows=3 loops=1)
                        -> Limit: 51 row(s)  (cost=5.47..5.47 rows=4) (actual time=0.0242..0.0245 rows=3 loops=1)
                            -> Sort: candidates.created_at DESC, candidates.id DESC, limit input to 51 row(s) per chunk  (cost=5.47..5.47 rows=4) (actual time=0.024..0.0242 rows=3 loops=1)
                                -> Table scan on candidates  (cost=2.36..4.27 rows=4) (actual time=0.0202..0.0205 rows=3 loops=1)
                                    -> Union all materialize  (cost=1.72..1.72 rows=4) (actual time=0.0196..0.0196 rows=3 loops=1)
                                        -> Limit: 51 row(s)  (cost=0.46 rows=1) (actual time=0.00925..0.00925 rows=0 loops=1)
                                            -> Filter: ((transfers.source_account_id = 35351) and (transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=0.46 rows=1) (actual time=0.0085..0.0085 rows=0 loops=1)
                                                -> Covering index range scan on transfers using ix_transfers_source_account_id_created_at over (source_account_id = 35351 AND '2026-02-15 00:00:01.296394' <= created_at < '2026-02-22 00:00:01.296394') (reverse)  (cost=0.46 rows=1) (actual time=0.00725..0.00725 rows=0 loops=1)
                                        -> Limit: 51 row(s)  (cost=0.861 rows=3) (actual time=0.00538..0.00633 rows=3 loops=1)
                                            -> Filter: ((transfers.destination_account_id = 35351) and (transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=0.861 rows=3) (actual time=0.0053..0.00611 rows=3 loops=1)
                                                -> Covering index range scan on transfers using ix_transfers_destination_account_id_created_at over (destination_account_id = 35351 AND '2026-02-15 00:00:01.296394' <= created_at < '2026-02-22 00:00:01.296394') (reverse)  (cost=0.861 rows=3) (actual time=0.00438..0.00493 rows=3 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=`page`.id)  (cost=0.27 rows=1) (actual time=0.00313..0.00314 rows=1 loops=3)
        -> Single-row index lookup on src using PRIMARY (id=transfers.source_account_id)  (cost=0.27 rows=1) (actual time=0.00262..0.00264 rows=1 loops=3)
    -> Single-row index lookup on dst using PRIMARY (id=transfers.destination_account_id)  (cost=0.27 rows=1) (actual time=859e-6..883e-6 rows=1 loops=3)
```

EXPLAIN ANALYZE sem índice da conta pesada:

```text
-> Nested loop inner join  (cost=806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
    -> Nested loop inner join  (cost=806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
        -> Nested loop inner join  (cost=806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
            -> Sort: `page`.created_at DESC, `page`.id DESC  (cost=806e+6..806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
                -> Table scan on page  (cost=806e+6..806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
                    -> Materialize  (cost=806e+6..806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
                        -> Limit: 51 row(s)  (cost=806e+6..806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
                            -> Sort: candidates.created_at DESC, candidates.id DESC, limit input to 51 row(s) per chunk  (cost=806e+6..806e+6 rows=51) (actual time=145..145 rows=3 loops=1)
                                -> Table scan on candidates  (cost=806e+6..806e+6 rows=102) (actual time=145..145 rows=3 loops=1)
                                    -> Union all materialize  (cost=806e+6..806e+6 rows=102) (actual time=145..145 rows=3 loops=1)
                                        -> Limit: 51 row(s)  (cost=393e+6 rows=51) (actual time=75..75 rows=0 loops=1)
                                            -> Filter: (transfers.source_account_id = 35351)  (cost=393e+6 rows=15147) (actual time=75..75 rows=0 loops=1)
                                                -> Index range scan on transfers using ix_transfers_created_at over ('2026-02-15 00:00:01.296394' <= created_at < '2026-02-22 00:00:01.296394') (reverse), with index condition: ((transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=393e+6 rows=151470) (actual time=0.279..72.3 rows=78325 loops=1)
                                        -> Limit: 51 row(s)  (cost=413e+6 rows=51) (actual time=7.96..70.2 rows=3 loops=1)
                                            -> Filter: (transfers.destination_account_id = 35351)  (cost=413e+6 rows=15147) (actual time=7.95..70.2 rows=3 loops=1)
                                                -> Index range scan on transfers using ix_transfers_created_at over ('2026-02-15 00:00:01.296394' <= created_at < '2026-02-22 00:00:01.296394') (reverse), with index condition: ((transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=413e+6 rows=151470) (actual time=0.331..67.7 rows=78325 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=`page`.id)  (cost=0.275 rows=1) (actual time=0.0072..0.00721 rows=1 loops=3)
        -> Single-row index lookup on src using PRIMARY (id=transfers.source_account_id)  (cost=0.275 rows=1) (actual time=0.00526..0.00528 rows=1 loops=3)
    -> Single-row index lookup on dst using PRIMARY (id=transfers.destination_account_id)  (cost=0.275 rows=1) (actual time=0.00174..0.00177 rows=1 loops=3)
```

#### transferencias_periodo

Tabela `transfers`; índices escondidos: `ix_transfers_created_at`; mecanismo: **INVISIBLE**.

| Conta (tercil) | transferências da conta | Índice | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | sem/com (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| — (não depende da conta) | — | com | 1.5 | 1.7 | 1.4 | 1.7 | 5 |  |
| — (não depende da conta) | — | sem | 101.9 | 105.7 | 99.4 | 105.7 | 5 | 69.5x |

EXPLAIN ANALYZE com índice :

```text
-> Nested loop inner join  (cost=30464 rows=51) (actual time=0.0694..0.263 rows=51 loops=1)
    -> Nested loop inner join  (cost=30446 rows=51) (actual time=0.0671..0.194 rows=51 loops=1)
        -> Nested loop inner join  (cost=30428 rows=51) (actual time=0.0649..0.125 rows=51 loops=1)
            -> Sort: `page`.created_at DESC, `page`.id DESC  (cost=30410..30410 rows=51) (actual time=0.061..0.063 rows=51 loops=1)
                -> Table scan on page  (cost=30373..30376 rows=51) (actual time=0.0493..0.0524 rows=51 loops=1)
                    -> Materialize  (cost=30373..30373 rows=51) (actual time=0.0486..0.0486 rows=51 loops=1)
                        -> Limit: 51 row(s)  (cost=30368 rows=51) (actual time=0.033..0.0402 rows=51 loops=1)
                            -> Filter: ((transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=30368 rows=151470) (actual time=0.0323..0.0378 rows=51 loops=1)
                                -> Covering index range scan on transfers using ix_transfers_created_at over ('2026-02-15 00:00:01.296394' <= created_at < '2026-02-22 00:00:01.296394') (reverse)  (cost=30368 rows=151470) (actual time=0.0307..0.0331 rows=51 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=`page`.id)  (cost=0.252 rows=1) (actual time=0.00109..0.00111 rows=1 loops=51)
        -> Single-row index lookup on src using PRIMARY (id=transfers.source_account_id)  (cost=0.252 rows=1) (actual time=0.00123..0.00125 rows=1 loops=51)
    -> Single-row index lookup on dst using PRIMARY (id=transfers.destination_account_id)  (cost=0.252 rows=1) (actual time=0.00124..0.00125 rows=1 loops=51)
```

EXPLAIN ANALYZE sem índice :

```text
-> Nested loop inner join  (cost=107480 rows=51) (actual time=139..139 rows=51 loops=1)
    -> Nested loop inner join  (cost=107462 rows=51) (actual time=139..139 rows=51 loops=1)
        -> Nested loop inner join  (cost=107445 rows=51) (actual time=139..139 rows=51 loops=1)
            -> Sort: `page`.created_at DESC, `page`.id DESC  (cost=107427..107427 rows=51) (actual time=139..139 rows=51 loops=1)
                -> Table scan on page  (cost=107390..107393 rows=51) (actual time=139..139 rows=51 loops=1)
                    -> Materialize  (cost=107390..107390 rows=51) (actual time=139..139 rows=51 loops=1)
                        -> Limit: 51 row(s)  (cost=107384 rows=51) (actual time=139..139 rows=51 loops=1)
                            -> Sort: transfers.created_at DESC, transfers.id DESC, limit input to 51 row(s) per chunk  (cost=107384 rows=1.06e+6) (actual time=139..139 rows=51 loops=1)
                                -> Filter: ((transfers.created_at >= TIMESTAMP'2026-02-15 00:00:01.296394') and (transfers.created_at < TIMESTAMP'2026-02-22 00:00:01.296394'))  (cost=107384 rows=1.06e+6) (actual time=0.0337..133 rows=78325 loops=1)
                                    -> Covering index scan on transfers using ix_transfers_destination_account_id_created_at  (cost=107384 rows=1.06e+6) (actual time=0.03..84.8 rows=1.06e+6 loops=1)
            -> Single-row index lookup on transfers using PRIMARY (id=`page`.id)  (cost=0.252 rows=1) (actual time=0.00111..0.00113 rows=1 loops=51)
        -> Single-row index lookup on src using PRIMARY (id=transfers.source_account_id)  (cost=0.252 rows=1) (actual time=0.00211..0.00213 rows=1 loops=51)
    -> Single-row index lookup on dst using PRIMARY (id=transfers.destination_account_id)  (cost=0.252 rows=1) (actual time=0.00192..0.00194 rows=1 loops=51)
```

#### janela_envios

Tabela `transfers`; índices escondidos: `ix_transfers_source_account_id_created_at`; mecanismo: **INVISIBLE**.

| Conta (tercil) | transferências da conta | Índice | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | sem/com (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| — (não depende da conta) | — | com | 24.4 | 26.2 | 24.2 | 26.2 | 5 |  |
| — (não depende da conta) | — | sem | 27.4 | 30.2 | 24.6 | 30.2 | 5 | 1.1x |

EXPLAIN ANALYZE com índice :

```text
-> Sort: sends.account_id, sends.created_at  (cost=38697..38697 rows=22044) (actual time=26.2..26.2 rows=0 loops=1)
    -> Filter: ((sends.created_at >= TIMESTAMP'2026-02-15 00:00:00') and (sends.n >= 20))  (cost=2205..4687 rows=22044) (actual time=26.2..26.2 rows=0 loops=1)
        -> Table scan on sends  (cost=2204..2482 rows=22044) (actual time=24.1..24.7 rows=10677 loops=1)
            -> Materialize CTE sends  (cost=2204..2204 rows=22044) (actual time=24.1..24.1 rows=10677 loops=1)
                -> Window aggregate with buffering: count(0) OVER w, sum(transfers.amount_cents) OVER w  (cost=0 rows=22044) (actual time=12.7..22.9 rows=10677 loops=1)
                    -> Sort: t.source_account_id, t.created_at  (cost=9920 rows=22044) (actual time=12.7..13.2 rows=10677 loops=1)
                        -> Filter: ((t.`status` = 'posted') and (t.source_account_id <> 1) and (t.destination_account_id <> 1))  (cost=9920 rows=22044) (actual time=0.285..10.1 rows=10677 loops=1)
                            -> Index range scan on t using ix_transfers_created_at over ('2026-02-14 23:00:00.000000' <= created_at < '2026-02-16 00:00:00.000000'), with index condition: ((t.created_at >= TIMESTAMP'2026-02-14 23:00:00') and (t.created_at < TIMESTAMP'2026-02-16 00:00:00'))  (cost=9920 rows=22044) (actual time=0.271..9.14 rows=11650 loops=1)
```

EXPLAIN ANALYZE sem índice :

```text
-> Sort: sends.account_id, sends.created_at  (cost=38697..38697 rows=22044) (actual time=27.6..27.6 rows=0 loops=1)
    -> Filter: ((sends.created_at >= TIMESTAMP'2026-02-15 00:00:00') and (sends.n >= 20))  (cost=2205..4687 rows=22044) (actual time=27.6..27.6 rows=0 loops=1)
        -> Table scan on sends  (cost=2204..2482 rows=22044) (actual time=26.6..27.2 rows=10677 loops=1)
            -> Materialize CTE sends  (cost=2204..2204 rows=22044) (actual time=26.5..26.5 rows=10677 loops=1)
                -> Window aggregate with buffering: count(0) OVER w, sum(transfers.amount_cents) OVER w  (cost=0 rows=22044) (actual time=15..25.4 rows=10677 loops=1)
                    -> Sort: t.source_account_id, t.created_at  (cost=9920 rows=22044) (actual time=14.9..15.5 rows=10677 loops=1)
                        -> Filter: ((t.`status` = 'posted') and (t.source_account_id <> 1) and (t.destination_account_id <> 1))  (cost=9920 rows=22044) (actual time=0.269..11.8 rows=10677 loops=1)
                            -> Index range scan on t using ix_transfers_created_at over ('2026-02-14 23:00:00.000000' <= created_at < '2026-02-16 00:00:00.000000'), with index condition: ((t.created_at >= TIMESTAMP'2026-02-14 23:00:00') and (t.created_at < TIMESTAMP'2026-02-16 00:00:00'))  (cost=9920 rows=22044) (actual time=0.267..10.6 rows=11650 loops=1)
```

#### contas_por_dispositivo

Tabela `account_devices`; índices escondidos: `ix_account_devices_device_id_account_id`; mecanismo: **INVISIBLE**.

| Conta (tercil) | transferências da conta | Índice | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | sem/com (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| — (não depende da conta) | — | com | 397.7 | 477.2 | 390.0 | 477.2 | 5 |  |
| — (não depende da conta) | — | sem | 396.6 | 542.5 | 371.5 | 542.5 | 5 | 1.0x |

EXPLAIN ANALYZE com índice :

```text
-> Sort: l.group_key, l.account_id  (actual time=504..504 rows=1110 loops=1)
    -> Stream results  (cost=15606 rows=21646) (actual time=333..504 rows=1110 loops=1)
        -> Nested loop inner join  (cost=15606 rows=21646) (actual time=333..502 rows=1110 loops=1)
            -> Nested loop inner join  (cost=8030 rows=2163) (actual time=0.107..94.2 rows=66999 loops=1)
                -> Filter: (a.kind = 'customer')  (cost=5925 rows=5821) (actual time=0.0944..15.5 rows=59953 loops=1)
                    -> Table scan on a  (cost=5925 rows=58212) (actual time=0.0917..10 rows=59954 loops=1)
                -> Filter: (ad.first_seen_at < TIMESTAMP'2026-03-31 23:59:58.408001')  (cost=0.25 rows=0.372) (actual time=887e-6..0.0012 rows=1.12 loops=59953)
                    -> Index lookup on ad using PRIMARY (account_id=a.id)  (cost=0.25 rows=1.11) (actual time=773e-6..0.00104 rows=1.12 loops=59953)
            -> Filter: (ranked.group_key = cast(ad.device_id as char charset utf8mb4))  (cost=0.25..2.5 rows=10) (actual time=0.00599..0.006 rows=0.0166 loops=66999)
                -> Index lookup on ranked using <auto_key0> (group_key=cast(ad.device_id as char charset utf8mb4), rn=3)  (cost=0.25..2.5 rows=10) (actual time=0.00591..0.00592 rows=0.0166 loops=66999)
                    -> Materialize CTE ranked  (cost=0..0 rows=0) (actual time=332..332 rows=66999 loops=1)
                        -> Window aggregate with buffering: count(0) OVER (PARTITION BY customers_first.group_key )   (actual time=213..267 rows=66999 loops=1)
                            -> Sort: customers_first.group_key  (actual time=213..217 rows=66999 loops=1)
                                -> Table scan on <temporary>  (cost=2.5..2.5 rows=0) (actual time=192..197 rows=66999 loops=1)
                                    -> Temporary table  (cost=0..0 rows=0) (actual time=192..192 rows=66999 loops=1)
                                        -> Window aggregate: row_number() OVER (PARTITION BY customers_first.group_key ORDER BY customers_first.first_at,customers_first.customer_id )   (cost=0 rows=0) (actual time=173..186 rows=66999 loops=1)
                                            -> Sort: customers_first.group_key, customers_first.first_at, customers_first.customer_id  (cost=2.6..2.6 rows=0) (actual time=173..176 rows=66999 loops=1)
                                                -> Table scan on customers_first  (cost=2.5..2.5 rows=0) (actual time=149..153 rows=66999 loops=1)
                                                    -> Materialize CTE customers_first  (cost=0..0 rows=0) (actual time=149..149 rows=66999 loops=1)
                                                        -> Table scan on <temporary>  (actual time=134..139 rows=66999 loops=1)
                                                            -> Aggregate using temporary table  (actual time=134..134 rows=66999 loops=1)
                                                                -> Nested loop inner join  (cost=8030 rows=2163) (actual time=0.0783..83.7 rows=66999 loops=1)
                                                                    -> Filter: (a.kind = 'customer')  (cost=5925 rows=5821) (actual time=0.0759..14.4 rows=59953 loops=1)
                                                                        -> Table scan on a  (cost=5925 rows=58212) (actual time=0.0755..9.15 rows=59954 loops=1)
                                                                    -> Filter: (ad.first_seen_at < TIMESTAMP'2026-03-31 23:59:58.408001')  (cost=0.25 rows=0.372) (actual time=767e-6..0.00102 rows=1.12 loops=59953)
                                                                        -> Index lookup on ad using PRIMARY (account_id=a.id)  (cost=0.25 rows=1.11) (actual time=667e-6..868e-6 rows=1.12 loops=59953)
```

EXPLAIN ANALYZE sem índice :

```text
-> Sort: l.group_key, l.account_id  (actual time=506..506 rows=1110 loops=1)
    -> Stream results  (cost=15606 rows=21646) (actual time=321..505 rows=1110 loops=1)
        -> Nested loop inner join  (cost=15606 rows=21646) (actual time=321..503 rows=1110 loops=1)
            -> Nested loop inner join  (cost=8030 rows=2163) (actual time=0.186..101 rows=66999 loops=1)
                -> Filter: (a.kind = 'customer')  (cost=5925 rows=5821) (actual time=0.168..17.2 rows=59953 loops=1)
                    -> Table scan on a  (cost=5925 rows=58212) (actual time=0.163..10.9 rows=59954 loops=1)
                -> Filter: (ad.first_seen_at < TIMESTAMP'2026-03-31 23:59:58.408001')  (cost=0.25 rows=0.372) (actual time=942e-6..0.00128 rows=1.12 loops=59953)
                    -> Index lookup on ad using PRIMARY (account_id=a.id)  (cost=0.25 rows=1.11) (actual time=820e-6..0.0011 rows=1.12 loops=59953)
            -> Filter: (ranked.group_key = cast(ad.device_id as char charset utf8mb4))  (cost=0.25..2.5 rows=10) (actual time=0.00589..0.00589 rows=0.0166 loops=66999)
                -> Index lookup on ranked using <auto_key0> (group_key=cast(ad.device_id as char charset utf8mb4), rn=3)  (cost=0.25..2.5 rows=10) (actual time=0.0058..0.0058 rows=0.0166 loops=66999)
                    -> Materialize CTE ranked  (cost=0..0 rows=0) (actual time=320..320 rows=66999 loops=1)
                        -> Window aggregate with buffering: count(0) OVER (PARTITION BY customers_first.group_key )   (actual time=207..258 rows=66999 loops=1)
                            -> Sort: customers_first.group_key  (actual time=207..211 rows=66999 loops=1)
                                -> Table scan on <temporary>  (cost=2.5..2.5 rows=0) (actual time=188..193 rows=66999 loops=1)
                                    -> Temporary table  (cost=0..0 rows=0) (actual time=188..188 rows=66999 loops=1)
                                        -> Window aggregate: row_number() OVER (PARTITION BY customers_first.group_key ORDER BY customers_first.first_at,customers_first.customer_id )   (cost=0 rows=0) (actual time=172..185 rows=66999 loops=1)
                                            -> Sort: customers_first.group_key, customers_first.first_at, customers_first.customer_id  (cost=2.6..2.6 rows=0) (actual time=172..174 rows=66999 loops=1)
                                                -> Table scan on customers_first  (cost=2.5..2.5 rows=0) (actual time=148..153 rows=66999 loops=1)
                                                    -> Materialize CTE customers_first  (cost=0..0 rows=0) (actual time=148..148 rows=66999 loops=1)
                                                        -> Table scan on <temporary>  (actual time=135..140 rows=66999 loops=1)
                                                            -> Aggregate using temporary table  (actual time=135..135 rows=66999 loops=1)
                                                                -> Nested loop inner join  (cost=8030 rows=2163) (actual time=0.13..85.1 rows=66999 loops=1)
                                                                    -> Filter: (a.kind = 'customer')  (cost=5925 rows=5821) (actual time=0.125..14.4 rows=59953 loops=1)
                                                                        -> Table scan on a  (cost=5925 rows=58212) (actual time=0.123..9.1 rows=59954 loops=1)
                                                                    -> Filter: (ad.first_seen_at < TIMESTAMP'2026-03-31 23:59:58.408001')  (cost=0.25 rows=0.372) (actual time=788e-6..0.00104 rows=1.12 loops=59953)
                                                                        -> Index lookup on ad using PRIMARY (account_id=a.id)  (cost=0.25 rows=1.11) (actual time=671e-6..877e-6 rows=1.12 loops=59953)
```
<!-- /profile:medium -->
