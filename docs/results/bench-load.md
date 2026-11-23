# Benchmark — carga em massa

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

### Carga em massa

CSVs do perfil: reaproveitado do cache.

| Estratégia | transfers (linhas/s) | ledger_entries (linhas/s) | total mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções |
| --- | --- | --- | --- | --- | --- | --- | --- |
| executemany (lotes de 5 000) | 28,141 | 42,978 | 98518.4 | 98853.1 | 96208.6 | 98853.1 | 3 |
| LOAD DATA | 55,351 | 98,714 | 48927.7 | 53913.5 | 47632.1 | 53913.5 | 3 |
| LOAD DATA com unique_checks=0, foreign_key_checks=0 (só para carga inicial confiável) | 65,269 | 137,839 | 39973.6 | 40444.6 | 38780.1 | 40444.6 | 3 |
| inserts individuais (extrapolado de 296336 linhas) | 128 (medido na amostra) | 141 (medido na amostra) | 22287132.1 (extrapolado) | — | — | — | 1 |

Os inserts individuais usam uma linha por INSERT com commit; o tempo é extrapolado linearmente da amostra para as 1064716 transferências e 1974100 partidas do perfil.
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

### Carga em massa

CSVs do perfil: reaproveitado do cache.

| Estratégia | transfers (linhas/s) | ledger_entries (linhas/s) | total mediana (ms) | p95 (ms) | mín (ms) | máx (ms) | execuções |
| --- | --- | --- | --- | --- | --- | --- | --- |
| executemany (lotes de 5 000) | 20,923 | 32,346 | 1203763.7 | — | — | — | 1 |
| LOAD DATA | 30,230 | 57,914 | 774274.4 | — | — | — | 1 |
| LOAD DATA com unique_checks=0, foreign_key_checks=0 (só para carga inicial confiável) | 33,977 | 72,494 | 671312.5 | — | — | — | 1 |
| inserts individuais (extrapolado de 300000 linhas) | 108 (medido na amostra) | 112 (medido na amostra) | 265627187.3 (extrapolado) | — | — | — | 1 |

Os inserts individuais usam uma linha por INSERT com commit; o tempo é extrapolado linearmente da amostra para as 10378839 transferências e 19071598 partidas do perfil.
<!-- /profile:large -->
