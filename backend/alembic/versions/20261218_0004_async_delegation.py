"""async delegation: a2a_tasks.result + idempotency_key, review artifacts

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-18 22:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0004'
down_revision: str | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ARTIFACT_OLD = ('analysis', 'srs', 'plan', 'architecture', 'schema', 'api_spec', 'test_report', 'log', 'llm_trace', 'deploy_doc')
ARTIFACT_NEW = ('analysis', 'srs', 'plan', 'review', *ARTIFACT_OLD[3:])


def _swap_check(values: tuple[str, ...]) -> None:
    with op.batch_alter_table('artifacts', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_artifacts_artifactkind'), type_='check')
        batch_op.create_check_constraint(
            op.f('ck_artifacts_artifactkind'), f"kind IN ({', '.join(repr(v) for v in values)})"
        )


def upgrade() -> None:
    with op.batch_alter_table('a2a_tasks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('idempotency_key', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('result', sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), 'postgresql'), nullable=True))
        batch_op.create_index('uq_a2a_tasks_idempotency_key', ['idempotency_key'], unique=True, postgresql_where=sa.text('idempotency_key IS NOT NULL'), sqlite_where=sa.text('idempotency_key IS NOT NULL'))
    _swap_check(ARTIFACT_NEW)


def downgrade() -> None:
    op.execute("DELETE FROM artifacts WHERE kind = 'review'")
    _swap_check(ARTIFACT_OLD)
    with op.batch_alter_table('a2a_tasks', schema=None) as batch_op:
        batch_op.drop_index('uq_a2a_tasks_idempotency_key', postgresql_where=sa.text('idempotency_key IS NOT NULL'), sqlite_where=sa.text('idempotency_key IS NOT NULL'))
        batch_op.drop_column('result')
        batch_op.drop_column('idempotency_key')
