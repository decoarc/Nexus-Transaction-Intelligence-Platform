from nexus.sync.catalog import TABLES
from nexus.sync.state import Watermark
from nexus.sync.warehouse import checksum_sql, merge_sql, staging_name


def test_staging_name() -> None:
    assert staging_name(TABLES["transfers"], "x") == "_staging_transfers_x"


def test_merge_append_inserts_only() -> None:
    sql = merge_sql(TABLES["transfers"], "nexus", "_staging_transfers_x")
    assert "`nexus._staging_transfers_x`" in sql
    assert "ON T.id = S.id" in sql
    assert "WHEN NOT MATCHED THEN INSERT ROW" in sql
    assert "WHEN MATCHED" not in sql


def test_merge_mutable_updates_newer() -> None:
    sql = merge_sql(TABLES["accounts"], "nexus", "_staging_accounts_x")
    assert "WHEN MATCHED AND S.updated_at > T.updated_at THEN UPDATE SET" in sql
    assert "QUALIFY ROW_NUMBER() OVER (PARTITION BY id ORDER BY updated_at DESC) = 1" in sql
    assert "T.id = S.id" not in sql.split("UPDATE SET")[1]


def test_merge_composite_key() -> None:
    sql = merge_sql(TABLES["account_devices"], "nexus", "_staging_account_devices_x")
    assert "T.account_id = S.account_id AND T.device_id = S.device_id" in sql


def test_checksum_sql_uses_bignumeric_and_upto() -> None:
    sql = checksum_sql(TABLES["transfers"], "nexus", Watermark(None, 10))
    assert "CAST(" in sql
    assert "AS BIGNUMERIC" in sql
    assert "id <= 10" in sql


def test_checksum_sql_mutable_expands_tuple() -> None:
    from datetime import datetime

    sql = checksum_sql(
        TABLES["account_devices"], "nexus", Watermark(datetime(2026, 1, 2, 3, 4, 5, 6), 7, 8)
    )
    assert "UNIX_MICROS(updated_at)" in sql
    assert "updated_at < TIMESTAMP '2026-01-02 03:04:05.000006+00'" in sql
    assert "account_id < 7 OR (account_id = 7 AND (device_id <= 8" in sql
    assert "device_id <= 8" in sql


def test_checksum_sql_without_upto_has_no_where() -> None:
    assert "WHERE" not in checksum_sql(TABLES["accounts"], "nexus", None)


def test_checksum_sql_wraps_columns_in_ifnull() -> None:
    sql = checksum_sql(TABLES["accounts"], "nexus", None)
    assert "CAST(IFNULL(id, 0) AS BIGNUMERIC)" in sql
    assert "CAST(IFNULL(balance_cents, 0) AS BIGNUMERIC)" in sql
    composite = checksum_sql(TABLES["account_devices"], "nexus", None)
    assert "CAST(IFNULL(account_id, 0) + IFNULL(device_id, 0) AS BIGNUMERIC)" in composite


def test_merge_sql_qualify_has_where_true() -> None:
    sql = merge_sql(TABLES["accounts"], "nexus", "_staging_accounts_x")
    assert "FROM `nexus._staging_accounts_x` WHERE TRUE QUALIFY ROW_NUMBER()" in sql


def test_checksum_sql_pins_full_three_column_tuple() -> None:
    from datetime import datetime

    sql = checksum_sql(
        TABLES["account_devices"], "nexus", Watermark(datetime(2026, 1, 2, 3, 4, 5, 6), 7, 8)
    )
    ts = "TIMESTAMP '2026-01-02 03:04:05.000006+00'"
    assert sql.endswith(
        f"WHERE updated_at < {ts} OR (updated_at = {ts} AND "
        "(account_id < 7 OR (account_id = 7 AND (device_id <= 8))))"
    )
