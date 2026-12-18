"""sso: users.oidc_subject

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-19 10:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('oidc_subject', sa.String(length=512), nullable=True))
        batch_op.create_index('uq_users_oidc_subject', ['oidc_subject'], unique=True, postgresql_where=sa.text('oidc_subject IS NOT NULL'), sqlite_where=sa.text('oidc_subject IS NOT NULL'))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_index('uq_users_oidc_subject', postgresql_where=sa.text('oidc_subject IS NOT NULL'), sqlite_where=sa.text('oidc_subject IS NOT NULL'))
        batch_op.drop_column('oidc_subject')
