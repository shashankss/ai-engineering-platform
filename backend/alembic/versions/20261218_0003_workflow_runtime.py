"""workflow runtime: run bookkeeping columns, queued status, changes_requested approvals, analysis/plan artifacts

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18 20:30:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WORKFLOW_OLD = ('running', 'interrupted', 'completed', 'failed', 'cancelled')
WORKFLOW_NEW = ('queued', *WORKFLOW_OLD)
APPROVAL_OLD = ('pending', 'approved', 'rejected', 'expired', 'cancelled')
APPROVAL_NEW = ('pending', 'approved', 'changes_requested', 'rejected', 'expired', 'cancelled')
ARTIFACT_OLD = ('srs', 'architecture', 'schema', 'api_spec', 'test_report', 'log', 'llm_trace', 'deploy_doc')
ARTIFACT_NEW = ('analysis', 'srs', 'plan', *ARTIFACT_OLD[1:])


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, column: str, values: tuple[str, ...]) -> None:
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.drop_constraint(op.f(f'ck_{table}_{name}'), type_='check')
        batch_op.create_check_constraint(op.f(f'ck_{table}_{name}'), _in(column, values))


def upgrade() -> None:
    with op.batch_alter_table('workflow_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('resume_payload', sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), 'postgresql'), nullable=True))
        batch_op.add_column(sa.Column('outcome', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('error', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.add_column(sa.Column('started_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index('ix_workflow_runs_status', ['status'], unique=False)
    _swap_check('workflow_runs', 'workflowstatus', 'status', WORKFLOW_NEW)
    _swap_check('approvals', 'approvalstatus', 'status', APPROVAL_NEW)
    _swap_check('artifacts', 'artifactkind', 'kind', ARTIFACT_NEW)


def downgrade() -> None:
    op.execute("UPDATE workflow_runs SET status = 'failed' WHERE status = 'queued'")
    op.execute("UPDATE approvals SET status = 'rejected' WHERE status = 'changes_requested'")
    op.execute("DELETE FROM artifacts WHERE kind IN ('analysis', 'plan')")
    _swap_check('artifacts', 'artifactkind', 'kind', ARTIFACT_OLD)
    _swap_check('approvals', 'approvalstatus', 'status', APPROVAL_OLD)
    _swap_check('workflow_runs', 'workflowstatus', 'status', WORKFLOW_OLD)
    with op.batch_alter_table('workflow_runs', schema=None) as batch_op:
        batch_op.drop_index('ix_workflow_runs_status')
        batch_op.drop_column('finished_at')
        batch_op.drop_column('started_at')
        batch_op.drop_column('attempts')
        batch_op.drop_column('error')
        batch_op.drop_column('outcome')
        batch_op.drop_column('resume_payload')
