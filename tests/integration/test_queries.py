from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import Engine

from nexus.config import get_settings
from nexus.generator.config import config_for
from nexus.generator.loader import load_dataset
from nexus.transfers.models import TransferRequest
from nexus.transfers.queries import build_transfers_query, list_entries, list_transfers
from nexus.transfers.service import post_transfer
from tests.integration.factories import AccountRef, funded_account

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


def _send(
    engine: Engine, src: AccountRef, dst: AccountRef, n: int, *, at: datetime | None = None
) -> None:
    for i in range(n):
        when = at or T0 + timedelta(minutes=i)
        post_transfer(
            engine,
            f"{src.id}-{dst.id}-{i}",
            TransferRequest(
                source_account_id=src.public_id,
                destination_account_id=dst.public_id,
                amount_cents=1_00 + i,
            ),
            clock=lambda when=when: when,  # type: ignore[misc]
        )


def test_transfers_paginate_with_equal_created_at(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = funded_account(c, 100_00), funded_account(c, 0)
    _send(clean_db, a, b, 5, at=T0)

    seen: list[UUID] = []
    cursor = None
    pages = 0
    while True:
        with clean_db.connect() as c:
            page = list_transfers(
                c,
                account_id=b.public_id,
                status=None,
                created_from=None,
                created_to=None,
                limit=2,
                cursor=cursor,
            )
        seen += [t.id for t in page.items]
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break
    # b só aparece nas 5 transferências de mesmo created_at (não foi financiada)
    assert pages == 3
    assert len(seen) == len(set(seen)) == 5


def test_entries_layer_newest_first(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a, b = funded_account(c, 100_00), funded_account(c, 0)
    _send(clean_db, a, b, 3)
    with clean_db.connect() as c:
        page = list_entries(c, b.public_id, limit=10, cursor=None)
    assert [e.amount_cents for e in page.items] == [1_02, 1_01, 1_00]
    assert page.next_cursor is None


def test_account_filtered_query_uses_index(clean_db: Engine) -> None:
    load_dataset(
        clean_db,
        config_for("tiny", seed=1, pepper=get_settings().pii_pepper.get_secret_value()),
        reset=True,
    )
    stmt = build_transfers_query(
        account_pk=2, status="posted", created_from=None, created_to=None, limit=50, cursor=None
    )
    with clean_db.connect() as c:
        sql = str(stmt.compile(dialect=c.dialect, compile_kwargs={"literal_binds": True}))
        plan = c.exec_driver_sql(f"EXPLAIN {sql}").mappings().all()
    keys = {row["key"] for row in plan if row["key"] is not None}
    assert {
        "ix_transfers_source_account_id_created_at",
        "ix_transfers_destination_account_id_created_at",
    } <= keys, plan
