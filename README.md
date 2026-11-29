# Nexus — Transaction Intelligence Platform

[![CI](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml)

**English** · [Português (Brasil)](README.pt-BR.md) · [Español](README.es.md)

A transaction intelligence platform in Python and MySQL, with BigQuery Graph as an optional analytical layer. See the [spec](spec.md).

> The linked documents (spec, ADRs, benchmark reports) and the dashboard are in Portuguese.

![Dashboard: alerts, evidence and the neighborhood graph](docs/demo.gif)

What the project demonstrates:

- **A transactional core that stays correct under concurrency:** double-entry ledger, ordered `FOR UPDATE` locks, deadlock retry and atomic idempotency, proven by tests against a real MySQL (concurrency, Hypothesis).
- **Risk detection in SQL:** window functions, a recursive CTE and self-joins, with precision and recall measured against planted scenarios.
- **A job queue inside MySQL itself** with `SKIP LOCKED`, backoff, orphan recovery and graceful shutdown.
- **Every performance claim comes with a number:** versioned benchmarks for indexes, pagination, bulk loading, concurrency and partitioning, with `EXPLAIN ANALYZE`.
- **Decisions recorded in ADRs,** including where the number went against intuition (keeping foreign keys instead of partitioning).

## Architecture

```
Synthetic data generator (Python) ──► ground truth (labeled scenarios)
               │
               ▼
        MySQL 8.4 (source of truth)
   ledger · idempotency · alerts · jobs
               │
     ┌─────────┼──────────────┐
     ▼         ▼              ▼
  FastAPI   Job Worker     Risk rules
  (API)     (SKIP LOCKED)  (SQL + Python)
               │
               ▼  [optional, phases 5–7]
     Parquet export ──► BigQuery ──► Property Graph + GQL
               │
               ▼
     Minimal dashboard (alerts + account graph)
```

MySQL is the only source of truth. BigQuery is derived and can be rebuilt ([ADR-001](docs/adr/001-mysql-fonte-da-verdade.md)), and `docker compose up` brings up the whole core without cloud credentials.

## Prerequisites

- Docker (Docker Desktop on Windows)
- [uv](https://docs.astral.sh/uv/)

## Getting started

```bash
cp .env.example .env          # set NEXUS_PII_PEPPER
docker compose up -d          # MySQL 8.4
uv sync
uv run poe migrate            # apply the migrations
uv run poe seed               # generate and load the "small" profile
uv run poe check              # lint, formatting, types and tests
```

With `NEXUS_BQ_PROJECT` in `.env`, `poe check` also runs the `-m bigquery` tests against the real BigQuery, and those are billed ([GCP setup](docs/gcp-setup.md#6-variáveis-do-nexus)).

For larger volumes, load with `LOAD DATA LOCAL INFILE`, which is ~2x faster than batched inserts ([benchmark](docs/results/bench-load.md)):

```bash
uv run nexus seed --profile medium --strategy load-data --reset   # ~1M transfers
```

## Synthetic data

`nexus seed --profile {tiny,small,medium,large} --seed 42 [--reset]` generates customers, accounts, devices and transfers deterministically (the same seed always produces the same data) and plants suspicious scenarios recorded in `ground_truth_cases`: transfer rings, smurfing, bursts, shared devices and shared phones. At the end, the command checks the ledger invariants.

| Profile | Customers | Days | Transfers | Load |
| ------- | --------- | ---- | --------- | ---- |
| small   | 2,000     | 30   | ~12.7k    | ~3 s (batched inserts) |
| medium  | 50,000    | 90   | ~1.06M    | 49 s with `LOAD DATA`, 99 s batched (load only, without generation) |
| large   | 300,000   | 180  | ~10.4M    | 13 min with `LOAD DATA`, 20 min batched (load only) |

`--strategy load-data` writes the dataset to CSV and loads it with `LOAD DATA LOCAL INFILE`, with the same result as `executemany` (a test compares the two).

## Transfer API

Start the API:

```bash
docker compose up -d --build   # MySQL + API at http://127.0.0.1:8000
# or, outside Docker:
uv run poe api
```

Interactive docs live at `http://127.0.0.1:8000/docs`. Accounts and transfers are identified by their public UUID, never by the internal id.

| Method and route | What it does |
| --- | --- |
| `POST /transfers` | Transfers between two accounts. Requires the `Idempotency-Key` header |
| `GET /accounts/{id}` | Account balance and status |
| `GET /accounts/{id}/entries?limit&cursor` | Statement (the account's entries), newest first |
| `GET /transfers?account_id&status&created_from&created_to&limit&cursor` | Transfers by filter |
| `GET /health` | Checks the database connection |

Lists use keyset pagination: the response carries `next_cursor`, which goes in the `cursor` parameter of the next page (`limit` from 1 to 200, default 50).

`POST /transfers` responses:

| Case | Status | Writes |
| --- | --- | --- |
| Transfer posted | `201` | `posted` transfer, 2 entries and balances |
| Insufficient funds, or frozen/closed account | `422` | `rejected` transfer with the reason (`insufficient_funds`, `source_inactive`, `destination_inactive`) |
| Account not found | `404` | nothing |
| Invalid amount, source = destination, `system` account | `422` | nothing |
| Missing or invalid `Idempotency-Key` | `400` | nothing |
| Same key, same request | original response + `Idempotent-Replayed: true` | nothing |
| Same key, different request | `409` | nothing |
| Database busy after 3 retries | `503` + `Retry-After` | nothing |

Example, after `uv run poe seed`:

```bash
# two UUIDs of accounts with a balance
docker compose exec mysql mysql -unexus -pnexus nexus -N -e \
  "SELECT BIN_TO_UUID(public_id) FROM accounts WHERE kind='customer' ORDER BY balance_cents DESC LIMIT 2"

curl -i -X POST http://127.0.0.1:8000/transfers \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" \
  -d '{"source_account_id":"<uuid-1>","destination_account_id":"<uuid-2>","amount_cents":1500}'
# repeating the same command returns the same transfer with "Idempotent-Replayed: true"
```

How consistency is guaranteed:

- A single `READ COMMITTED` transaction writes the idempotency key, locks both accounts with `SELECT ... FOR UPDATE` in ascending id order, decides the outcome and writes the transfer, entries and balances ([ADR-003](docs/adr/003-ledger-partidas-dobradas.md)).
- Deadlocks (1213) and lock wait timeouts (1205) retry the whole transaction with backoff.
- Idempotency is atomic with the transfer and safe for concurrent requests with the same key ([ADR-004](docs/adr/004-idempotencia.md)).
- Database access is synchronous, because the bottleneck is the row lock, not I/O wait ([ADR-008](docs/adr/008-acesso-sincrono.md)).
- The tests prove it against a real MySQL: 50 concurrent transfers from the same account post exactly the ones the balance covers, random sequences (Hypothesis) preserve the ledger invariants, and a real deadlock is absorbed by the retry.

Logs are JSON, one per request, with a `request_id` (the client's `X-Request-ID` header is reused or generated).

## Risk detection

Five SQL rules, orchestrated in Python, write alerts with evidence to `risk_alerts` and `alert_evidence`:

| Rule | MySQL technique | Targets |
| --- | --- | --- |
| `high_frequency` | window function `COUNT(*) OVER (... RANGE INTERVAL 60 MINUTE PRECEDING)` | bursts of transfers |
| `destination_concentration` | distinct sources per 24 h window (correlated subquery; MySQL has no `COUNT(DISTINCT) OVER`) | smurfing |
| `circular_transfer` | recursive CTE with accumulated path, time ordering and a depth limit | rings of 3 to 6 accounts within 72 h |
| `shared_device` | self-join on `account_devices` + `ROW_NUMBER()` | a device used by 3+ customers |
| `shared_identifier` | self-join on `customer_identifiers` (hashes) + `ROW_NUMBER()` | phone/e-mail/address shared by 3+ customers |

```bash
uv run nexus detect                      # whole data period; --from/--to/--rule to narrow it
uv run poe report                        # seed small → detect → docs/results/precision-recall.md
```

Re-running does not duplicate alerts (unique key per rule, version, account and day), and running the period in slices gives the same result as running it whole. Each rule's parameters are versioned in `risk_rules`.

The [precision and recall report](docs/results/precision-recall.md) compares each rule with the scenarios the generator planted. The sharing rules sit around 32–38% precision with 100% recall, because legitimate families also share an address and a device. The transfer rules reach 100%, but the report itself explains why that number says more about the synthetic noise (at most 2 transfers per hour outside the scenarios) than about production performance.

## Job queue

Detection also runs in the background, through a queue in the `analysis_jobs` table itself, with no Redis or Celery ([ADR-006](docs/adr/006-fila-em-mysql.md)). Several workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED`: each skips the rows another has already locked, so no job is processed by two workers at once and no worker waits.

```
 queued ──claim──► running ──ok──► succeeded
   ▲                  ├── transient error ──► queued again, waiting 5 s, 10 s, 20 s ... up to 300 s
   │                  ├── 5th failure ──────► dead
   │                  └── permanent error ──► failed (unknown type, invalid payload)
   └── dead worker: a job running for more than 10 min goes back to the queue
```

```bash
docker compose up -d --build --scale worker=3   # MySQL, API and 3 workers
uv run nexus jobs enqueue detect                # one job per transfer rule and day,
                                                # one per sharing rule over the period
uv run nexus jobs status                        # jobs by type and status, latest errors
uv run nexus jobs enqueue purge-idempotency     # delete expired idempotency keys
uv run nexus worker --until-empty               # a local worker that exits when the queue is empty
```

- The job runs outside the transaction that claimed it. When it finishes, the worker only writes the result if the job is still its own; if it was recovered as an orphan in the meantime, the result is discarded.
- `docker compose stop worker` sends SIGTERM: the worker finishes the job in progress and exits without claiming another.
- Delivery is *at least once*, and jobs are idempotent: running detection through the queue with 3 workers yields exactly the same alerts as `nexus detect` over the whole period (there is a test for it).
- Worker logs are JSON with `job_id`, `job_type`, `attempt` and `worker_id`.

## Analytical layer (BigQuery)

An incremental copy of the 8 business tables goes to BigQuery, for analysis without loading the transactional database ([ADR-007](docs/adr/007-sync-incremental-por-marca-dagua.md)). It is optional: without `NEXUS_BQ_PROJECT`, the rest of the system runs the same.

1. Each table has a watermark in MySQL's `sync_state`: the last `id` (insert-only tables) or the last `(updated_at, id)` (mutable tables), always with a lag margin (5 min) so as not to skip transactions that have not committed yet.
2. Rows past the watermark are exported in Parquet batches and uploaded by load job (free) to a staging table.
3. An idempotent `MERGE` moves staging into the final table: it inserts what is missing and, in mutable tables, only updates rows with a newer `updated_at`. Repeating a run duplicates nothing.
4. The watermark only advances after the `MERGE`; a failure midway makes the next run repeat the batch.

```bash
uv run nexus sync init                      # dataset and tables (partitioned and clustered)
uv run nexus sync run --lag 0 --quiet-db    # initial load, with writes stopped
uv run nexus sync run                       # incremental runs, with the database in use
uv run nexus sync status                    # each table's watermark
uv run nexus sync verify                    # counts and checksums MySQL × BigQuery (database idle)
uv run nexus jobs enqueue sync              # or through the queue: one job per table
uv run nexus sync init --recreate           # after `nexus seed --reset`: recreate the destination
```

The initial load runs without a margin because, with the default margin, the watermark of insert-only tables only advances once a snapshot matures, and the next run would copy everything again. After `nexus seed --reset`, ids restart at 1 and `sync_state` is cleared: `sync run` refuses a destination that has rows but no watermark, and `nexus sync init --recreate` recreates the destination tables before the new load (with writes stopped).

The [setup guide](docs/gcp-setup.md) creates the GCP project, the budget alert and the credentials. Every query carries `maximum_bytes_billed`. On the `medium` profile, the initial load took 5 min, the next 20 transfers 30 s, and the whole phase, tests included, billed 1.5 GiB, 0.15% of the free tier ([results](docs/results/sync.md)).

## Graph (BigQuery Graph and GQL)

On top of the synced tables, a Property Graph (`nexus_graph`) links customers, accounts and devices. Transfers come in two ways: one edge per transfer, for the temporal question, and one per account pair, for the structural ones ([ADR-010](docs/adr/010-grafo-sobre-visoes.md)). The same four questions exist as a recursive CTE (MySQL) and in GQL, side by side in `src/nexus/graph/queries/`:

| Question | What it answers |
| --- | --- |
| Q1 | Temporal rings: money that leaves and returns to the account within 72 h, the `circular_transfer` rule |
| Q2 | Structural rings of k accounts passing through seed accounts |
| Q3 | An account's neighborhood at 1 to 3 hops, with the shortest distance |
| Q4 | Accounts linked by a shared device or identifier |

```bash
uv run nexus graph init                                   # views and graph (idempotent)
uv run nexus graph query q3 --account 42 --depth 2        # on both engines, with a cross-check
uv run nexus bench graph --profile medium --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
```

Benchmark 5 returned the same sets on both engines in all 58 cells where both finished, and no engine won every time. Timings compare the BigQuery job time with MySQL wall time; BigQuery wall time adds about 1–1.5 s. On Q1, BigQuery wins 12 of 20 cells by job time (7 by wall time), in the 7- and 30-day windows and at shallow depths over the whole period. But MySQL wins the rule's configuration: it looks for rings of 3 to 6 transfers, and at depth 6 over the whole period MySQL takes 10.6 s against more than 120 s. The CTE prunes by time order, something BigQuery's GQL cannot express inside the quantifier. MySQL also wins Q4. GQL wins the purely structural questions (Q2 and Q3), with queries of 8 to 11 lines against 33 to 36. That is why the rule stays in MySQL, and the graph serves investigation ([results](docs/results/bench-graph.md)).

## Dashboard

A single screen at `/` lists the alerts, shows each one's evidence as text and draws the neighborhood graph (accounts, customers, devices and identifiers), read from MySQL only. The data is synthetic, and each alert carries a badge comparing it with the generator's answer key: planted fraud, false positive or a case from another scenario. The rules strip shows each rule's precision and recall.

```bash
uv run poe demo    # seed the small profile (seed 42) and run detection
uv run poe api     # start the API; the dashboard is at http://localhost:8000
```

To regenerate the GIF above, with the API running (the dependencies are in the `demo` group, outside `dev`):

```bash
uv run --group demo playwright install chromium
uv run --group demo python scripts/demo_gif.py    # writes docs/demo.gif
```

## Benchmarks

The numbers below come from two profiles, both on MySQL 8.4 with a 4 GiB buffer pool: `medium` (1.06M transfers) and `large` (10.4M). The [summary](docs/results/benchmarks.md) gives each benchmark's question and the command to reproduce it, and each report includes the environment, every repetition and the `EXPLAIN ANALYZE` output.

| Benchmark | 1M transfers | 10M transfers |
| --- | --- | --- |
| [Indexes](docs/results/bench-index.md) | Account statement and transfers: ~1 ms with an index, 135–270 ms without (150–250x). | With an index, still ~1–2 ms. Without, 0.7–2.7 s (800–1,650x). |
| [Indexes that don't help](docs/results/bench-index.md) | In two risk-rule queries, the index is not used by the plan (1.0–1.1x). | Same result. The shared-device rule goes from 0.4 s to 4.3 s, because it scans every account. |
| [Keyset × OFFSET](docs/results/bench-pagination.md) | At depth 1,000,000: keyset 2.4 ms, OFFSET 121 ms (50x). | At depth 5,000,000: keyset 1.2 ms, OFFSET 461 ms (399x). |
| [Bulk loading](docs/results/bench-load.md) | `LOAD DATA` 49 s, batched `executemany` 99 s, single-row inserts ~6 h (extrapolated). | `LOAD DATA` 13 min, `executemany` 20 min, single-row inserts ~74 h (extrapolated). |
| [Concurrency](docs/results/bench-concurrency.md) | Saturates at ~229 transfers/s (16 threads) and ~147/s on hot accounts. Zero deadlocks. | ~215/s and ~149/s. Zero deadlocks, no ledger violations. |
| [Partitioning × FKs](docs/results/bench-partition.md) | Partitioning wins on a month's sum (2.3x) and on purging (28 ms vs 8 s). Ties on the transactional path. | Month's sum 4.6x faster, purge in 31 ms vs 67 s. Ties on the transactional path. The FKs stay ([ADR-005](docs/adr/005-particionamento-x-foreign-keys.md)). |
| [Recursive CTE × GQL](docs/results/bench-graph.md) | Same sets on both engines. MySQL wins the temporal ring at depth 6 (10.6 s vs more than 120 s) and the component (0.6 s vs 6 s). GQL wins the structural ring and the neighborhood (1.4–9.5 s vs 12.6–16.1 s, BigQuery job time). | — |

```bash
uv run nexus bench all --profile medium --reset --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
uv run nexus bench index --profile medium        # a single benchmark
```

## Decisions (ADRs)

Each architectural choice has an ADR with context, rejected alternatives and consequences, including the ones left unmeasured. The right-hand column sums up the reason.

| ADR | Decision | Why |
| --- | --- | --- |
| [001](docs/adr/001-mysql-fonte-da-verdade.md) | MySQL as the source of truth; BigQuery derived and optional | Two sources of truth would conflict, and requiring a GCP account would stop reviewers from running the project |
| [002](docs/adr/002-dinheiro-em-centavos.md) | Money in cents (`BIGINT`) | `FLOAT` is not exact, and `DECIMAL` becomes `Decimal` in Python, easy to mix with `float` by mistake |
| [003](docs/adr/003-ledger-partidas-dobradas.md) | Double-entry ledger, materialized balance, `READ COMMITTED` and ordered locks | The `FOR UPDATE` locks already serialize whoever touches the same account; `REPEATABLE READ` would only add gap locks. Locking by id order prevents deadlocks between A→B and B→A (zero deadlocks in the benchmark) |
| [004](docs/adr/004-idempotencia.md) | Idempotency in a dedicated table, with a request hash | Written in the same transaction as the transfer: either both exist or neither does. Redis would not be atomic with the database |
| [005](docs/adr/005-particionamento-x-foreign-keys.md) | Keep the foreign keys instead of partitioning by date | Partitioning only wins on monthly sums and purging, which the append-only ledger doesn't use, and ties on the transactional path. It would cost the FKs and the uniqueness of `public_id` |
| [006](docs/adr/006-fila-em-mysql.md) | Queue in MySQL with `SKIP LOCKED` instead of Celery/Redis | No extra service, and enqueuing can be atomic with other writes |
| [007](docs/adr/007-sync-incremental-por-marca-dagua.md) | Incremental sync to BigQuery by watermark with a lag margin, staging and `MERGE` | Ids commit out of order under concurrency; without the margin, the sync would skip rows. The `MERGE` makes repeating a run harmless |
| [008](docs/adr/008-acesso-sincrono.md) | Synchronous SQLAlchemy | The bottleneck is the row lock in the database, not I/O wait, and async would not raise throughput |
| [009](docs/adr/009-hash-de-dados-pessoais.md) | HMAC-SHA256 with a pepper for personal linking data | Without a secret, phones and e-mails can be reversed with a dictionary; a per-row salt would destroy the equality that linking needs |
| [010](docs/adr/010-grafo-sobre-visoes.md) | Property Graph over views of the synced tables, with one edge per transfer and one per account pair | Views never fall behind the sync. The per-transfer edge keeps the time order the ring rule needs |
