# Benchmark — keyset × OFFSET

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

### Paginação: keyset × OFFSET

Cada profundidade mede a página de 50 linhas pelas duas estratégias; o cursor do keyset (a linha `profundidade - 1`) é obtido fora da medição, e as duas páginas são comparadas antes de medir (divergência falha o benchmark). OFFSET lê e descarta as linhas anteriores; o keyset salta direto pelo índice.

#### Lista global de transferências (1064716 transferências)

`build_transfers_query` sem filtros, ordem `(created_at DESC, id DESC)`, página de 50.

| Profundidade | Estratégia | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | OFFSET/keyset (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | keyset | 1.2 | 1.3 | 1.0 | 1.3 | 5 |  |
| 0 | OFFSET | 1.3 | 1.4 | 1.2 | 1.4 | 5 | 1.0x |
| 10.000 | keyset | 1.5 | 1.6 | 1.4 | 1.6 | 5 |  |
| 10.000 | OFFSET | 2.4 | 2.7 | 2.2 | 2.7 | 5 | 1.6x |
| 100.000 | keyset | 2.2 | 3.0 | 1.8 | 3.0 | 5 |  |
| 100.000 | OFFSET | 14.0 | 15.5 | 12.7 | 15.5 | 5 | 6.3x |
| 1.000.000 | keyset | 2.4 | 2.6 | 2.0 | 2.6 | 5 |  |
| 1.000.000 | OFFSET | 121.0 | 133.7 | 99.9 | 133.7 | 5 | 49.5x |

Planos na maior profundidade medida (1,000,000):

EXPLAIN ANALYZE keyset:

```text
-> Limit: 51 row(s)  (cost=25000 rows=51) (actual time=0.0636..0.0707 rows=51 loops=1)
    -> Filter: ((transfers.created_at < TIMESTAMP'2026-01-01 10:18:40.730581') or ((transfers.created_at = TIMESTAMP'2026-01-01 10:18:40.730581') and (transfers.id < 64717)))  (cost=25000 rows=124695) (actual time=0.0625..0.0678 rows=51 loops=1)
        -> Covering index range scan on transfers using ix_transfers_created_at over (created_at < '2026-01-01 10:18:40.730581') OR (created_at = '2026-01-01 10:18:40.730581' AND id < 64717) (reverse)  (cost=25000 rows=124695) (actual time=0.0601..0.0627 rows=51 loops=1)
```

EXPLAIN ANALYZE offset:

```text
-> Limit/Offset: 51/1000000 row(s)  (cost=95836 rows=51) (actual time=155..155 rows=51 loops=1)
    -> Covering index scan on transfers using ix_transfers_created_at (reverse)  (cost=95836 rows=1e+6) (actual time=0.0482..130 rows=1e+6 loops=1)
```

#### Extrato (conta com mais partidas: 61271 partidas)

Esta é a forma da consulta do extrato sem os joins: `SELECT id FROM ledger_entries WHERE account_id = :a ORDER BY id DESC LIMIT 51`, com `OFFSET :n` ou com `AND id < :c`.

| Profundidade | Estratégia | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | OFFSET/keyset (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | keyset | 2.5 | 2.9 | 2.0 | 2.9 | 5 |  |
| 0 | OFFSET | 2.4 | 2.5 | 2.0 | 2.5 | 5 | 1.0x |
| 100 | keyset | 1.8 | 2.3 | 1.5 | 2.3 | 5 |  |
| 100 | OFFSET | 2.0 | 2.8 | 1.6 | 2.8 | 5 | 1.1x |
| 1.000 | keyset | 1.9 | 2.3 | 1.7 | 2.3 | 5 |  |
| 1.000 | OFFSET | 1.8 | 1.9 | 1.7 | 1.9 | 5 | 0.9x |

Planos na maior profundidade medida (1,000):

EXPLAIN ANALYZE keyset:

```text
-> Limit: 51 row(s)  (cost=23752 rows=51) (actual time=0.334..0.341 rows=51 loops=1)
    -> Filter: ((ledger_entries.account_id = 1) and (ledger_entries.id < 428325))  (cost=23752 rows=118326) (actual time=0.333..0.338 rows=51 loops=1)
        -> Covering index range scan on ledger_entries using ix_ledger_entries_account_id_id over (account_id = 1 AND id < 428325) (reverse)  (cost=23752 rows=118326) (actual time=0.331..0.333 rows=51 loops=1)
```

EXPLAIN ANALYZE offset:

```text
-> Limit/Offset: 51/1000 row(s)  (cost=12486 rows=51) (actual time=0.945..0.951 rows=51 loops=1)
    -> Covering index lookup on ledger_entries using ix_ledger_entries_account_id_id (account_id=1) (reverse)  (cost=12486 rows=123952) (actual time=0.782..0.86 rows=1051 loops=1)
```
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

### Paginação: keyset × OFFSET

Cada profundidade mede a página de 50 linhas pelas duas estratégias; o cursor do keyset (a linha `profundidade - 1`) é obtido fora da medição, e as duas páginas são comparadas antes de medir (divergência falha o benchmark). OFFSET lê e descarta as linhas anteriores; o keyset salta direto pelo índice.

#### Lista global de transferências (10378839 transferências)

`build_transfers_query` sem filtros, ordem `(created_at DESC, id DESC)`, página de 50.

| Profundidade | Estratégia | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | OFFSET/keyset (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | keyset | 0.8 | 0.9 | 0.7 | 0.9 | 5 |  |
| 0 | OFFSET | 0.9 | 1.0 | 0.8 | 1.0 | 5 | 1.1x |
| 10.000 | keyset | 1.0 | 1.1 | 0.8 | 1.1 | 5 |  |
| 10.000 | OFFSET | 1.7 | 1.8 | 1.6 | 1.8 | 5 | 1.8x |
| 100.000 | keyset | 1.1 | 1.3 | 1.0 | 1.3 | 5 |  |
| 100.000 | OFFSET | 10.3 | 10.7 | 9.9 | 10.7 | 5 | 9.3x |
| 1.000.000 | keyset | 1.0 | 1.3 | 0.9 | 1.3 | 5 |  |
| 1.000.000 | OFFSET | 95.4 | 97.1 | 92.8 | 97.1 | 5 | 91.0x |
| 5.000.000 | keyset | 1.2 | 1.3 | 1.1 | 1.3 | 5 |  |
| 5.000.000 | OFFSET | 461.4 | 464.9 | 454.7 | 464.9 | 5 | 398.8x |

Planos na maior profundidade medida (5,000,000):

EXPLAIN ANALYZE keyset:

```text
-> Limit: 51 row(s)  (cost=941845 rows=51) (actual time=0.0522..0.0587 rows=51 loops=1)
    -> Filter: ((transfers.created_at < TIMESTAMP'2026-04-01 03:54:51.378517') or ((transfers.created_at = TIMESTAMP'2026-04-01 03:54:51.378517') and (transfers.id < 5378840)))  (cost=941845 rows=4.7e+6) (actual time=0.0515..0.0562 rows=51 loops=1)
        -> Covering index range scan on transfers using ix_transfers_created_at over (created_at < '2026-04-01 03:54:51.378517') OR (created_at = '2026-04-01 03:54:51.378517' AND id < 5378840) (reverse)  (cost=941845 rows=4.7e+6) (actual time=0.0496..0.0519 rows=51 loops=1)
```

EXPLAIN ANALYZE offset:

```text
-> Limit/Offset: 51/5000000 row(s)  (cost=292772 rows=51) (actual time=650..650 rows=51 loops=1)
    -> Covering index scan on transfers using ix_transfers_created_at (reverse)  (cost=292772 rows=5e+6) (actual time=0.0416..544 rows=5e+6 loops=1)
```

#### Extrato (conta com mais partidas: 364999 partidas)

Esta é a forma da consulta do extrato sem os joins: `SELECT id FROM ledger_entries WHERE account_id = :a ORDER BY id DESC LIMIT 51`, com `OFFSET :n` ou com `AND id < :c`.

| Profundidade | Estratégia | mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções | OFFSET/keyset (mediana) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | keyset | 1.2 | 1.4 | 1.1 | 1.4 | 5 |  |
| 0 | OFFSET | 1.1 | 1.2 | 1.1 | 1.2 | 5 | 0.9x |
| 100 | keyset | 1.1 | 1.3 | 1.1 | 1.3 | 5 |  |
| 100 | OFFSET | 1.1 | 1.2 | 1.1 | 1.2 | 5 | 1.0x |
| 1.000 | keyset | 1.1 | 1.1 | 1.0 | 1.1 | 5 |  |
| 1.000 | OFFSET | 1.2 | 1.2 | 1.1 | 1.2 | 5 | 1.1x |

Planos na maior profundidade medida (1,000):

EXPLAIN ANALYZE keyset:

```text
-> Limit: 51 row(s)  (cost=142342 rows=51) (actual time=0.356..0.362 rows=51 loops=1)
    -> Filter: ((ledger_entries.account_id = 1) and (ledger_entries.id < 15641729))  (cost=142342 rows=709118) (actual time=0.355..0.36 rows=51 loops=1)
        -> Covering index range scan on ledger_entries using ix_ledger_entries_account_id_id over (account_id = 1 AND id < 15641729) (reverse)  (cost=142342 rows=709118) (actual time=0.353..0.355 rows=51 loops=1)
```

EXPLAIN ANALYZE offset:

```text
-> Limit/Offset: 51/1000 row(s)  (cost=73982 rows=51) (actual time=0.441..0.462 rows=51 loops=1)
    -> Covering index lookup on ledger_entries using ix_ledger_entries_account_id_id (account_id=1) (reverse)  (cost=73982 rows=734448) (actual time=0.377..0.439 rows=1051 loops=1)
```
<!-- /profile:large -->
