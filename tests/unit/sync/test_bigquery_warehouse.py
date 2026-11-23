import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from google.cloud import bigquery

from nexus.sync.bigquery import BigQueryWarehouse
from nexus.sync.catalog import get_table
from nexus.sync.state import Watermark
from nexus.sync.warehouse import Checksum, checksum_sql, merge_sql


class FakeJob:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []
        self.dml_stats = SimpleNamespace(inserted_row_count=7, updated_row_count=3)
        self.total_bytes_processed = 1234
        self.total_bytes_billed = 10_485_760

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class FakeClient:
    project = "proj"

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows
        self.datasets: list[tuple[Any, bool]] = []
        self.tables: list[tuple[Any, bool]] = []
        self.queries: list[tuple[str, Any]] = []
        self.loads: list[tuple[Any, Any]] = []
        self.deleted: list[tuple[Any, bool]] = []

    def create_dataset(self, dataset: Any, exists_ok: bool = False) -> None:
        self.datasets.append((dataset, exists_ok))

    def create_table(self, table: Any, exists_ok: bool = False) -> Any:
        self.tables.append((table, exists_ok))
        return table

    def query(self, sql: str, job_config: Any = None) -> FakeJob:
        self.queries.append((sql, job_config))
        return FakeJob(self.rows)

    def load_table_from_file(self, f: Any, destination: Any, job_config: Any = None) -> FakeJob:
        self.loads.append((destination, job_config))
        return FakeJob()

    def delete_table(self, table: Any, not_found_ok: bool = False) -> None:
        self.deleted.append((table, not_found_ok))


def _wh(client: FakeClient) -> BigQueryWarehouse:
    return BigQueryWarehouse(cast("bigquery.Client", client), "nexus", "US", 5_000_000)


def test_ensure_tables_schema_partition_cluster() -> None:
    client = FakeClient()
    spec = get_table("transfers")
    _wh(client).ensure_tables([spec, get_table("customers")])
    dataset, exists_ok = client.datasets[0]
    assert exists_ok and dataset.location == "US" and dataset.dataset_id == "nexus"
    tables = {t.table_id: t for t, _ in client.tables}
    assert all(ok for _, ok in client.tables)
    transfers = tables["transfers"]
    assert transfers.time_partitioning.type_ == bigquery.TimePartitioningType.DAY
    assert transfers.time_partitioning.field == "created_at"
    assert transfers.clustering_fields == ["source_account_id", "destination_account_id"]
    fields = {f.name: f for f in transfers.schema}
    assert [f.name for f in transfers.schema] == list(spec.columns)
    assert fields["id"].field_type == "INT64" and fields["id"].mode == "REQUIRED"
    assert fields["created_at"].field_type == "TIMESTAMP"
    assert fields["rejection_reason"].mode == "NULLABLE"
    assert tables["customers"].time_partitioning is None
    assert tables["customers"].clustering_fields == ["id"]


def test_load_staging_sets_expiration_and_appends(tmp_path: Path) -> None:
    client = FakeClient()
    spec = get_table("devices")
    files = [tmp_path / "a.parquet", tmp_path / "b.parquet"]
    for f in files:
        f.write_bytes(b"x")
    before = datetime.now(UTC)
    name = _wh(client).load_staging(spec, "run1", files)
    assert name == "_staging_devices_run1"
    table, _ = client.tables[0]
    assert table.table_id == name
    assert before + timedelta(hours=23) < table.expires < before + timedelta(hours=25)
    assert len(client.loads) == 2
    config = client.loads[0][1]
    assert config.source_format == bigquery.SourceFormat.PARQUET
    assert config.write_disposition == bigquery.WriteDisposition.WRITE_APPEND


def test_merge_passes_cap_and_maps_stats() -> None:
    client = FakeClient()
    spec = get_table("accounts")
    stats = _wh(client).merge(spec, "_staging_accounts_r")
    sql, config = client.queries[0]
    assert sql == merge_sql(spec, "nexus", "_staging_accounts_r")
    assert config.maximum_bytes_billed == 5_000_000
    assert (stats.inserted, stats.updated) == (7, 3)
    assert (stats.bytes_processed, stats.bytes_billed) == (1234, 10_485_760)


def test_checksum_converts_decimals() -> None:
    row = {"n": 3, "key_sum": Decimal(6), "money_sum": Decimal(-50), "updated_sum": None}
    client = FakeClient([row])
    spec = get_table("accounts")
    upto = Watermark(updated_at=datetime(2026, 1, 1), id=4)
    result = _wh(client).checksum(spec, upto)
    assert result == Checksum(3, 6, -50, 0)
    assert isinstance(result.key_sum, int)
    sql, config = client.queries[0]
    assert sql == checksum_sql(spec, "nexus", upto)
    assert config.maximum_bytes_billed == 5_000_000


def test_drop_staging_not_found_ok() -> None:
    client = FakeClient()
    _wh(client).drop_staging("_staging_x_y")
    table, not_found_ok = client.deleted[0]
    assert str(table) == "proj.nexus._staging_x_y" and not_found_ok


def test_import_does_not_load_google_bigquery() -> None:
    code = (
        "import sys, nexus.sync.bigquery, nexus.jobs.handlers; "
        "sys.exit(1 if 'google.cloud.bigquery' in sys.modules else 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], check=False)
    assert done.returncode == 0
