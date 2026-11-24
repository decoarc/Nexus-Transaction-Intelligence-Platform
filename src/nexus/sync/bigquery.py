"""Warehouse real (BigQuery): load jobs de Parquet, MERGE e checksum, sempre com teto de custo."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from nexus.config import Settings
from nexus.db.schema import metadata
from nexus.sync.catalog import SyncTable, bq_type
from nexus.sync.state import Watermark
from nexus.sync.warehouse import (
    Checksum,
    MergeStats,
    Warehouse,
    checksum_sql,
    merge_sql,
    staging_name,
)

if TYPE_CHECKING:
    from google.cloud import bigquery

STAGING_TTL = timedelta(days=1)


class MissingProjectError(RuntimeError):
    """`NEXUS_BQ_PROJECT` não foi definido."""


def _schema(spec: SyncTable) -> "list[bigquery.SchemaField]":
    from google.cloud import bigquery  # import tardio: o módulo é importado pelo worker e pela CLI

    table = metadata.tables[spec.name]
    return [
        bigquery.SchemaField(
            c,
            bq_type(table.c[c]),
            mode="NULLABLE" if table.c[c].nullable else "REQUIRED",
        )
        for c in spec.columns
    ]


class BigQueryWarehouse:
    def __init__(
        self, client: "bigquery.Client", dataset: str, location: str, max_bytes_billed: int
    ) -> None:
        self.client = client
        self.dataset = dataset
        self.location = location
        self.max_bytes_billed = max_bytes_billed

    def _ref(self, table: str) -> str:
        return f"{self.client.project}.{self.dataset}.{table}"

    def _query_config(self) -> "bigquery.QueryJobConfig":
        from google.cloud import bigquery

        return bigquery.QueryJobConfig(maximum_bytes_billed=self.max_bytes_billed)

    def ensure_tables(self, specs: Sequence[SyncTable]) -> None:
        from google.cloud import bigquery

        dataset = bigquery.Dataset(f"{self.client.project}.{self.dataset}")
        dataset.location = self.location
        self.client.create_dataset(dataset, exists_ok=True)
        for spec in specs:
            table = bigquery.Table(self._ref(spec.name), schema=_schema(spec))
            if spec.partition:
                table.time_partitioning = bigquery.TimePartitioning(
                    type_=bigquery.TimePartitioningType.DAY, field=spec.partition
                )
            table.clustering_fields = list(spec.cluster)
            self.client.create_table(table, exists_ok=True)

    def recreate_tables(self, specs: Sequence[SyncTable]) -> None:
        for spec in specs:
            self.client.delete_table(self._ref(spec.name), not_found_ok=True)
        self.ensure_tables(specs)

    def is_empty(self, spec: SyncTable) -> bool:
        """Pelo metadado (`num_rows`), sem consulta e sem custo.

        `num_rows` é exato aqui: o destino só recebe linhas por load job e MERGE, nunca por
        streaming, então não há buffer de streaming fora da contagem.
        """
        from google.api_core.exceptions import NotFound

        try:
            table = self.client.get_table(self._ref(spec.name))
        except NotFound:
            return True
        return not table.num_rows

    def load_staging(self, spec: SyncTable, run_id: str, files: Sequence[Path]) -> str:
        from google.cloud import bigquery

        name = staging_name(spec, run_id)
        schema = _schema(spec)
        staging = bigquery.Table(self._ref(name), schema=schema)
        staging.expires = datetime.now(UTC) + STAGING_TTL
        self.client.create_table(staging, exists_ok=True)
        config = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.PARQUET,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            schema=schema,
        )
        for path in files:
            with path.open("rb") as f:
                self.client.load_table_from_file(f, staging, job_config=config).result()
        return name

    def merge(self, spec: SyncTable, staging: str) -> MergeStats:
        job = self.client.query(
            merge_sql(spec, self.dataset, staging), job_config=self._query_config()
        )
        job.result()
        dml = job.dml_stats
        return MergeStats(
            inserted=dml.inserted_row_count if dml else 0,
            updated=dml.updated_row_count if dml else 0,
            bytes_processed=job.total_bytes_processed or 0,
            bytes_billed=job.total_bytes_billed or 0,
        )

    def drop_staging(self, staging: str) -> None:
        self.client.delete_table(self._ref(staging), not_found_ok=True)

    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        job = self.client.query(
            checksum_sql(spec, self.dataset, upto), job_config=self._query_config()
        )
        row = next(iter(job.result()))
        return Checksum(
            count=int(row["n"] or 0),
            key_sum=int(row["key_sum"] or 0),
            money_sum=int(row["money_sum"] or 0),
            content_sum=int(row["content_sum"] or 0),
        )


def make_bq_client(settings: Settings) -> "bigquery.Client":
    """O projeto vem só de `NEXUS_BQ_PROJECT`; nunca do projeto padrão do gcloud."""
    if not settings.bq_project:
        raise MissingProjectError(
            "defina NEXUS_BQ_PROJECT com o projeto GCP do BigQuery "
            "(o projeto padrão do gcloud nunca é usado)"
        )
    from google.cloud import bigquery

    return bigquery.Client(project=settings.bq_project, location=settings.bq_location)


def make_warehouse(settings: Settings) -> Warehouse:
    return BigQueryWarehouse(
        make_bq_client(settings),
        settings.bq_dataset,
        settings.bq_location,
        settings.bq_max_bytes_billed,
    )
