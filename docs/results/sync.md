# Sincronização MySQL → BigQuery — perfil `medium`

O pipeline incremental da Fase 5 ([ADR-007](../adr/007-sync-incremental-por-marca-dagua.md)) rodou de ponta a ponta contra um projeto GCP real.

| | |
| --- | --- |
| MySQL | 8.4.13 no Docker Desktop (Windows 11, 22 CPUs, 32 GB) |
| Perfil | `medium` (seed 42, `--strategy load-data`): 50 000 clientes, 1,06M de transferências, 1,97M de partidas |
| BigQuery | dataset `nexus`, região `US`, cobrança sob demanda, `maximum_bytes_billed` = 10 GB por consulta |
| Data | 2026-11-23 |
| Commit | `6109c8a` |

Os bytes processados vêm da saída do `nexus sync run`; os cobrados, de `INFORMATION_SCHEMA.JOBS_BY_PROJECT`. Os load jobs (Parquet → staging) são gratuitos e não aparecem na coluna de cobrança.

## 1. Carga inicial

`nexus sync init` e depois `nexus sync run --lag 0 --quiet-db`, com a API e os workers parados. Total: **306 s**.

| Tabela | Linhas | Segundos | Bytes processados | Bytes cobrados |
| --- | ---: | ---: | ---: | ---: |
| customers | 50 000 | 13,2 | 4,4 MB | 20 MiB |
| accounts | 59 954 | 11,5 | 6,2 MB | 20 MiB |
| devices | 65 947 | 11,0 | 3,7 MB | 20 MiB |
| customer_identifiers | 150 189 | 18,1 | 9,9 MB | 20 MiB |
| account_devices | 66 999 | 10,8 | 3,2 MB | 20 MiB |
| transfers | 1 064 716 | 100,3 | 93,3 MB | 89 MiB |
| ledger_entries | 1 974 100 | 139,1 | 79,0 MB | 76 MiB |
| risk_alerts | 0 | 0,0 | 0 | 0 |

- **O tempo é quase todo de load job.** Cada lote de 100 000 linhas vira um Parquet e um load job, e cada load job leva de 1 a 4 s no BigQuery mais o envio. O `transfers` teve 11 load jobs e um MERGE de 3 s; o `ledger_entries`, 20 load jobs e um MERGE de 3 s.
- **Todo MERGE cobra no mínimo 20 MiB** (10 MB por tabela lida: destino e staging). Por isso as tabelas pequenas aparecem com 20 MiB cobrados para poucos MB processados.

## 2. Incremental

20 transferências pelo `POST /transfers` com a API no ar, a API parada, e `nexus sync run --lag 0 --quiet-db` de novo. Total: **30 s**.

| Tabela | Linhas | Segundos | Bytes processados | Bytes cobrados |
| --- | ---: | ---: | ---: | ---: |
| accounts | 40 | 10,0 | 6,2 MB | 20 MiB |
| transfers | 20 | 8,4 | 8,5 MB | 20 MiB |
| ledger_entries | 40 | 9,2 | 15,8 MB | 20 MiB |
| demais 5 | 0 | ≤ 0,1 | 0 | 0 |

- **Só o que mudou foi copiado:** as 40 contas de origem e destino (saldo e `updated_at` novos), as 20 transferências e as 40 partidas.
- **Tabela sem mudança não gera consulta.** O pipeline só chama o BigQuery quando a extração traz linhas.
- **O MERGE das tabelas só de inserção lê só a chave do destino.** O BigQuery é colunar e o MERGE sem `UPDATE` só compara `id`: 1,06M × 8 bytes = 8,5 MB no `transfers` e 1,97M × 8 bytes = 15,8 MB no `ledger_entries`. O `accounts`, que é mutável, lê as colunas que o `UPDATE` reescreve.

## 3. Reexecução

`nexus sync run --lag 0 --quiet-db` logo em seguida: **0 linhas em todas as tabelas**, 2,3 s e nenhuma consulta ao BigQuery.

## 4. Verificação

`nexus sync verify`, com o banco parado (exit 0). Cada tabela compara contagem, soma das chaves, soma dos valores em centavos e soma de `updated_at` em microssegundos:

```
customers: ok (mysql 50000/1250025000/0/89773232156758650000, destino 50000/1250025000/0/89773232156758650000; contagem/chave/valor/updated_at)
accounts: ok (mysql 59954/1797271035/0/107645290718935662578, destino 59954/1797271035/0/107645290718935662578; contagem/chave/valor/updated_at)
devices: ok (mysql 65947/2174536378/0/0, destino 65947/2174536378/0/0; contagem/chave/valor/updated_at)
customer_identifiers: ok (mysql 150189/11278442955/0/0, destino 150189/11278442955/0/0; contagem/chave/valor/updated_at)
account_devices: ok (mysql 66999/4216137988/0/120294335966894562018, destino 66999/4216137988/0/120294335966894562018; contagem/chave/valor/updated_at)
transfers: ok (mysql 1064736/566831907216/1549219563684/0, destino 1064736/566831907216/1549219563684/0; contagem/chave/valor/updated_at)
ledger_entries: ok (mysql 1974140/1948615356870/0/0, destino 1974140/1948615356870/0/0; contagem/chave/valor/updated_at)
risk_alerts: ok (mysql 0/0/0/0, destino 0/0/0/0; contagem/chave/valor/updated_at)
```

A soma de valores do `ledger_entries` é 0 nos dois lados porque débitos e créditos da partida dobrada se anulam; a do `accounts` também, porque o saldo das contas de sistema compensa o dos clientes.

Esta saída é da versão medida. Depois dela, o quarto termo virou `conteúdo`: nas append-only ele soma também o `created_at` em microssegundos e as FKs, em vez de 0, para acusar um destino com o conteúdo de outro dataset sob os mesmos ids ([ADR-007](../adr/007-sync-incremental-por-marca-dagua.md)). Os números das append-only acima não foram medidos de novo.

## 5. Pela fila de jobs

`nexus jobs enqueue sync` criou 8 jobs (um por tabela) e `nexus worker --until-empty` processou os 8 em 9,8 s, todos `succeeded`, sem linhas novas.

## Custo

Todas as consultas da fase, incluindo as 4 execuções da suíte `pytest -m bigquery` e a verificação do teto de bytes:

| Grupo | Jobs | Bytes cobrados |
| --- | ---: | ---: |
| MERGE do `medium` | 10 | 325 MiB |
| Verificação do `medium` | 7 | 98 MiB |
| Testes contra o BigQuery real | 116 | 1,10 GiB |
| Load jobs | 40 | 0 (gratuitos) |
| **Total** | | **1,52 GiB, 0,15% de 1 TiB** |

A camada gratuita é de 1 TiB de consulta por mês. A carga inicial do `medium` cabe ~3 900 vezes nela; o custo dominante passa a ser o piso de 20 MiB por MERGE, não o volume.

## O que não foi medido

- **Tráfego concorrente durante a sincronização.** Todas as rodadas foram com `--lag 0 --quiet-db`, o banco parado. O caso com escrita simultânea (marca d'água atrasada pelo `lag`, instantâneo pendente) está coberto pelos testes de integração contra o warehouse em memória, não por uma medição aqui.
- **O perfil `large`.** Com 10,4M de transferências, a carga inicial deve levar dezenas de minutos de load jobs e ainda caber com folga na camada gratuita, mas não foi rodada.
- **Custo de armazenamento.** As tabelas do `medium` ocupam algumas centenas de MB, dentro dos 10 GB gratuitos; não foi acompanhado por um mês.
