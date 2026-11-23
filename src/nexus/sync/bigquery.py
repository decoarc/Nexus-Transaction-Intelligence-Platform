"""Warehouse real (BigQuery). Esqueleto: a Task 7 implementa os métodos."""

from collections.abc import Sequence
from pathlib import Path

from nexus.config import Settings
from nexus.sync.catalog import SyncTable
from nexus.sync.state import Watermark
from nexus.sync.warehouse import Checksum, MergeStats, Warehouse


class MissingProjectError(RuntimeError):
    """`NEXUS_BQ_PROJECT` não foi definido."""


class BigQueryWarehouse:
    def __init__(self, settings: Settings, project: str) -> None:
        self.project = project
        self.dataset = settings.bq_dataset
        self.location = settings.bq_location
        self.max_bytes_billed = settings.bq_max_bytes_billed

    def ensure_tables(self, specs: Sequence[SyncTable]) -> None:
        raise NotImplementedError

    def load_staging(self, spec: SyncTable, run_id: str, files: Sequence[Path]) -> str:
        raise NotImplementedError

    def merge(self, spec: SyncTable, staging: str) -> MergeStats:
        raise NotImplementedError

    def drop_staging(self, staging: str) -> None:
        raise NotImplementedError

    def checksum(self, spec: SyncTable, upto: Watermark | None) -> Checksum:
        raise NotImplementedError


def make_warehouse(settings: Settings) -> Warehouse:
    """O projeto vem só de `NEXUS_BQ_PROJECT`; nunca do projeto padrão do gcloud."""
    if not settings.bq_project:
        raise MissingProjectError(
            "defina NEXUS_BQ_PROJECT com o projeto GCP do BigQuery "
            "(o projeto padrão do gcloud nunca é usado)"
        )
    return BigQueryWarehouse(settings, settings.bq_project)
