"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-19 11:45:30.537073
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "analysis_jobs",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("job_type", mysql.VARCHAR(length=48), nullable=False),
        sa.Column("payload", mysql.JSON(), nullable=False),
        sa.Column("status", mysql.VARCHAR(length=16), server_default="queued", nullable=False),
        sa.Column("attempts", mysql.INTEGER(unsigned=True), server_default="0", nullable=False),
        sa.Column("max_attempts", mysql.INTEGER(unsigned=True), server_default="5", nullable=False),
        sa.Column("run_after", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("locked_by", mysql.VARCHAR(length=64), nullable=True),
        sa.Column("locked_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_error", mysql.TEXT(), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'dead')",
            name=op.f("ck_analysis_jobs_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_jobs")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_analysis_jobs_status_run_after_id"),
        "analysis_jobs",
        ["status", "run_after", "id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_analysis_jobs_updated_at_id"), "analysis_jobs", ["updated_at", "id"], unique=False
    )
    op.create_table(
        "customers",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.BINARY(length=16), nullable=False),
        sa.Column("full_name", mysql.VARCHAR(length=120), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("public_id", name=op.f("uq_customers_public_id")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_customers_updated_at_id"), "customers", ["updated_at", "id"], unique=False
    )
    op.create_table(
        "devices",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("fingerprint_hash", sa.BINARY(length=32), nullable=False),
        sa.Column("platform", mysql.VARCHAR(length=16), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "platform IN ('android', 'ios', 'web')", name=op.f("ck_devices_platform")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_devices")),
        sa.UniqueConstraint("fingerprint_hash", name=op.f("uq_devices_fingerprint_hash")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "ground_truth_cases",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("case_type", mysql.VARCHAR(length=24), nullable=False),
        sa.Column("seed", mysql.BIGINT(), nullable=False),
        sa.Column("window_start", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("window_end", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("description", mysql.VARCHAR(length=255), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "case_type IN ('cycle', 'smurfing', 'burst', 'shared_device', 'shared_identifier')",
            name=op.f("ck_ground_truth_cases_case_type"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ground_truth_cases")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "risk_rules",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("code", mysql.VARCHAR(length=48), nullable=False),
        sa.Column("version", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("description", mysql.VARCHAR(length=255), nullable=False),
        sa.Column("params", mysql.JSON(), nullable=False),
        sa.Column("is_active", mysql.TINYINT(display_width=1), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_rules")),
        sa.UniqueConstraint("code", "version", name=op.f("uq_risk_rules_code_version")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "sync_state",
        sa.Column("table_name", mysql.VARCHAR(length=64), nullable=False),
        sa.Column("watermark_updated_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("watermark_id", mysql.BIGINT(unsigned=True), server_default="0", nullable=False),
        sa.Column("last_run_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("rows_synced", mysql.BIGINT(unsigned=True), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("table_name", name=op.f("pk_sync_state")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "accounts",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.BINARY(length=16), nullable=False),
        sa.Column("customer_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("kind", mysql.VARCHAR(length=16), nullable=False),
        sa.Column("status", mysql.VARCHAR(length=16), server_default="active", nullable=False),
        sa.Column("balance_cents", mysql.BIGINT(), server_default="0", nullable=False),
        sa.Column("version", mysql.INTEGER(unsigned=True), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind = 'system' OR balance_cents >= 0", name=op.f("ck_accounts_non_negative_balance")
        ),
        sa.CheckConstraint(
            "kind = 'system' OR customer_id IS NOT NULL", name=op.f("ck_accounts_customer_owner")
        ),
        sa.CheckConstraint("kind IN ('customer', 'system')", name=op.f("ck_accounts_kind")),
        sa.CheckConstraint(
            "status IN ('active', 'frozen', 'closed')", name=op.f("ck_accounts_status")
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_accounts_customer_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint("public_id", name=op.f("uq_accounts_public_id")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_accounts_updated_at_id"), "accounts", ["updated_at", "id"], unique=False
    )
    op.create_table(
        "customer_identifiers",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("customer_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("type", mysql.VARCHAR(length=16), nullable=False),
        sa.Column("value_hash", sa.BINARY(length=32), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type IN ('phone', 'email', 'address', 'ip')", name=op.f("ck_customer_identifiers_type")
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_customer_identifiers_customer_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_identifiers")),
        sa.UniqueConstraint(
            "customer_id",
            "type",
            "value_hash",
            name=op.f("uq_customer_identifiers_customer_id_type_value_hash"),
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_customer_identifiers_type_value_hash"),
        "customer_identifiers",
        ["type", "value_hash"],
        unique=False,
    )
    op.create_table(
        "account_devices",
        sa.Column("account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("device_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("first_seen_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("last_seen_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_account_devices_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["devices.id"],
            name=op.f("fk_account_devices_device_id_devices"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("account_id", "device_id", name=op.f("pk_account_devices")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_account_devices_device_id_account_id"),
        "account_devices",
        ["device_id", "account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_account_devices_updated_at_account_id_device_id"),
        "account_devices",
        ["updated_at", "account_id", "device_id"],
        unique=False,
    )
    op.create_table(
        "ground_truth_case_accounts",
        sa.Column("case_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("role", mysql.VARCHAR(length=16), nullable=False),
        sa.CheckConstraint(
            "role IN ('member', 'collector', 'source', 'actor')",
            name=op.f("ck_ground_truth_case_accounts_role"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_ground_truth_case_accounts_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["ground_truth_cases.id"],
            name=op.f("fk_ground_truth_case_accounts_case_id_ground_truth_cases"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "case_id", "account_id", name=op.f("pk_ground_truth_case_accounts")
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "risk_alerts",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("rule_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("window_start", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("window_end", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("severity", mysql.VARCHAR(length=8), nullable=False),
        sa.Column("status", mysql.VARCHAR(length=16), server_default="open", nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high')", name=op.f("ck_risk_alerts_severity")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'investigating', 'dismissed', 'confirmed')",
            name=op.f("ck_risk_alerts_status"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_risk_alerts_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["risk_rules.id"],
            name=op.f("fk_risk_alerts_rule_id_risk_rules"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_alerts")),
        sa.UniqueConstraint(
            "rule_id",
            "account_id",
            "window_start",
            name=op.f("uq_risk_alerts_rule_id_account_id_window_start"),
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_risk_alerts_updated_at_id"), "risk_alerts", ["updated_at", "id"], unique=False
    )
    op.create_table(
        "transfers",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.BINARY(length=16), nullable=False),
        sa.Column("source_account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("destination_account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("amount_cents", mysql.BIGINT(), nullable=False),
        sa.Column("status", mysql.VARCHAR(length=16), nullable=False),
        sa.Column("rejection_reason", mysql.VARCHAR(length=64), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.CheckConstraint(
            "(status = 'rejected') = (rejection_reason IS NOT NULL)",
            name=op.f("ck_transfers_rejection_reason"),
        ),
        sa.CheckConstraint("status IN ('posted', 'rejected')", name=op.f("ck_transfers_status")),
        sa.CheckConstraint("amount_cents > 0", name=op.f("ck_transfers_positive_amount")),
        sa.CheckConstraint(
            "source_account_id <> destination_account_id",
            name=op.f("ck_transfers_distinct_accounts"),
        ),
        sa.ForeignKeyConstraint(
            ["destination_account_id"],
            ["accounts.id"],
            name=op.f("fk_transfers_destination_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_account_id"],
            ["accounts.id"],
            name=op.f("fk_transfers_source_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfers")),
        sa.UniqueConstraint("public_id", name=op.f("uq_transfers_public_id")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(op.f("ix_transfers_created_at"), "transfers", ["created_at"], unique=False)
    op.create_index(
        op.f("ix_transfers_destination_account_id_created_at"),
        "transfers",
        ["destination_account_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_transfers_source_account_id_created_at"),
        "transfers",
        ["source_account_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "alert_evidence",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("alert_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("evidence_type", mysql.VARCHAR(length=16), nullable=False),
        sa.Column("ref_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("details", mysql.JSON(), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "evidence_type IN ('transfer', 'account', 'device', 'identifier', 'path')",
            name=op.f("ck_alert_evidence_evidence_type"),
        ),
        sa.ForeignKeyConstraint(
            ["alert_id"],
            ["risk_alerts.id"],
            name=op.f("fk_alert_evidence_alert_id_risk_alerts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_evidence")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_table(
        "idempotency_keys",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("idem_key", mysql.VARCHAR(length=128), nullable=False),
        sa.Column("request_hash", sa.BINARY(length=32), nullable=False),
        sa.Column("transfer_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("response_status", mysql.SMALLINT(), nullable=True),
        sa.Column("response_body", mysql.JSON(), nullable=True),
        sa.Column("expires_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["transfer_id"],
            ["transfers.id"],
            name=op.f("fk_idempotency_keys_transfer_id_transfers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_keys")),
        sa.UniqueConstraint("idem_key", name=op.f("uq_idempotency_keys_idem_key")),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_idempotency_keys_expires_at"), "idempotency_keys", ["expires_at"], unique=False
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("transfer_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("account_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("amount_cents", mysql.BIGINT(), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint("amount_cents <> 0", name=op.f("ck_ledger_entries_non_zero_amount")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_ledger_entries_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["transfer_id"],
            ["transfers.id"],
            name=op.f("fk_ledger_entries_transfer_id_transfers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ledger_entries")),
        sa.UniqueConstraint(
            "transfer_id", "account_id", name=op.f("uq_ledger_entries_transfer_id_account_id")
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        op.f("ix_ledger_entries_account_id_id"),
        "ledger_entries",
        ["account_id", "id"],
        unique=False,
    )


def downgrade() -> None:
    # Derrubar a tabela remove seus índices; a ordem inversa respeita as FKs.
    op.drop_table("ledger_entries")
    op.drop_table("idempotency_keys")
    op.drop_table("alert_evidence")
    op.drop_table("transfers")
    op.drop_table("risk_alerts")
    op.drop_table("ground_truth_case_accounts")
    op.drop_table("account_devices")
    op.drop_table("customer_identifiers")
    op.drop_table("accounts")
    op.drop_table("sync_state")
    op.drop_table("risk_rules")
    op.drop_table("ground_truth_cases")
    op.drop_table("devices")
    op.drop_table("customers")
    op.drop_table("analysis_jobs")
