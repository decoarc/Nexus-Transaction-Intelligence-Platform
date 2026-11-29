# Nexus — Transaction Intelligence Platform

[![CI](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml)

[English](README.md) · [Português (Brasil)](README.pt-BR.md) · **Español**

Plataforma de inteligencia transaccional en Python y MySQL, con BigQuery Graph como capa analítica opcional. Consulta la [spec](spec.md).

> Los documentos enlazados (spec, ADRs, informes de benchmarks) y el dashboard están en portugués.

![Dashboard: alertas, evidencias y grafo del vecindario](docs/demo.gif)

Lo que demuestra el proyecto:

- **Núcleo transaccional correcto bajo concurrencia:** ledger de partida doble, bloqueos `FOR UPDATE` en orden, reintento ante deadlocks e idempotencia atómica, demostrados con tests contra un MySQL real (concurrencia, Hypothesis).
- **Detección de riesgo en SQL:** window functions, CTE recursiva y self-joins, con precisión y recall medidos frente a escenarios sembrados.
- **Cola de jobs en el propio MySQL** con `SKIP LOCKED`, backoff, recuperación de huérfanos y apagado ordenado.
- **Toda afirmación de rendimiento lleva un número:** benchmarks versionados de índices, paginación, carga masiva, concurrencia y particionamiento, con `EXPLAIN ANALYZE`.
- **Decisiones registradas en ADRs,** incluso donde el número contradijo la intuición (mantener las FKs en lugar de particionar).

## Arquitectura

```
Generador de datos sintéticos (Python) ──► ground truth (escenarios etiquetados)
               │
               ▼
        MySQL 8.4 (fuente de verdad)
   ledger · idempotencia · alertas · jobs
               │
     ┌─────────┼──────────────┐
     ▼         ▼              ▼
  FastAPI   Job Worker     Reglas de riesgo
  (API)     (SKIP LOCKED)  (SQL + Python)
               │
               ▼  [opcional, fases 5–7]
     Export Parquet ──► BigQuery ──► Property Graph + GQL
               │
               ▼
     Dashboard mínimo (alertas + grafo de la cuenta)
```

MySQL es la única fuente de verdad. BigQuery es derivado y puede reconstruirse ([ADR-001](docs/adr/001-mysql-fonte-da-verdade.md)), y `docker compose up` levanta todo el núcleo sin credenciales de nube.

## Requisitos previos

- Docker (Docker Desktop en Windows)
- [uv](https://docs.astral.sh/uv/)

## Cómo ejecutarlo

```bash
cp .env.example .env          # ajusta NEXUS_PII_PEPPER
docker compose up -d          # MySQL 8.4
uv sync
uv run poe migrate            # aplica las migraciones
uv run poe seed               # genera y carga el perfil "small"
uv run poe check              # lint, formato, tipos y tests
```

Con `NEXUS_BQ_PROJECT` en `.env`, `poe check` también ejecuta los tests `-m bigquery` contra el BigQuery real, y esos tienen costo ([configuración de GCP](docs/gcp-setup.md#6-variáveis-do-nexus)).

Para volúmenes mayores, carga con `LOAD DATA LOCAL INFILE`, que es ~2x más rápido que los inserts por lotes ([benchmark](docs/results/bench-load.md)):

```bash
uv run nexus seed --profile medium --strategy load-data --reset   # ~1M de transferencias
```

## Datos sintéticos

`nexus seed --profile {tiny,small,medium,large} --seed 42 [--reset]` genera clientes, cuentas, dispositivos y transferencias de forma determinista (la misma semilla siempre produce los mismos datos) y siembra escenarios sospechosos registrados en `ground_truth_cases`: anillos de transferencias, smurfing, ráfagas, dispositivo compartido y teléfono compartido. Al final, el comando verifica los invariantes del ledger.

| Perfil | Clientes | Días | Transferencias | Carga |
| ------ | -------- | ---- | -------------- | ----- |
| small  | 2 000    | 30   | ~12,7 mil      | ~3 s (inserts por lotes) |
| medium | 50 000   | 90   | ~1,06M         | 49 s con `LOAD DATA`, 99 s por lotes (solo la carga, sin la generación) |
| large  | 300 000  | 180  | ~10,4M         | 13 min con `LOAD DATA`, 20 min por lotes (solo la carga) |

`--strategy load-data` escribe el dataset en CSV y lo carga con `LOAD DATA LOCAL INFILE`, con el mismo resultado que `executemany` (hay un test que compara ambos).

## API de transferencias

Levantar la API:

```bash
docker compose up -d --build   # MySQL + API en http://127.0.0.1:8000
# o, fuera de Docker:
uv run poe api
```

La documentación interactiva está en `http://127.0.0.1:8000/docs`. Las cuentas y transferencias se identifican por su UUID público, nunca por el id interno.

| Método y ruta | Qué hace |
| --- | --- |
| `POST /transfers` | Transfiere entre dos cuentas. Exige el header `Idempotency-Key` |
| `GET /accounts/{id}` | Saldo y estado de la cuenta |
| `GET /accounts/{id}/entries?limit&cursor` | Extracto (asientos de la cuenta), el más reciente primero |
| `GET /transfers?account_id&status&created_from&created_to&limit&cursor` | Transferencias por filtro |
| `GET /health` | Verifica la conexión con la base de datos |

Las listas se paginan por keyset: la respuesta trae `next_cursor`, que va en el parámetro `cursor` de la página siguiente (`limit` de 1 a 200, 50 por defecto).

Respuestas de `POST /transfers`:

| Situación | Status | Escribe |
| --- | --- | --- |
| Transferencia efectuada | `201` | transferencia `posted`, 2 asientos y saldos |
| Sin saldo, o cuenta congelada/cerrada | `422` | transferencia `rejected` con el motivo (`insufficient_funds`, `source_inactive`, `destination_inactive`) |
| Cuenta inexistente | `404` | nada |
| Monto inválido, origen = destino, cuenta `system` | `422` | nada |
| `Idempotency-Key` ausente o inválida | `400` | nada |
| Misma clave, misma solicitud | respuesta original + `Idempotent-Replayed: true` | nada |
| Misma clave, solicitud distinta | `409` | nada |
| Base ocupada tras 3 reintentos | `503` + `Retry-After` | nada |

Ejemplo, después de `uv run poe seed`:

```bash
# dos UUIDs de cuentas con saldo
docker compose exec mysql mysql -unexus -pnexus nexus -N -e \
  "SELECT BIN_TO_UUID(public_id) FROM accounts WHERE kind='customer' ORDER BY balance_cents DESC LIMIT 2"

curl -i -X POST http://127.0.0.1:8000/transfers \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" \
  -d '{"source_account_id":"<uuid-1>","destination_account_id":"<uuid-2>","amount_cents":1500}'
# repetir el mismo comando devuelve la misma transferencia con "Idempotent-Replayed: true"
```

Cómo se garantiza la consistencia:

- Una única transacción en `READ COMMITTED` escribe la clave de idempotencia, bloquea ambas cuentas con `SELECT ... FOR UPDATE` en orden ascendente de id, decide el resultado y escribe la transferencia, los asientos y los saldos ([ADR-003](docs/adr/003-ledger-partidas-dobradas.md)).
- Los deadlocks (1213) y lock wait timeouts (1205) repiten toda la transacción con backoff.
- La idempotencia es atómica con la transferencia y segura ante solicitudes simultáneas con la misma clave ([ADR-004](docs/adr/004-idempotencia.md)).
- El acceso a la base es síncrono, porque el cuello de botella es el bloqueo de fila y no la espera de I/O ([ADR-008](docs/adr/008-acesso-sincrono.md)).
- Los tests lo demuestran contra un MySQL real: 50 transferencias simultáneas desde la misma cuenta efectúan exactamente las que cubre el saldo, secuencias aleatorias (Hypothesis) preservan los invariantes del ledger, y un deadlock real es absorbido por el reintento.

Los logs salen en JSON, uno por solicitud, con `request_id` (se reutiliza el header `X-Request-ID` del cliente o se genera uno).

## Detección de riesgo

Cinco reglas en SQL, orquestadas en Python, escriben alertas con evidencias en `risk_alerts` y `alert_evidence`:

| Regla | Técnica en MySQL | Persigue |
| --- | --- | --- |
| `high_frequency` | window function `COUNT(*) OVER (... RANGE INTERVAL 60 MINUTE PRECEDING)` | ráfagas de envíos |
| `destination_concentration` | orígenes distintos por ventana de 24 h (subconsulta correlacionada; MySQL no tiene `COUNT(DISTINCT) OVER`) | smurfing |
| `circular_transfer` | CTE recursiva con camino acumulado, orden temporal y límite de profundidad | anillos de 3 a 6 cuentas en 72 h |
| `shared_device` | self-join en `account_devices` + `ROW_NUMBER()` | dispositivo de 3+ clientes |
| `shared_identifier` | self-join en `customer_identifiers` (hashes) + `ROW_NUMBER()` | teléfono/e-mail/dirección de 3+ clientes |

```bash
uv run nexus detect                      # todo el período de los datos; --from/--to/--rule para acotar
uv run poe report                        # seed small → detect → docs/results/precision-recall.md
```

Volver a ejecutar no duplica alertas (clave única por regla, versión, cuenta y día), y ejecutar el período por partes da el mismo resultado que ejecutarlo entero. Los parámetros de cada regla se versionan en `risk_rules`.

El [informe de precisión y recall](docs/results/precision-recall.md) compara cada regla con los escenarios sembrados por el generador. Las reglas de compartición rondan el 32–38% de precisión con 100% de recall, porque las familias legítimas también comparten dirección y dispositivo. Las reglas de transferencia llegan al 100%, pero el propio informe explica por qué ese número dice más sobre el ruido sintético (como máximo 2 envíos por hora fuera de los escenarios) que sobre el rendimiento en producción.

## Cola de jobs

La detección también se ejecuta en segundo plano, mediante una cola en la propia tabla `analysis_jobs`, sin Redis ni Celery ([ADR-006](docs/adr/006-fila-em-mysql.md)). Varios workers toman jobs con `SELECT ... FOR UPDATE SKIP LOCKED`: cada uno salta las filas que otro ya bloqueó, así que ningún job lo procesan dos workers a la vez y ningún worker se queda esperando.

```
 queued ──claim──► running ──ok──► succeeded
   ▲                  ├── error transitorio ──► queued otra vez, esperando 5 s, 10 s, 20 s ... hasta 300 s
   │                  ├── 5.º fallo ──────────► dead
   │                  └── error permanente ───► failed (tipo desconocido, payload inválido)
   └── worker caído: un job running por más de 10 min vuelve a la cola
```

```bash
docker compose up -d --build --scale worker=3   # MySQL, API y 3 workers
uv run nexus jobs enqueue detect                # un job por regla de transferencia y día,
                                                # uno por regla de compartición en el período
uv run nexus jobs status                        # jobs por tipo y estado, últimos errores
uv run nexus jobs enqueue purge-idempotency     # borra claves de idempotencia vencidas
uv run nexus worker --until-empty               # un worker local que sale cuando la cola se vacía
```

- El job se ejecuta fuera de la transacción que lo tomó. Al terminar, el worker solo escribe el resultado si el job sigue siendo suyo; si fue recuperado como huérfano mientras tanto, el resultado se descarta.
- `docker compose stop worker` envía SIGTERM: el worker termina el job en curso y sale sin tomar otro.
- La entrega es *al menos una vez*, y los jobs son idempotentes: ejecutar la detección por la cola, con 3 workers, da exactamente las mismas alertas que `nexus detect` sobre todo el período (hay un test para eso).
- Los logs del worker salen en JSON con `job_id`, `job_type`, `attempt` y `worker_id`.

## Capa analítica (BigQuery)

Una copia incremental de las 8 tablas de negocio va a BigQuery, para analizar sin cargar la base transaccional ([ADR-007](docs/adr/007-sync-incremental-por-marca-dagua.md)). Es opcional: sin `NEXUS_BQ_PROJECT`, el resto del sistema funciona igual.

1. Cada tabla tiene una marca de agua en el `sync_state` de MySQL: el último `id` (tablas solo de inserción) o el último `(updated_at, id)` (tablas mutables), siempre con un margen de retraso (5 min) para no saltarse transacciones que aún no hicieron commit.
2. Las filas posteriores a la marca salen en lotes de Parquet y se suben por load job (gratuito) a una tabla de staging.
3. Un `MERGE` idempotente lleva el staging a la tabla final: inserta lo que falta y, en las mutables, solo actualiza con un `updated_at` más nuevo. Repetir la ronda no duplica nada.
4. La marca solo avanza después del `MERGE`; un fallo a mitad de camino hace que la siguiente ronda repita el lote.

```bash
uv run nexus sync init                      # dataset y tablas (particionadas y agrupadas)
uv run nexus sync run --lag 0 --quiet-db    # carga inicial, con las escrituras detenidas
uv run nexus sync run                       # rondas incrementales, con la base en uso
uv run nexus sync status                    # marca de agua de cada tabla
uv run nexus sync verify                    # conteos y checksums MySQL × BigQuery (base detenida)
uv run nexus jobs enqueue sync              # o por la cola: un job por tabla
uv run nexus sync init --recreate           # después de `nexus seed --reset`: recrea el destino
```

La carga inicial va sin margen porque, con el margen por defecto, la marca de las tablas solo de inserción solo avanza cuando madura una instantánea, y la ronda siguiente volvería a copiarlo todo. Después de `nexus seed --reset`, los ids vuelven a empezar en 1 y se borra el `sync_state`: `sync run` rechaza un destino con filas y sin marca, y `nexus sync init --recreate` recrea las tablas de destino antes de la nueva carga (con las escrituras detenidas).

La [guía de configuración](docs/gcp-setup.md) crea el proyecto de GCP, la alerta de presupuesto y las credenciales. Toda consulta sale con `maximum_bytes_billed`. En el perfil `medium`, la carga inicial tardó 5 min, las 20 transferencias siguientes 30 s, y toda la fase, tests incluidos, costó 1,5 GiB, el 0,15% de la capa gratuita ([resultados](docs/results/sync.md)).

## Grafo (BigQuery Graph y GQL)

Sobre las tablas sincronizadas, un Property Graph (`nexus_graph`) conecta clientes, cuentas y dispositivos. Las transferencias entran de dos formas: una arista por transferencia, para la pregunta temporal, y una por par de cuentas, para las estructurales ([ADR-010](docs/adr/010-grafo-sobre-visoes.md)). Las mismas cuatro preguntas existen como CTE recursiva (MySQL) y en GQL, lado a lado en `src/nexus/graph/queries/`:

| Pregunta | Qué responde |
| --- | --- |
| Q1 | Anillos temporales: dinero que sale y vuelve a la cuenta en hasta 72 h, la regla `circular_transfer` |
| Q2 | Anillos estructurales de k cuentas que pasan por cuentas semilla |
| Q3 | Vecindario de una cuenta a 1–3 saltos, con la distancia mínima |
| Q4 | Cuentas conectadas por un dispositivo o identificador compartido |

```bash
uv run nexus graph init                                   # vistas y grafo (idempotente)
uv run nexus graph query q3 --account 42 --depth 2        # en ambos motores, con verificación cruzada
uv run nexus bench graph --profile medium --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
```

El benchmark 5 dio los mismos conjuntos en ambos motores en las 58 celdas en que los dos terminaron, y ningún motor ganó siempre. Los tiempos comparan el job de BigQuery con el tiempo de pared de MySQL; el tiempo de pared de BigQuery suma cerca de 1–1,5 s. En Q1, BigQuery gana 12 de 20 celdas por tiempo de job (7 por tiempo de pared), en las ventanas de 7 y 30 días y en las profundidades bajas del período completo. Pero MySQL gana en la configuración de la regla: busca anillos de 3 a 6 transferencias, y a profundidad 6 sobre todo el período MySQL tarda 10,6 s frente a más de 120 s. La CTE poda por orden temporal, algo que el GQL de BigQuery no puede expresar dentro del cuantificador. MySQL también gana Q4. GQL gana las preguntas puramente estructurales (Q2 y Q3), con consultas de 8 a 11 líneas frente a 33 a 36. Por eso la regla se queda en MySQL, y el grafo sirve para la investigación ([resultados](docs/results/bench-graph.md)).

## Dashboard

Una única pantalla en `/` lista las alertas, muestra las evidencias de cada una en texto y dibuja el grafo del vecindario (cuentas, clientes, dispositivos e identificadores), leído solo de MySQL. Los datos son sintéticos, y cada alerta lleva una insignia que la compara con la clave de respuestas del generador: fraude sembrado, falso positivo o caso de otro escenario. La franja de reglas muestra la precisión y el recall de cada una.

```bash
uv run poe demo    # siembra el perfil small (seed 42) y ejecuta la detección
uv run poe api     # levanta la API; el dashboard está en http://localhost:8000
```

Para regenerar el GIF de arriba, con la API en marcha (las dependencias están en el grupo `demo`, fuera de `dev`):

```bash
uv run --group demo playwright install chromium
uv run --group demo python scripts/demo_gif.py    # escribe docs/demo.gif
```

## Benchmarks

Los números siguientes vienen de dos perfiles, ambos con MySQL 8.4 y un buffer pool de 4 GiB: `medium` (1,06M de transferencias) y `large` (10,4M). El [resumen](docs/results/benchmarks.md) trae la pregunta de cada benchmark y el comando para reproducirlo, y cada informe incluye el entorno, todas las repeticiones y los `EXPLAIN ANALYZE`.

| Benchmark | 1M de transferencias | 10M de transferencias |
| --- | --- | --- |
| [Índices](docs/results/bench-index.md) | Extracto y transferencias de la cuenta: ~1 ms con índice, 135–270 ms sin él (150–250x). | Con índice, sigue en ~1–2 ms. Sin índice, 0,7–2,7 s (800–1 650x). |
| [Índices que no ayudan](docs/results/bench-index.md) | En dos consultas de las reglas de riesgo, el plan no usa el índice (1,0–1,1x). | Mismo resultado. La regla de dispositivo compartido pasa de 0,4 s a 4,3 s, porque recorre todas las cuentas. |
| [Keyset × OFFSET](docs/results/bench-pagination.md) | A profundidad 1.000.000: keyset 2,4 ms, OFFSET 121 ms (50x). | A profundidad 5.000.000: keyset 1,2 ms, OFFSET 461 ms (399x). |
| [Carga masiva](docs/results/bench-load.md) | `LOAD DATA` 49 s, `executemany` por lotes 99 s, inserts individuales ~6 h (extrapolado). | `LOAD DATA` 13 min, `executemany` 20 min, inserts individuales ~74 h (extrapolado). |
| [Concurrencia](docs/results/bench-concurrency.md) | Se satura en ~229 transferencias/s (16 threads) y ~147/s en cuentas calientes. Cero deadlocks. | ~215/s y ~149/s. Cero deadlocks, ledger sin violaciones. |
| [Particionamiento × FKs](docs/results/bench-partition.md) | La partición gana en la suma de un mes (2,3x) y en el descarte (28 ms frente a 8 s). En el camino transaccional, empata. | Suma de un mes 4,6x más rápida, descarte en 31 ms frente a 67 s. En el camino transaccional, empata. Las FKs se quedan ([ADR-005](docs/adr/005-particionamento-x-foreign-keys.md)). |
| [CTE recursiva × GQL](docs/results/bench-graph.md) | Mismos conjuntos en ambos motores. MySQL gana el anillo temporal a profundidad 6 (10,6 s frente a más de 120 s) y el componente (0,6 s frente a 6 s). GQL gana el anillo estructural y el vecindario (1,4–9,5 s frente a 12,6–16,1 s, tiempo de job de BigQuery). | — |

```bash
uv run nexus bench all --profile medium --reset --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
uv run nexus bench index --profile medium        # un solo benchmark
```

## Decisiones (ADRs)

Cada elección de arquitectura tiene un ADR con contexto, alternativas descartadas y consecuencias, incluidas las que quedaron sin medir. La columna de la derecha resume el motivo.

| ADR | Decisión | Por qué |
| --- | --- | --- |
| [001](docs/adr/001-mysql-fonte-da-verdade.md) | MySQL como fuente de verdad; BigQuery derivado y opcional | Dos fuentes de verdad generarían conflictos, y exigir una cuenta de GCP impediría a quien evalúa ejecutar el proyecto |
| [002](docs/adr/002-dinheiro-em-centavos.md) | Dinero en centavos (`BIGINT`) | `FLOAT` no es exacto, y `DECIMAL` se vuelve `Decimal` en Python, fácil de mezclar con `float` por error |
| [003](docs/adr/003-ledger-partidas-dobradas.md) | Ledger de partida doble, saldo materializado, `READ COMMITTED` y bloqueos en orden | Los bloqueos `FOR UPDATE` ya serializan a quien toca la misma cuenta; `REPEATABLE READ` solo sumaría gap locks. El orden por id evita deadlocks entre A→B y B→A (cero deadlocks en el benchmark) |
| [004](docs/adr/004-idempotencia.md) | Idempotencia en una tabla dedicada, con hash de la solicitud | Se escribe en la misma transacción que la transferencia: o existen las dos, o ninguna. Redis no sería atómico con la base |
| [005](docs/adr/005-particionamento-x-foreign-keys.md) | Mantener las foreign keys en lugar de particionar por fecha | La partición solo gana en la suma mensual y en el descarte, que el ledger append-only no usa, y empata en el camino transaccional. Costaría las FKs y la unicidad de `public_id` |
| [006](docs/adr/006-fila-em-mysql.md) | Cola en MySQL con `SKIP LOCKED` en lugar de Celery/Redis | Ningún servicio extra, y encolar puede ser atómico con otras escrituras |
| [007](docs/adr/007-sync-incremental-por-marca-dagua.md) | Sincronización incremental con BigQuery por marca de agua con margen de retraso, staging y `MERGE` | Bajo concurrencia, los ids se confirman fuera de orden; sin el margen, el sync se saltaría filas. El `MERGE` vuelve inofensiva la repetición |
| [008](docs/adr/008-acesso-sincrono.md) | SQLAlchemy síncrono | El cuello de botella es el bloqueo de fila en la base, no la espera de I/O, y async no aumentaría el rendimiento |
| [009](docs/adr/009-hash-de-dados-pessoais.md) | HMAC-SHA256 con pepper para los datos personales de vínculo | Sin un secreto, teléfonos y e-mails se revierten con un diccionario; un salt por fila destruiría la igualdad que el vínculo necesita |
| [010](docs/adr/010-grafo-sobre-visoes.md) | Property Graph sobre vistas de las tablas sincronizadas, con una arista por transferencia y otra por par de cuentas | Las vistas nunca se quedan atrás del sync. La arista por transferencia conserva el orden temporal que la regla de anillos necesita |
