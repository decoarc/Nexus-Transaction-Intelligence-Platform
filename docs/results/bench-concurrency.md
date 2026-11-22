# Benchmark — concorrência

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

### Concorrência

`post_transfer` disparado de N threads por 20 s em cada rodada, valores de 1 a 500 centavos. **Espalhadas:** pares aleatórios entre contas `customer` ativas com saldo ≥ 10.000 centavos. **Quentes:** pares entre as 10 contas `customer` ativas de maior saldo.

transferências/s = (posted + rejected) / tempo de parede. Retries por 100 tentativas (posted + rejected + esgotadas), por código MySQL: 1213 = deadlock, 1205 = lock wait timeout. Esgotadas = erro repetível que sobrou depois dos retries (o 503 da API).

| Cenário | Threads | transferências/s | posted | rejected | latência mediana (ms) | latência p95 (ms) | retries 1213 / 100 | retries 1205 / 100 | esgotadas |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| espalhadas | 1 | 50.1 | 1003 | 0 | 19.1 | 25.3 | 0.00 | 0.00 | 0 |
| espalhadas | 4 | 144.6 | 2895 | 0 | 26.4 | 36.8 | 0.00 | 0.00 | 0 |
| espalhadas | 8 | 218.4 | 4374 | 0 | 35.2 | 48.2 | 0.00 | 0.00 | 0 |
| espalhadas | 16 | 228.7 | 4583 | 0 | 68.5 | 83.0 | 0.00 | 0.00 | 0 |
| espalhadas | 32 | 215.7 | 4331 | 0 | 142.8 | 178.6 | 0.00 | 0.00 | 0 |
| quentes | 1 | 48.7 | 975 | 0 | 19.3 | 27.7 | 0.00 | 0.00 | 0 |
| quentes | 4 | 114.1 | 2285 | 0 | 32.3 | 56.6 | 0.00 | 0.00 | 0 |
| quentes | 8 | 137.9 | 2766 | 0 | 53.0 | 106.9 | 0.00 | 0.00 | 0 |
| quentes | 16 | 147.5 | 2969 | 0 | 97.8 | 223.9 | 0.00 | 0.00 | 0 |
| quentes | 32 | 147.3 | 2986 | 0 | 188.6 | 478.2 | 0.00 | 0.00 | 0 |

`check_ledger` depois de todas as rodadas: sem violações.
<!-- /profile:medium -->
