"""Schema relacional do Nexus, declarado uma única vez em SQLAlchemy Core.

A migration Alembic materializa este MetaData; `alembic check` garante que os dois não divergem.
Convenções (spec §5.1): dinheiro em BIGINT centavos, DATETIME(6) em UTC, PK BIGINT UNSIGNED.
"""

from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql

metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

TABLE_ARGS: dict[str, Any] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}

ID = mysql.BIGINT(unsigned=True)
MONEY = mysql.BIGINT()
TS = mysql.DATETIME(fsp=6)
UUID_BIN = mysql.BINARY(16)
HASH = mysql.BINARY(32)


def _pk() -> Column[Any]:
    return Column("id", ID, primary_key=True, autoincrement=True)


def _fk(name: str, target: str, *, nullable: bool = False) -> Column[Any]:
    return Column(name, ID, ForeignKey(target, ondelete="RESTRICT"), nullable=nullable)


def _created_at() -> Column[Any]:
    return Column("created_at", TS, nullable=False, server_default=text("CURRENT_TIMESTAMP(6)"))


def _updated_at() -> Column[Any]:
    return Column(
        "updated_at",
        TS,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
    )


def _in(column: str, *values: str) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


customers = Table(
    "customers",
    metadata,
    _pk(),
    Column("public_id", UUID_BIN, nullable=False, unique=True),
    Column("full_name", mysql.VARCHAR(120), nullable=False),
    _created_at(),
    _updated_at(),
    Index(None, "updated_at", "id"),
    **TABLE_ARGS,
)

customer_identifiers = Table(
    "customer_identifiers",
    metadata,
    _pk(),
    _fk("customer_id", "customers.id"),
    Column("type", mysql.VARCHAR(16), nullable=False),
    Column("value_hash", HASH, nullable=False),
    _created_at(),
    CheckConstraint(_in("type", "phone", "email", "address", "ip"), name="type"),
    UniqueConstraint("customer_id", "type", "value_hash"),
    Index(None, "type", "value_hash"),
    **TABLE_ARGS,
)

accounts = Table(
    "accounts",
    metadata,
    _pk(),
    Column("public_id", UUID_BIN, nullable=False, unique=True),
    _fk("customer_id", "customers.id", nullable=True),
    Column("kind", mysql.VARCHAR(16), nullable=False),
    Column("status", mysql.VARCHAR(16), nullable=False, server_default="active"),
    Column("balance_cents", MONEY, nullable=False, server_default="0"),
    Column("version", mysql.INTEGER(unsigned=True), nullable=False, server_default="0"),
    _created_at(),
    _updated_at(),
    CheckConstraint(_in("kind", "customer", "system"), name="kind"),
    CheckConstraint(_in("status", "active", "frozen", "closed"), name="status"),
    CheckConstraint("kind = 'system' OR customer_id IS NOT NULL", name="customer_owner"),
    CheckConstraint("kind = 'system' OR balance_cents >= 0", name="non_negative_balance"),
    Index(None, "updated_at", "id"),
    **TABLE_ARGS,
)

devices = Table(
    "devices",
    metadata,
    _pk(),
    Column("fingerprint_hash", HASH, nullable=False, unique=True),
    Column("platform", mysql.VARCHAR(16), nullable=False),
    _created_at(),
    CheckConstraint(_in("platform", "android", "ios", "web"), name="platform"),
    **TABLE_ARGS,
)

account_devices = Table(
    "account_devices",
    metadata,
    _fk("account_id", "accounts.id"),
    _fk("device_id", "devices.id"),
    Column("first_seen_at", TS, nullable=False),
    Column("last_seen_at", TS, nullable=False),
    _created_at(),
    _updated_at(),
    PrimaryKeyConstraint("account_id", "device_id"),
    Index(None, "device_id", "account_id"),
    Index(None, "updated_at", "account_id", "device_id"),
    **TABLE_ARGS,
)

transfers = Table(
    "transfers",
    metadata,
    _pk(),
    Column("public_id", UUID_BIN, nullable=False, unique=True),
    _fk("source_account_id", "accounts.id"),
    _fk("destination_account_id", "accounts.id"),
    Column("amount_cents", MONEY, nullable=False),
    Column("status", mysql.VARCHAR(16), nullable=False),
    Column("rejection_reason", mysql.VARCHAR(64), nullable=True),
    Column("created_at", TS, nullable=False),
    CheckConstraint("amount_cents > 0", name="positive_amount"),
    CheckConstraint("source_account_id <> destination_account_id", name="distinct_accounts"),
    CheckConstraint(_in("status", "posted", "rejected"), name="status"),
    CheckConstraint(
        "(status = 'rejected') = (rejection_reason IS NOT NULL)", name="rejection_reason"
    ),
    Index(None, "source_account_id", "created_at"),
    Index(None, "destination_account_id", "created_at"),
    Index(None, "created_at"),
    **TABLE_ARGS,
)

