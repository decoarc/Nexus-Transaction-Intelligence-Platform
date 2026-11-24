import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from google.cloud import bigquery

from nexus.config import Settings
from nexus.sync.bigquery import BigQueryWarehouse, MissingProjectError, make_warehouse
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
        self.got: list[Any] = []
        self.order: list[str] = []
        self.num_rows: int | None = 0

    def create_dataset(self, dataset: Any, exists_ok: bool = False) -> None:
        self.datasets.append((dataset, exists_ok))

    def create_table(self, table: Any, exists_ok: bool = False) -> Any:
        self.tables.append((table, exists_ok))
        self.order.append("create")
        return table

    def query(self, sql: str, job_config: Any = None) -> FakeJob:
        self.queries.append((sql, job_config))
        return FakeJob(self.rows)

    def load_table_from_file(self, f: Any, destination: Any, job_config: Any = None) -> FakeJob:
        self.loads.append((destination, job_config))
        return FakeJob()

    def delete_table(self, table: Any, not_found_ok: bool = False) -> None:
        self.deleted.append((table, not_found_ok))
        self.order.append("delete")

    def get_table(self, table: Any) -> Any:
        self.got.append(table)
        if self.num_rows is None:
            from google.api_core.exceptions import NotFound

            raise NotFound("tabela não existe")  # type: ignore[no-untyped-call]
        return SimpleNamespace(num_rows=self.num_rows)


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
    row = {"n": 3, "key_sum": Decimal(6), "money_sum": Decimal(-50), "content_sum": None}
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


def test_is_empty_reads_table_metadata_without_query() -> None:
    client = FakeClient()
    spec = get_table("transfers")
    client.num_rows = 0
    assert _wh(client).is_empty(spec) is True
    client.num_rows = 12
    assert _wh(client).is_empty(spec) is False
    client.num_rows = None  # tabela não existe
    assert _wh(client).is_empty(spec) is True
    assert client.queries == []  # metadado, sem custo de consulta
    assert str(client.got[0]) == "proj.nexus.transfers"


def test_recreate_tables_drops_then_creates() -> None:
    client = FakeClient()
    specs = [get_table("transfers"), get_table("customers")]
    _wh(client).recreate_tables(specs)
    assert [(str(t), ok) for t, ok in client.deleted] == [
        ("proj.nexus.transfers", True),
        ("proj.nexus.customers", True),
    ]
    assert client.order == ["delete", "delete", "create", "create"]
    assert {t.table_id for t, _ in client.tables} == {"transfers", "customers"}


def test_make_warehouse_uses_only_nexus_bq_project(monkeypatch: Any) -> None:
    calls: list[dict[str, Any]] = []

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            calls.append(kwargs)
            self.project = kwargs["project"]

    monkeypatch.setattr(bigquery, "Client", Client)
    settings = Settings(
        pii_pepper="pepper-de-teste-0123456789",
        bq_project="projeto-do-env",
        bq_location="EU",
        bq_dataset="ds",
        bq_max_bytes_billed=123,
    )
    wh = make_warehouse(settings)
    assert calls == [{"project": "projeto-do-env", "location": "EU"}]
    assert isinstance(wh, BigQueryWarehouse)
    assert (wh.dataset, wh.location, wh.max_bytes_billed) == ("ds", "EU", 123)


@pytest.mark.parametrize("project", [None, ""])
def test_make_warehouse_without_project_raises(project: str | None) -> None:
    settings = Settings(pii_pepper="pepper-de-teste-0123456789", bq_project=project)
    with pytest.raises(MissingProjectError):
        make_warehouse(settings)
