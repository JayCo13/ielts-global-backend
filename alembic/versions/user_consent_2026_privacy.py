"""user_consents: proof of consent to the Terms + Personal Data Protection Policy.

Revision ID: user_consent_2026
Revises: creator_bonus_2026
Create Date: 2026-12-11 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'user_consent_2026'
down_revision: Union[str, Sequence[str], None] = 'creator_bonus_2026'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'user_consents',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False),
        sa.Column('policy_version', sa.String(20), nullable=False),
        sa.Column('method', sa.String(20), nullable=False),
        sa.Column('age_confirmed', sa.Boolean(), nullable=False, server_default=sa.text('0')),
        sa.Column('ip_address', sa.String(64), nullable=True),
        sa.Column('user_agent', sa.String(255), nullable=True),
        sa.Column('consented_at', sa.DateTime(), nullable=True),
        mysql_charset='utf8mb4',
    )
    op.create_index('ix_user_consents_user_id', 'user_consents', ['user_id'])
    op.create_index('ix_user_consents_consented_at', 'user_consents', ['consented_at'])


def downgrade() -> None:
    op.drop_index('ix_user_consents_consented_at', table_name='user_consents')
    op.drop_index('ix_user_consents_user_id', table_name='user_consents')
    op.drop_table('user_consents')