ledger_entries = Table(
    "ledger_entries",
    metadata,
    _pk(),
    _fk("transfer_id", "transfers.id"),
    _fk("account_id", "accounts.id"),
    Column("amount_cents", MONEY, nullable=False),
    _created_at(),
    CheckConstraint("amount_cents <> 0", name="non_zero_amount"),
    UniqueConstraint("transfer_id", "account_id"),
    Index(None, "account_id", "id"),
    **TABLE_ARGS,
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    _pk(),
    # Chave comparada byte a byte: com a collation padrão (_ai_ci), "abc" e "ABC" colidiriam.
    Column(
        "idem_key",
        mysql.VARCHAR(128, charset="ascii", collation="ascii_bin"),
        nullable=False,
        unique=True,
    ),
    Column("request_hash", HASH, nullable=False),
    _fk("transfer_id", "transfers.id", nullable=True),
    Column("response_status", mysql.SMALLINT(), nullable=True),
    Column("response_body", mysql.JSON(), nullable=True),
    Column("expires_at", TS, nullable=False),
    _created_at(),
    Index(None, "expires_at"),
    **TABLE_ARGS,
)

risk_rules = Table(
    "risk_rules",
    metadata,
    _pk(),
    Column("code", mysql.VARCHAR(48), nullable=False),
    Column("version", mysql.INTEGER(unsigned=True), nullable=False),
    Column("description", mysql.VARCHAR(255), nullable=False),
    Column("params", mysql.JSON(), nullable=False),
    Column("is_active", mysql.TINYINT(1), nullable=False, server_default="1"),
    _created_at(),
    UniqueConstraint("code", "version"),
    **TABLE_ARGS,
)

risk_alerts = Table(
    "risk_alerts",
    metadata,
    _pk(),
    _fk("rule_id", "risk_rules.id"),
    _fk("account_id", "accounts.id"),
    Column("window_start", TS, nullable=False),
    Column("window_end", TS, nullable=False),
    Column("severity", mysql.VARCHAR(8), nullable=False),
    Column("status", mysql.VARCHAR(16), nullable=False, server_default="open"),
    _created_at(),
    _updated_at(),
    CheckConstraint(_in("severity", "low", "medium", "high"), name="severity"),
    CheckConstraint(
        _in("status", "open", "investigating", "dismissed", "confirmed"), name="status"
    ),
    UniqueConstraint("rule_id", "account_id", "window_start"),
    Index(None, "updated_at", "id"),
    **TABLE_ARGS,
)

alert_evidence = Table(
    "alert_evidence",
    metadata,
    _pk(),
    _fk("alert_id", "risk_alerts.id"),
    Column("evidence_type", mysql.VARCHAR(16), nullable=False),
    Column("ref_id", ID, nullable=True),
    Column("details", mysql.JSON(), nullable=True),
    _created_at(),
    CheckConstraint(
        _in("evidence_type", "transfer", "account", "device", "identifier", "path"),
        name="evidence_type",
    ),
    **TABLE_ARGS,
)

analysis_jobs = Table(
    "analysis_jobs",
    metadata,
    _pk(),
    Column("job_type", mysql.VARCHAR(48), nullable=False),
    Column("payload", mysql.JSON(), nullable=False),
    Column("status", mysql.VARCHAR(16), nullable=False, server_default="queued"),
    Column("attempts", mysql.INTEGER(unsigned=True), nullable=False, server_default="0"),
    Column("max_attempts", mysql.INTEGER(unsigned=True), nullable=False, server_default="5"),
    Column("run_after", TS, nullable=False),
    Column("locked_by", mysql.VARCHAR(64), nullable=True),
    Column("locked_at", TS, nullable=True),
    Column("last_error", mysql.TEXT(), nullable=True),
    _created_at(),
    _updated_at(),
    CheckConstraint(
        _in("status", "queued", "running", "succeeded", "failed", "dead"), name="status"
    ),
    Index(None, "status", "run_after", "id"),
    Index(None, "updated_at", "id"),
    **TABLE_ARGS,
)

sync_state = Table(
    "sync_state",
    metadata,
    Column("table_name", mysql.VARCHAR(64), primary_key=True),
    Column("watermark_updated_at", TS, nullable=True),
    Column("watermark_id", ID, nullable=False, server_default="0"),
    Column("watermark_id2", ID, nullable=False, server_default="0"),
    Column("pending_max_id", ID, nullable=True),
    Column("pending_at", TS, nullable=True),
    Column("last_run_at", TS, nullable=True),
    Column("rows_synced", ID, nullable=False, server_default="0"),
    **TABLE_ARGS,
)

ground_truth_cases = Table(
    "ground_truth_cases",
    metadata,
    _pk(),
    Column("case_type", mysql.VARCHAR(24), nullable=False),
    Column("seed", mysql.BIGINT(), nullable=False),
    Column("window_start", TS, nullable=False),
    Column("window_end", TS, nullable=False),
    Column("description", mysql.VARCHAR(255), nullable=False),
    _created_at(),
    CheckConstraint(
        _in("case_type", "cycle", "smurfing", "burst", "shared_device", "shared_identifier"),
        name="case_type",
    ),
    **TABLE_ARGS,
)

ground_truth_case_accounts = Table(
    "ground_truth_case_accounts",
    metadata,
    _fk("case_id", "ground_truth_cases.id"),
    _fk("account_id", "accounts.id"),
    Column("role", mysql.VARCHAR(16), nullable=False),
    PrimaryKeyConstraint("case_id", "account_id"),
    CheckConstraint(_in("role", "member", "collector", "source", "actor"), name="role"),
    **TABLE_ARGS,
)
