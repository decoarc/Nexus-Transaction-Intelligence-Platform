"""Pipeline contra o BigQuery real. Pulado sem NEXUS_BQ_PROJECT (a CI não tem GCP)."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from google.cloud import bigquery
from sqlalchemy import Engine

from nexus.config import Settings
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.sync.bigquery import BigQueryWarehouse
from nexus.sync.catalog import TABLES, get_table
from nexus.sync.pipeline import SyncTargetNotEmptyError, sync_table
from nexus.sync.state import clear_state
from nexus.sync.verify import verify_table
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer
from tests.integration.factories import funded_account

# `Settings()` direto: `get_settings()` é cacheado e o teste não pode fixar a configuração.
_SETTINGS = Settings()
_PROJECT = _SETTINGS.bq_project

pytestmark = [
    pytest.mark.integration,
    pytest.mark.bigquery,
    pytest.mark.skipif(not _PROJECT, reason="sem NEXUS_BQ_PROJECT"),
]

QUIET: dict[str, Any] = {"lag": timedelta(0), "quiet_db": True}


@pytest.fixture
def warehouse() -> Iterator[BigQueryWarehouse]:
    client = bigquery.Client(project=_PROJECT, location="US")
    dataset = f"nexus_test_{uuid4().hex[:8]}"
    # O teto vem da configuração: NEXUS_BQ_MAX_BYTES_BILLED=1 prova que ele chega ao BigQuery.
    wh = BigQueryWarehouse(client, dataset, "US", _SETTINGS.bq_max_bytes_billed)
    try:
        yield wh
    finally:
        client.delete_dataset(
            f"{client.project}.{dataset}", delete_contents=True, not_found_ok=True
        )


@pytest.fixture
def synced(clean_db: Engine, warehouse: BigQueryWarehouse) -> BigQueryWarehouse:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    specs = list(TABLES.values())
    warehouse.ensure_tables(specs)
    warehouse.ensure_tables(specs)  # idempotente
    for spec in specs:
        sync_table(clean_db, warehouse, spec, **QUIET)
    return warehouse


def test_bq_end_to_end_tiny(clean_db: Engine, synced: BigQueryWarehouse) -> None:
    for name, spec in TABLES.items():
        result = verify_table(clean_db, synced, spec)
        assert result.ok, (name, result)
        assert result.mysql.count > 0 or name == "risk_alerts", name
    # Cenário do re-seed: mesma chave e mesma contagem, outra conta. O termo de conteúdo pega.
    job = synced.client.query(
        f"UPDATE `{synced.dataset}.ledger_entries` SET account_id = account_id + 1 "
        f"WHERE id = (SELECT MIN(id) FROM `{synced.dataset}.ledger_entries`)",
        job_config=bigquery.QueryJobConfig(maximum_bytes_billed=_SETTINGS.bq_max_bytes_billed),
    )
    job.result()
    changed = verify_table(clean_db, synced, get_table("ledger_entries"))
    assert changed.ok is False
    assert changed.mysql.count == changed.warehouse.count
    assert changed.mysql.content_sum != changed.warehouse.content_sum


def test_bq_guard_and_recreate(clean_db: Engine, synced: BigQueryWarehouse) -> None:
    spec = get_table("devices")
    assert synced.is_empty(spec) is False
    with clean_db.begin() as c:
        clear_state(c, [spec.name])  # o que `nexus seed --reset` faz com a marca
    with pytest.raises(SyncTargetNotEmptyError):
        sync_table(clean_db, synced, spec, **QUIET)
    synced.recreate_tables([spec])
    assert synced.is_empty(spec) is True
    assert sync_table(clean_db, synced, spec, **QUIET).rows > 0
    assert verify_table(clean_db, synced, spec).ok


def test_bq_rerun_no_duplicates(clean_db: Engine, synced: BigQueryWarehouse) -> None:
    for name, spec in TABLES.items():
        result = sync_table(clean_db, synced, spec, **QUIET)
        assert result.rows == 0, name
        assert verify_table(clean_db, synced, spec).ok, name


def test_bq_mutable_update(clean_db: Engine, synced: BigQueryWarehouse) -> None:
    with clean_db.begin() as c:
        src = funded_account(c, 10_000)
        dst = funded_account(c, 10_000)
    post_transfer(
        clean_db,
        uuid4().hex,
        TransferRequest(
            source_account_id=src.public_id,
            destination_account_id=dst.public_id,
            amount_cents=10,
        ),
    )
    for name in ("customers", "accounts", "transfers", "ledger_entries"):
        sync_table(clean_db, synced, get_table(name), **QUIET)
    for name in ("accounts", "transfers", "ledger_entries"):
        assert verify_table(clean_db, synced, get_table(name)).ok, name


def test_bq_merge_reports_bytes(clean_db: Engine, warehouse: BigQueryWarehouse) -> None:
    load_dataset(
        clean_db, config_for("tiny", seed=7, pepper="pepper-de-teste-0123456789"), reset=True
    )
    warehouse.ensure_tables(list(TABLES.values()))
    result = sync_table(clean_db, warehouse, get_table("transfers"), **QUIET)
    assert result.merge is not None
    assert result.merge.bytes_processed > 0
