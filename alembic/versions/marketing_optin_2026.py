"""users.marketing_opt_in / marketing_opt_in_at — promotional email only with consent

Revision ID: marketing_optin_2026
Revises: user_consent_2026
Create Date: 2026-12-16
"""
from alembic import op
import sqlalchemy as sa

revision = 'marketing_optin_2026'
down_revision = 'user_consent_2026'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('marketing_opt_in', sa.Boolean(), nullable=False, server_default='0'))
    op.add_column('users', sa.Column('marketing_opt_in_at', sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column('users', 'marketing_opt_in_at')
    op.drop_column('users', 'marketing_opt_in')
