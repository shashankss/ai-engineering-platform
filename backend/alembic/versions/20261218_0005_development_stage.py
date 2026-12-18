"""development stage: workspaces, tool audit columns, PR details, shared repos

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18 23:30:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0005'
down_revision: str | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'workspaces',
        sa.Column('project_id', sa.Uuid(), nullable=False),
        sa.Column('task_id', sa.Uuid(), nullable=True),
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('repo_full_name', sa.String(length=200), nullable=False),
        sa.Column('branch', sa.String(length=255), nullable=False),
        sa.Column('base_branch', sa.String(length=255), nullable=False),
        sa.Column('head_sha', sa.String(length=40), nullable=True),
        sa.Column('status', sa.Enum('active', 'destroyed', name='workspacestatus', native_enum=False, create_constraint=True, length=32), nullable=False),
        sa.Column('destroyed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_workspaces_project_id_projects'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id'], name=op.f('fk_workspaces_task_id_tasks'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workspaces')),
        sa.UniqueConstraint('key', name=op.f('uq_workspaces_key')),
    )
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.create_index('ix_workspaces_project_task', ['project_id', 'task_id'], unique=False)

    with op.batch_alter_table('tool_invocations', schema=None) as batch_op:
        batch_op.add_column(sa.Column('workspace_key', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('agent', sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column('reason', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('result_summary', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('error', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index('ix_tool_invocations_workspace', ['workspace_key'], unique=False)

    with op.batch_alter_table('pull_requests', schema=None) as batch_op:
        batch_op.add_column(sa.Column('url', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('title', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('base_branch', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('ci_checked_at', sa.DateTime(timezone=True), nullable=True))

    # Several projects may develop in one repository (e.g. the test repo); branches are prefixed per project.
    with op.batch_alter_table('github_repositories', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('uq_github_repositories_github_repo_id'), type_='unique')
        batch_op.create_index('ix_github_repositories_repo_id', ['github_repo_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('github_repositories', schema=None) as batch_op:
        batch_op.drop_index('ix_github_repositories_repo_id')
        batch_op.create_unique_constraint(op.f('uq_github_repositories_github_repo_id'), ['github_repo_id'])
    with op.batch_alter_table('pull_requests', schema=None) as batch_op:
        batch_op.drop_column('ci_checked_at')
        batch_op.drop_column('base_branch')
        batch_op.drop_column('title')
        batch_op.drop_column('url')
    with op.batch_alter_table('tool_invocations', schema=None) as batch_op:
        batch_op.drop_index('ix_tool_invocations_workspace')
        batch_op.drop_column('finished_at')
        batch_op.drop_column('error')
        batch_op.drop_column('result_summary')
        batch_op.drop_column('reason')
        batch_op.drop_column('agent')
        batch_op.drop_column('workspace_key')
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.drop_index('ix_workspaces_project_task')
    op.drop_table('workspaces')
