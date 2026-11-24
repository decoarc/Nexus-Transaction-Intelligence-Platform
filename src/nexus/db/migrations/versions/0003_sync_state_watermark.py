"""sync_state: marca de três colunas e instantâneo pendente

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sync_state",
        sa.Column("watermark_id2", mysql.BIGINT(unsigned=True), nullable=False, server_default="0"),
    )
    op.add_column(
        "sync_state", sa.Column("pending_max_id", mysql.BIGINT(unsigned=True), nullable=True)
    )
    op.add_column("sync_state", sa.Column("pending_at", mysql.DATETIME(fsp=6), nullable=True))


def downgrade() -> None:
    op.drop_column("sync_state", "pending_at")
    op.drop_column("sync_state", "pending_max_id")
    op.drop_column("sync_state", "watermark_id2")
