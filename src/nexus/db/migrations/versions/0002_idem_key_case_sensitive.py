"""idem_key em ascii_bin (comparação exata, sensível a maiúsculas)

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-19 19:00:00
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "idempotency_keys",
        "idem_key",
        existing_type=mysql.VARCHAR(128),
        type_=mysql.VARCHAR(128, charset="ascii", collation="ascii_bin"),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Falha com erro 1062 se existirem chaves que só diferem em maiúsculas/minúsculas:
    # a collation antiga as considera iguais. Apague uma delas antes de voltar.
    op.alter_column(
        "idempotency_keys",
        "idem_key",
        existing_type=mysql.VARCHAR(128, charset="ascii", collation="ascii_bin"),
        type_=mysql.VARCHAR(128),
        existing_nullable=False,
    )
