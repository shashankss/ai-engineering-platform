"""jira replaces openproject: tracker columns, webhook source and external system values

Existing rows were linked to OpenProject, not Jira: their links are dropped and they are *not* marked for push,
so upgrading does not flood Jira with every historical project. "Sync now" on a project exports it.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19 18:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, column: str, values: tuple[str, ...]) -> None:
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.drop_constraint(op.f(f'ck_{table}_{name}'), type_='check')
        batch_op.create_check_constraint(op.f(f'ck_{table}_{name}'), _in(column, values))


def upgrade() -> None:
    op.execute("DELETE FROM webhook_events WHERE source = 'openproject'")
    op.execute("DELETE FROM external_sync_log WHERE system = 'openproject'")
    _swap_check('webhook_events', 'webhooksource', 'source', ('github', 'jira'))
    _swap_check('external_sync_log', 'externalsystem', 'system', ('jira', 'github'))

    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_index('uq_projects_openproject_id', postgresql_where=sa.text('openproject_id IS NOT NULL'), sqlite_where=sa.text('openproject_id IS NOT NULL'))
        batch_op.drop_column('openproject_id')
        batch_op.drop_column('openproject_sync_dirty')
        batch_op.drop_column('openproject_synced_at')
        batch_op.drop_column('openproject_reconciled_at')
        batch_op.drop_column('openproject_sync_error')
        batch_op.add_column(sa.Column('jira_label', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('jira_sync_dirty', sa.Boolean(), server_default=sa.text('(true)'), nullable=False))
        batch_op.add_column(sa.Column('jira_synced_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('jira_reconciled_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('jira_sync_error', sa.Text(), nullable=True))
        batch_op.create_index('uq_projects_jira_label', ['jira_label'], unique=True, postgresql_where=sa.text('jira_label IS NOT NULL'), sqlite_where=sa.text('jira_label IS NOT NULL'))

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_index('ix_tasks_sync_dirty', postgresql_where=sa.text('openproject_sync_dirty'), sqlite_where=sa.text('openproject_sync_dirty = 1'))
        batch_op.drop_index('uq_tasks_openproject_id', postgresql_where=sa.text('openproject_id IS NOT NULL'), sqlite_where=sa.text('openproject_id IS NOT NULL'))
        batch_op.drop_column('openproject_id')
        batch_op.drop_column('openproject_lock_version')
        batch_op.drop_column('openproject_sync_dirty')
        batch_op.drop_column('openproject_sync_error')
        batch_op.add_column(sa.Column('jira_issue_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('jira_issue_key', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('jira_sync_dirty', sa.Boolean(), server_default=sa.text('(true)'), nullable=False))
        batch_op.add_column(sa.Column('jira_sync_error', sa.Text(), nullable=True))
        batch_op.create_index('ix_tasks_sync_dirty', ['project_id'], unique=False, postgresql_where=sa.text('jira_sync_dirty'), sqlite_where=sa.text('jira_sync_dirty = 1'))
        batch_op.create_index('uq_tasks_jira_issue_id', ['jira_issue_id'], unique=True, postgresql_where=sa.text('jira_issue_id IS NOT NULL'), sqlite_where=sa.text('jira_issue_id IS NOT NULL'))

    with op.batch_alter_table('task_dependencies', schema=None) as batch_op:
        batch_op.drop_column('openproject_relation_id')
        batch_op.drop_column('openproject_sync_error')
        batch_op.add_column(sa.Column('jira_link_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('jira_sync_error', sa.Text(), nullable=True))

    # Historical rows stay out of Jira until someone asks ("Sync now"); new rows default to dirty.
    op.execute("UPDATE projects SET jira_sync_dirty = false")
    op.execute("UPDATE tasks SET jira_sync_dirty = false")
    # Their dependencies would otherwise be pushed as soon as both tasks are linked; that is the wanted behaviour
    # after a "Sync now", and harmless before (unlinked tasks are skipped).


def downgrade() -> None:
    op.execute("DELETE FROM webhook_events WHERE source = 'jira'")
    op.execute("DELETE FROM external_sync_log WHERE system = 'jira'")

    with op.batch_alter_table('task_dependencies', schema=None) as batch_op:
        batch_op.drop_column('jira_sync_error')
        batch_op.drop_column('jira_link_id')
        batch_op.add_column(sa.Column('openproject_relation_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('openproject_sync_error', sa.Text(), nullable=True))

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_index('uq_tasks_jira_issue_id', postgresql_where=sa.text('jira_issue_id IS NOT NULL'), sqlite_where=sa.text('jira_issue_id IS NOT NULL'))
        batch_op.drop_index('ix_tasks_sync_dirty', postgresql_where=sa.text('jira_sync_dirty'), sqlite_where=sa.text('jira_sync_dirty = 1'))
        batch_op.drop_column('jira_sync_error')
        batch_op.drop_column('jira_sync_dirty')
        batch_op.drop_column('jira_issue_key')
        batch_op.drop_column('jira_issue_id')
        batch_op.add_column(sa.Column('openproject_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('openproject_lock_version', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('openproject_sync_dirty', sa.Boolean(), server_default=sa.text('(true)'), nullable=False))
        batch_op.add_column(sa.Column('openproject_sync_error', sa.Text(), nullable=True))
        batch_op.create_index('uq_tasks_openproject_id', ['openproject_id'], unique=True, postgresql_where=sa.text('openproject_id IS NOT NULL'), sqlite_where=sa.text('openproject_id IS NOT NULL'))
        batch_op.create_index('ix_tasks_sync_dirty', ['project_id'], unique=False, postgresql_where=sa.text('openproject_sync_dirty'), sqlite_where=sa.text('openproject_sync_dirty = 1'))

    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_index('uq_projects_jira_label', postgresql_where=sa.text('jira_label IS NOT NULL'), sqlite_where=sa.text('jira_label IS NOT NULL'))
        batch_op.drop_column('jira_sync_error')
        batch_op.drop_column('jira_reconciled_at')
        batch_op.drop_column('jira_synced_at')
        batch_op.drop_column('jira_sync_dirty')
        batch_op.drop_column('jira_label')
        batch_op.add_column(sa.Column('openproject_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('openproject_sync_dirty', sa.Boolean(), server_default=sa.text('(true)'), nullable=False))
        batch_op.add_column(sa.Column('openproject_synced_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('openproject_reconciled_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('openproject_sync_error', sa.Text(), nullable=True))
        batch_op.create_index('uq_projects_openproject_id', ['openproject_id'], unique=True, postgresql_where=sa.text('openproject_id IS NOT NULL'), sqlite_where=sa.text('openproject_id IS NOT NULL'))

    _swap_check('external_sync_log', 'externalsystem', 'system', ('openproject', 'github'))
    _swap_check('webhook_events', 'webhooksource', 'source', ('github', 'openproject'))
