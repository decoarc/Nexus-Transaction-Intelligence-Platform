"""DDL do grafo: visões auxiliares e o Property Graph `nexus_graph` sobre as tabelas do sync."""

from nexus.graph.bq import GraphBigQuery

SYSTEM_ACCOUNT_ID = 1


def views_sql(project: str, dataset: str) -> list[str]:
    ref = f"{project}.{dataset}"
    pairs = f"""CREATE OR REPLACE VIEW `{ref}.graph_transfer_pairs` AS
SELECT
  source_account_id,
  destination_account_id,
  COUNT(*) AS transfer_count,
  SUM(amount_cents) AS amount_cents,
  MIN(created_at) AS first_at,
  MAX(created_at) AS last_at
FROM `{ref}.transfers`
WHERE status = 'posted'
  AND source_account_id <> {SYSTEM_ACCOUNT_ID}
  AND destination_account_id <> {SYSTEM_ACCOUNT_ID}
GROUP BY source_account_id, destination_account_id"""
    shared = f"""CREATE OR REPLACE VIEW `{ref}.graph_shared_identifiers` AS
SELECT DISTINCT
  a.customer_id AS customer_a,
  b.customer_id AS customer_b,
  a.type AS type
FROM `{ref}.customer_identifiers` AS a
JOIN `{ref}.customer_identifiers` AS b
  ON a.type = b.type AND a.value_hash = b.value_hash AND a.customer_id < b.customer_id"""
    return [pairs, shared]


def graph_sql(project: str, dataset: str) -> str:
    ref = f"{project}.{dataset}"
    return f"""CREATE OR REPLACE PROPERTY GRAPH `{ref}.nexus_graph`
  NODE TABLES (
    `{ref}.customers` AS Customer
      KEY (id)
      LABEL Customer
      PROPERTIES (id),
    `{ref}.accounts` AS Account
      KEY (id)
      LABEL Account
      PROPERTIES (id),
    `{ref}.devices` AS Device
      KEY (id)
      LABEL Device
      PROPERTIES (id)
  )
  EDGE TABLES (
    `{ref}.accounts` AS Owns
      KEY (id)
      SOURCE KEY (customer_id) REFERENCES Customer (id)
      DESTINATION KEY (id) REFERENCES Account (id)
      LABEL Owns
      NO PROPERTIES,
    `{ref}.account_devices` AS Uses
      KEY (account_id, device_id)
      SOURCE KEY (account_id) REFERENCES Account (id)
      DESTINATION KEY (device_id) REFERENCES Device (id)
      LABEL Uses
      NO PROPERTIES,
    `{ref}.transfers` AS Transfers
      KEY (id)
      SOURCE KEY (source_account_id) REFERENCES Account (id)
      DESTINATION KEY (destination_account_id) REFERENCES Account (id)
      LABEL Transfers
      PROPERTIES (id, created_at, amount_cents, status),
    `{ref}.graph_transfer_pairs` AS TransfersTo
      KEY (source_account_id, destination_account_id)
      SOURCE KEY (source_account_id) REFERENCES Account (id)
      DESTINATION KEY (destination_account_id) REFERENCES Account (id)
      LABEL TransfersTo
      PROPERTIES (transfer_count, amount_cents, first_at, last_at),
    `{ref}.graph_shared_identifiers` AS SharesIdentifier
      KEY (customer_a, customer_b, type)
      SOURCE KEY (customer_a) REFERENCES Customer (id)
      DESTINATION KEY (customer_b) REFERENCES Customer (id)
      LABEL SharesIdentifier
      PROPERTIES (type)
  )"""


def init_graph(gq: GraphBigQuery, project: str, dataset: str) -> None:
    """Cria (ou recria) as visões e depois o grafo; idempotente."""
    for sql in views_sql(project, dataset):
        gq.execute_ddl(sql)
    gq.execute_ddl(graph_sql(project, dataset))
