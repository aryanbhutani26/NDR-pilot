"""add reminder check constraint

Revision ID: b51245019dab
Revises: 306fe4fdb4f7
Create Date: 2026-12-21 12:53:35.800188
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b51245019dab'
down_revision: Union[str, None] = '306fe4fdb4f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_check_constraint(
        'ck_conversations_max_one_reminder',
        'conversations',
        'reminder_count >= 0 AND reminder_count <= 1',
    )


def downgrade() -> None:
    op.drop_constraint('ck_conversations_max_one_reminder', 'conversations', type_='check')
