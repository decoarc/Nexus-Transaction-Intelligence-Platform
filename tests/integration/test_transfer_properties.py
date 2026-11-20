import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, text

from nexus.db.invariants import check_ledger
from nexus.db.schema import metadata
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer
from tests.integration.factories import funded_account

pytestmark = pytest.mark.integration

INITIAL = 50_00


def _truncate(engine: Engine) -> None:
    with engine.begin() as c:
        c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in reversed(metadata.sorted_tables):
            c.execute(text(f"TRUNCATE TABLE `{table.name}`"))
        c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    ops=st.lists(
        st.tuples(st.integers(0, 3), st.integers(0, 3), st.integers(1, 60_00)), max_size=30
    )
)
def test_random_sequences_preserve_ledger(
    clean_db: Engine, ops: list[tuple[int, int, int]]
) -> None:
    _truncate(clean_db)
    with clean_db.begin() as c:
        accounts = [funded_account(c, INITIAL) for _ in range(4)]
    model = [INITIAL] * 4

    for n, (src, dst, amount) in enumerate(ops):
        if src == dst:
            continue
        req = TransferRequest(
            source_account_id=accounts[src].public_id,
            destination_account_id=accounts[dst].public_id,
            amount_cents=amount,
        )
        out = post_transfer(clean_db, f"op-{n}", req)
        if model[src] >= amount:
            model[src] -= amount
            model[dst] += amount
            assert out.body["status"] == "posted"
        else:
            assert out.body["status"] == "rejected"

    with clean_db.connect() as c:
        balances: dict[int, int] = dict(
            c.execute(text("SELECT id, balance_cents FROM accounts")).all()
        )
        assert [balances[a.id] for a in accounts] == model
        assert check_ledger(c) == []
