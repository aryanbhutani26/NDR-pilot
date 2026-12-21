"""refine tms_operations uniqueness and pre_state

Revision ID: f6a12adb5b17
Revises: 3747c6ae32fa
Create Date: 2026-12-21 12:30:27.333866
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f6a12adb5b17'
down_revision: Union[str, None] = '3747c6ae32fa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'tms_operations',
        sa.Column(
            'pre_state',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.drop_index('uq_tms_ops_no_duplicate_active', table_name='tms_operations')
    op.create_index(
        'uq_tms_ops_no_duplicate_active',
        'tms_operations',
        ['shipment_id', 'operation_type'],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'IN_FLIGHT', 'AMBIGUOUS')"),
    )


def downgrade() -> None:
    op.drop_index('uq_tms_ops_no_duplicate_active', table_name='tms_operations')
    op.create_index(
        'uq_tms_ops_no_duplicate_active',
        'tms_operations',
        ['shipment_id', 'operation_type'],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'IN_FLIGHT', 'AMBIGUOUS', 'VERIFIED')"),
    )
    op.drop_column('tms_operations', 'pre_state')
