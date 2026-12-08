"""acronym_mapping: status and source columns replace is_active

Revision ID: 977c1515a8e6
Revises: 5b7dea819fa4
Create Date: 2026-11-25 12:00:00.000000

status: active | pending | inactive | rejected. Search reads only active and pending rows.
source: user (bulk upload, seed CSV) | llm (found by the LLM fallback).
Existing rows: is_active true -> active, false -> inactive; source -> user.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '977c1515a8e6'
down_revision: Union[str, Sequence[str], None] = '5b7dea819fa4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'acronym_mapping'


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(TABLE, sa.Column(
        'status', sa.String(length=16), nullable=False, server_default=sa.text("'active'")
    ))
    op.add_column(TABLE, sa.Column(
        'source', sa.String(length=16), nullable=False, server_default=sa.text("'user'")
    ))
    op.execute(f"UPDATE {TABLE} SET status = 'inactive' WHERE is_active = false")
    op.create_check_constraint(
        'ck_acronym_status', TABLE, "status IN ('active', 'pending', 'inactive', 'rejected')"
    )
    op.create_check_constraint('ck_acronym_source', TABLE, "source IN ('user', 'llm')")

    op.drop_index('idx_acronym_active', table_name=TABLE)
    op.drop_column(TABLE, 'is_active')
    op.create_index('idx_acronym_status', TABLE, ['acronym', 'status'])


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column(TABLE, sa.Column(
        'is_active', sa.Boolean(), nullable=False, server_default=sa.text('true')
    ))
    # pending and rejected did not exist before; only active rows stay active.
    op.execute(f"UPDATE {TABLE} SET is_active = (status = 'active')")
    op.drop_index('idx_acronym_status', table_name=TABLE)
    op.create_index('idx_acronym_active', TABLE, ['acronym', 'is_active'])

    op.drop_constraint('ck_acronym_source', TABLE, type_='check')
    op.drop_constraint('ck_acronym_status', TABLE, type_='check')
    op.drop_column(TABLE, 'source')
    op.drop_column(TABLE, 'status')
