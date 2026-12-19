BEGIN;

CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 0001

CREATE TABLE agent_definitions (
    name VARCHAR(120) NOT NULL, 
    role VARCHAR(32) NOT NULL, 
    card_url TEXT NOT NULL, 
    card JSONB NOT NULL, 
    card_sha256 VARCHAR(64), 
    default_model VARCHAR(200), 
    enabled BOOLEAN DEFAULT (true) NOT NULL, 
    last_seen_at TIMESTAMP WITH TIME ZONE, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_agent_definitions PRIMARY KEY (id), 
    CONSTRAINT uq_agent_definitions_name UNIQUE (name), 
    CONSTRAINT ck_agent_definitions_agentrole CHECK (role IN ('supervisor', 'engineering', 'qa', 'security', 'devops', 'docs'))
);

CREATE TABLE audit_events (
    id BIGSERIAL NOT NULL, 
    event_id UUID NOT NULL, 
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    actor_type VARCHAR(32) NOT NULL, 
    actor_id VARCHAR(200) NOT NULL, 
    event_type VARCHAR(120) NOT NULL, 
    event_version INTEGER NOT NULL, 
    entity_type VARCHAR(64) NOT NULL, 
    entity_id UUID, 
    project_id UUID, 
    payload JSONB NOT NULL, 
    trace_id VARCHAR(64), 
    published BOOLEAN DEFAULT (false) NOT NULL, 
    CONSTRAINT pk_audit_events PRIMARY KEY (id), 
    CONSTRAINT uq_audit_events_event_id UNIQUE (event_id), 
    CONSTRAINT ck_audit_events_actortype CHECK (actor_type IN ('user', 'agent', 'system', 'webhook'))
);

CREATE INDEX ix_audit_events_entity ON audit_events (entity_type, entity_id);

CREATE INDEX ix_audit_events_project_occurred ON audit_events (project_id, occurred_at);

CREATE INDEX ix_audit_events_unpublished ON audit_events (id) WHERE NOT published;

CREATE TABLE external_sync_log (
    system VARCHAR(32) NOT NULL, 
    idempotency_key VARCHAR(255) NOT NULL, 
    operation VARCHAR(120) NOT NULL, 
    external_id VARCHAR(200), 
    status VARCHAR(32) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    id UUID NOT NULL, 
    CONSTRAINT pk_external_sync_log PRIMARY KEY (id), 
    CONSTRAINT uq_external_sync_log_idempotency_key UNIQUE (idempotency_key), 
    CONSTRAINT ck_external_sync_log_externalsystem CHECK (system IN ('openproject', 'github'))
);

CREATE TABLE idempotency_keys (
    key VARCHAR(255) NOT NULL, 
    principal VARCHAR(200) NOT NULL, 
    request_hash VARCHAR(64) NOT NULL, 
    status_code INTEGER NOT NULL, 
    response_body JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    CONSTRAINT pk_idempotency_keys PRIMARY KEY (key, principal)
);

CREATE TABLE users (
    email VARCHAR(320) NOT NULL, 
    display_name VARCHAR(200) NOT NULL, 
    role VARCHAR(32) NOT NULL, 
    password_hash TEXT, 
    is_active BOOLEAN DEFAULT (true) NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_users PRIMARY KEY (id), 
    CONSTRAINT uq_users_email UNIQUE (email), 
    CONSTRAINT ck_users_userrole CHECK (role IN ('admin', 'approver', 'member', 'viewer'))
);

CREATE TABLE projects (
    slug VARCHAR(80) NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    description TEXT, 
    status VARCHAR(32) NOT NULL, 
    health VARCHAR(32) NOT NULL, 
    owner_id UUID NOT NULL, 
    openproject_id INTEGER, 
    budget_usd NUMERIC(12, 4), 
    spent_usd NUMERIC(12, 4) DEFAULT 0 NOT NULL, 
    version INTEGER DEFAULT 1 NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_projects PRIMARY KEY (id), 
    CONSTRAINT ck_projects_budget_positive CHECK (budget_usd IS NULL OR budget_usd > 0), 
    CONSTRAINT fk_projects_owner_id_users FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE RESTRICT, 
    CONSTRAINT uq_projects_slug UNIQUE (slug), 
    CONSTRAINT ck_projects_projectstatus CHECK (status IN ('draft', 'planning', 'architecture', 'development', 'qa', 'release', 'completed', 'cancelled', 'blocked')), 
    CONSTRAINT ck_projects_projecthealth CHECK (health IN ('green', 'amber', 'red'))
);

CREATE INDEX ix_projects_owner_id ON projects (owner_id);

CREATE INDEX ix_projects_status ON projects (status);

CREATE UNIQUE INDEX uq_projects_openproject_id ON projects (openproject_id) WHERE openproject_id IS NOT NULL;

CREATE TABLE github_repositories (
    project_id UUID NOT NULL, 
    github_repo_id BIGINT NOT NULL, 
    full_name VARCHAR(200) NOT NULL, 
    installation_id BIGINT, 
    default_branch VARCHAR(200) NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_github_repositories PRIMARY KEY (id), 
    CONSTRAINT fk_github_repositories_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT uq_github_repositories_github_repo_id UNIQUE (github_repo_id), 
    CONSTRAINT uq_github_repositories_project_id UNIQUE (project_id)
);

CREATE TABLE tasks (
    project_id UUID NOT NULL, 
    parent_id UUID, 
    kind VARCHAR(32) NOT NULL, 
    title VARCHAR(255) NOT NULL, 
    description TEXT, 
    status VARCHAR(32) NOT NULL, 
    priority VARCHAR(32) NOT NULL, 
    assigned_agent VARCHAR(120), 
    openproject_id INTEGER, 
    openproject_lock_version INTEGER, 
    synced_at TIMESTAMP WITH TIME ZONE, 
    version INTEGER DEFAULT 1 NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_tasks PRIMARY KEY (id), 
    CONSTRAINT fk_tasks_parent_id_tasks FOREIGN KEY(parent_id) REFERENCES tasks (id) ON DELETE CASCADE, 
    CONSTRAINT fk_tasks_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT ck_tasks_taskkind CHECK (kind IN ('epic', 'story', 'task', 'bug', 'rework')), 
    CONSTRAINT ck_tasks_taskstatus CHECK (status IN ('new', 'ready', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled')), 
    CONSTRAINT ck_tasks_priority CHECK (priority IN ('low', 'normal', 'high', 'critical'))
);

CREATE INDEX ix_tasks_parent_id ON tasks (parent_id);

CREATE INDEX ix_tasks_project_id_status ON tasks (project_id, status);

CREATE UNIQUE INDEX uq_tasks_openproject_id ON tasks (openproject_id) WHERE openproject_id IS NOT NULL;

CREATE TABLE webhook_events (
    source VARCHAR(32) NOT NULL, 
    delivery_id VARCHAR(200) NOT NULL, 
    event_type VARCHAR(120) NOT NULL, 
    signature_valid BOOLEAN NOT NULL, 
    payload JSONB, 
    status VARCHAR(32) NOT NULL, 
    attempts INTEGER NOT NULL, 
    project_id UUID, 
    received_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    processed_at TIMESTAMP WITH TIME ZONE, 
    id UUID NOT NULL, 
    CONSTRAINT pk_webhook_events PRIMARY KEY (id), 
    CONSTRAINT fk_webhook_events_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE SET NULL, 
    CONSTRAINT uq_webhook_events_source_delivery_id UNIQUE (source, delivery_id), 
    CONSTRAINT ck_webhook_events_webhooksource CHECK (source IN ('github', 'openproject')), 
    CONSTRAINT ck_webhook_events_webhookstatus CHECK (status IN ('received', 'processing', 'processed', 'failed', 'ignored'))
);

CREATE INDEX ix_webhook_events_status_received ON webhook_events (status, received_at);

CREATE TABLE workflow_runs (
    project_id UUID NOT NULL, 
    graph_name VARCHAR(120) NOT NULL, 
    thread_id VARCHAR(200) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    current_node VARCHAR(120), 
    pending_interrupt JSONB, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_workflow_runs PRIMARY KEY (id), 
    CONSTRAINT fk_workflow_runs_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT uq_workflow_runs_thread_id UNIQUE (thread_id), 
    CONSTRAINT ck_workflow_runs_workflowstatus CHECK (status IN ('running', 'interrupted', 'completed', 'failed', 'cancelled'))
);

CREATE INDEX ix_workflow_runs_project_id ON workflow_runs (project_id);

CREATE TABLE agent_executions (
    project_id UUID NOT NULL, 
    task_id UUID, 
    agent_id UUID NOT NULL, 
    parent_execution_id UUID, 
    skill VARCHAR(120) NOT NULL, 
    workflow_node VARCHAR(120), 
    status VARCHAR(32) NOT NULL, 
    attempt INTEGER NOT NULL, 
    model VARCHAR(200), 
    prompt_tokens INTEGER DEFAULT 0 NOT NULL, 
    completion_tokens INTEGER DEFAULT 0 NOT NULL, 
    cost_usd NUMERIC(12, 4) DEFAULT 0 NOT NULL, 
    started_at TIMESTAMP WITH TIME ZONE, 
    finished_at TIMESTAMP WITH TIME ZONE, 
    error_class VARCHAR(200), 
    error_message TEXT, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_agent_executions PRIMARY KEY (id), 
    CONSTRAINT ck_agent_executions_attempt_positive CHECK (attempt >= 1), 
    CONSTRAINT fk_agent_executions_agent_id_agent_definitions FOREIGN KEY(agent_id) REFERENCES agent_definitions (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_agent_executions_parent_execution_id_agent_executions FOREIGN KEY(parent_execution_id) REFERENCES agent_executions (id) ON DELETE SET NULL, 
    CONSTRAINT fk_agent_executions_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT fk_agent_executions_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE SET NULL, 
    CONSTRAINT ck_agent_executions_executionstatus CHECK (status IN ('queued', 'running', 'waiting', 'succeeded', 'failed', 'cancelled'))
);

CREATE INDEX ix_agent_executions_active ON agent_executions (status) WHERE status IN ('queued','running','waiting');

CREATE INDEX ix_agent_executions_agent_status ON agent_executions (agent_id, status);

CREATE INDEX ix_agent_executions_project_started ON agent_executions (project_id, started_at);

CREATE INDEX ix_agent_executions_task_id ON agent_executions (task_id);

CREATE TABLE approvals (
    project_id UUID NOT NULL, 
    workflow_run_id UUID, 
    type VARCHAR(32) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    requested_by VARCHAR(200) NOT NULL, 
    decided_by UUID, 
    decision_comment TEXT, 
    context JSONB NOT NULL, 
    due_at TIMESTAMP WITH TIME ZONE, 
    decided_at TIMESTAMP WITH TIME ZONE, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_approvals PRIMARY KEY (id), 
    CONSTRAINT fk_approvals_decided_by_users FOREIGN KEY(decided_by) REFERENCES users (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_approvals_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT fk_approvals_workflow_run_id_workflow_runs FOREIGN KEY(workflow_run_id) REFERENCES workflow_runs (id) ON DELETE SET NULL, 
    CONSTRAINT ck_approvals_approvaltype CHECK (type IN ('srs', 'architecture', 'code_review', 'security', 'release', 'deployment', 'intervention')), 
    CONSTRAINT ck_approvals_approvalstatus CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'cancelled'))
);

CREATE INDEX ix_approvals_pending_project ON approvals (project_id) WHERE status = 'pending';

CREATE INDEX ix_approvals_type_status ON approvals (type, status);

CREATE TABLE pull_requests (
    repository_id UUID NOT NULL, 
    task_id UUID, 
    number INTEGER NOT NULL, 
    github_pr_id BIGINT NOT NULL, 
    head_branch VARCHAR(255) NOT NULL, 
    head_sha VARCHAR(40) NOT NULL, 
    state VARCHAR(32) NOT NULL, 
    ci_status VARCHAR(32) NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_pull_requests PRIMARY KEY (id), 
    CONSTRAINT fk_pull_requests_repository_id_github_repositories FOREIGN KEY(repository_id) REFERENCES github_repositories (id) ON DELETE CASCADE, 
    CONSTRAINT fk_pull_requests_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE SET NULL, 
    CONSTRAINT uq_pull_requests_github_pr_id UNIQUE (github_pr_id), 
    CONSTRAINT uq_pull_requests_repository_id_number UNIQUE (repository_id, number), 
    CONSTRAINT ck_pull_requests_pullrequeststate CHECK (state IN ('open', 'closed', 'merged')), 
    CONSTRAINT ck_pull_requests_cistatus CHECK (ci_status IN ('pending', 'success', 'failure', 'neutral'))
);

CREATE INDEX ix_pull_requests_head_sha ON pull_requests (head_sha);

CREATE TABLE task_dependencies (
    task_id UUID NOT NULL, 
    depends_on_task_id UUID NOT NULL, 
    relation VARCHAR(32) NOT NULL, 
    openproject_relation_id INTEGER, 
    CONSTRAINT pk_task_dependencies PRIMARY KEY (task_id, depends_on_task_id), 
    CONSTRAINT ck_task_dependencies_no_self_dependency CHECK (task_id <> depends_on_task_id), 
    CONSTRAINT fk_task_dependencies_depends_on_task_id_tasks FOREIGN KEY(depends_on_task_id) REFERENCES tasks (id) ON DELETE CASCADE, 
    CONSTRAINT fk_task_dependencies_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE, 
    CONSTRAINT ck_task_dependencies_dependencyrelation CHECK (relation IN ('blocks', 'follows'))
);

CREATE INDEX ix_task_dependencies_depends_on_task_id ON task_dependencies (depends_on_task_id);

CREATE TABLE a2a_tasks (
    execution_id UUID NOT NULL, 
    remote_task_id VARCHAR(200) NOT NULL, 
    context_id VARCHAR(200), 
    agent_url TEXT NOT NULL, 
    state VARCHAR(32) NOT NULL, 
    callback_token_hash VARCHAR(128), 
    last_event_at TIMESTAMP WITH TIME ZONE, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_a2a_tasks PRIMARY KEY (id), 
    CONSTRAINT fk_a2a_tasks_execution_id_agent_executions FOREIGN KEY(execution_id) REFERENCES agent_executions (id) ON DELETE CASCADE, 
    CONSTRAINT uq_a2a_tasks_remote_task_id UNIQUE (remote_task_id), 
    CONSTRAINT ck_a2a_tasks_a2ataskstate CHECK (state IN ('submitted', 'working', 'input_required', 'completed', 'failed', 'canceled', 'rejected'))
);

CREATE INDEX ix_a2a_tasks_state_last_event_at ON a2a_tasks (state, last_event_at);

CREATE TABLE a2a_messages (
    a2a_task_id UUID NOT NULL, 
    message_id VARCHAR(200) NOT NULL, 
    direction VARCHAR(32) NOT NULL, 
    role VARCHAR(16) NOT NULL, 
    parts_summary JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    id UUID NOT NULL, 
    CONSTRAINT pk_a2a_messages PRIMARY KEY (id), 
    CONSTRAINT fk_a2a_messages_a2a_task_id_a2a_tasks FOREIGN KEY(a2a_task_id) REFERENCES a2a_tasks (id) ON DELETE CASCADE, 
    CONSTRAINT uq_a2a_messages_message_id UNIQUE (message_id), 
    CONSTRAINT ck_a2a_messages_messagedirection CHECK (direction IN ('outbound', 'inbound'))
);

CREATE INDEX ix_a2a_messages_a2a_task_id ON a2a_messages (a2a_task_id);

CREATE TABLE artifacts (
    project_id UUID NOT NULL, 
    a2a_task_id UUID, 
    kind VARCHAR(32) NOT NULL, 
    name VARCHAR(255) NOT NULL, 
    version INTEGER NOT NULL, 
    uri TEXT NOT NULL, 
    sha256 VARCHAR(64) NOT NULL, 
    size_bytes BIGINT NOT NULL, 
    content_type VARCHAR(200) NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_artifacts PRIMARY KEY (id), 
    CONSTRAINT ck_artifacts_size_non_negative CHECK (size_bytes >= 0), 
    CONSTRAINT fk_artifacts_a2a_task_id_a2a_tasks FOREIGN KEY(a2a_task_id) REFERENCES a2a_tasks (id) ON DELETE SET NULL, 
    CONSTRAINT fk_artifacts_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT ck_artifacts_artifactkind CHECK (kind IN ('srs', 'architecture', 'schema', 'api_spec', 'test_report', 'log', 'llm_trace', 'deploy_doc'))
);

CREATE INDEX ix_artifacts_project_kind_version ON artifacts (project_id, kind, version);

CREATE TABLE llm_calls (
    execution_id UUID NOT NULL, 
    model VARCHAR(200) NOT NULL, 
    provider VARCHAR(120), 
    generation_id VARCHAR(200), 
    prompt_tokens INTEGER NOT NULL, 
    completion_tokens INTEGER NOT NULL, 
    cost_usd NUMERIC(12, 4), 
    latency_ms INTEGER, 
    status VARCHAR(32) NOT NULL, 
    trace_artifact_id UUID, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_llm_calls PRIMARY KEY (id), 
    CONSTRAINT fk_llm_calls_execution_id_agent_executions FOREIGN KEY(execution_id) REFERENCES agent_executions (id) ON DELETE CASCADE, 
    CONSTRAINT fk_llm_calls_trace_artifact_id_artifacts FOREIGN KEY(trace_artifact_id) REFERENCES artifacts (id) ON DELETE SET NULL
);

CREATE INDEX ix_llm_calls_execution_id ON llm_calls (execution_id);

CREATE INDEX ix_llm_calls_model_created_at ON llm_calls (model, created_at);

CREATE TABLE requirements (
    project_id UUID NOT NULL, 
    revision INTEGER NOT NULL, 
    raw_text TEXT NOT NULL, 
    srs_artifact_id UUID, 
    acceptance_criteria JSONB, 
    status VARCHAR(32) NOT NULL, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_requirements PRIMARY KEY (id), 
    CONSTRAINT fk_requirements_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT fk_requirements_srs_artifact_id_artifacts FOREIGN KEY(srs_artifact_id) REFERENCES artifacts (id) ON DELETE SET NULL, 
    CONSTRAINT uq_requirements_project_id_revision UNIQUE (project_id, revision), 
    CONSTRAINT ck_requirements_requirementstatus CHECK (status IN ('submitted', 'analysed', 'approved', 'superseded'))
);

CREATE TABLE test_runs (
    task_id UUID NOT NULL, 
    pull_request_id UUID, 
    source VARCHAR(32) NOT NULL, 
    head_sha VARCHAR(40), 
    status VARCHAR(32) NOT NULL, 
    total INTEGER, 
    failed INTEGER, 
    report_artifact_id UUID, 
    github_check_suite_id BIGINT, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_test_runs PRIMARY KEY (id), 
    CONSTRAINT fk_test_runs_pull_request_id_pull_requests FOREIGN KEY(pull_request_id) REFERENCES pull_requests (id) ON DELETE SET NULL, 
    CONSTRAINT fk_test_runs_report_artifact_id_artifacts FOREIGN KEY(report_artifact_id) REFERENCES artifacts (id) ON DELETE SET NULL, 
    CONSTRAINT fk_test_runs_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE, 
    CONSTRAINT ck_test_runs_testrunsource CHECK (source IN ('ci', 'sandbox', 'qa_agent')), 
    CONSTRAINT ck_test_runs_testrunstatus CHECK (status IN ('running', 'passed', 'failed', 'error'))
);

CREATE INDEX ix_test_runs_head_sha ON test_runs (head_sha);

CREATE INDEX ix_test_runs_task_created ON test_runs (task_id, created_at);

CREATE TABLE tool_invocations (
    execution_id UUID NOT NULL, 
    server VARCHAR(64) NOT NULL, 
    tool VARCHAR(120) NOT NULL, 
    args_digest VARCHAR(64) NOT NULL, 
    args_redacted JSONB, 
    decision VARCHAR(32) NOT NULL, 
    exit_code INTEGER, 
    duration_ms INTEGER, 
    output_artifact_id UUID, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
    CONSTRAINT pk_tool_invocations PRIMARY KEY (id), 
    CONSTRAINT fk_tool_invocations_execution_id_agent_executions FOREIGN KEY(execution_id) REFERENCES agent_executions (id) ON DELETE CASCADE, 
    CONSTRAINT fk_tool_invocations_output_artifact_id_artifacts FOREIGN KEY(output_artifact_id) REFERENCES artifacts (id) ON DELETE SET NULL, 
    CONSTRAINT ck_tool_invocations_tooldecision CHECK (decision IN ('allowed', 'denied'))
);

CREATE INDEX ix_tool_invocations_execution_id ON tool_invocations (execution_id);

CREATE OR REPLACE FUNCTION audit_events_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'audit_events is append-only (DELETE rejected)';
  END IF;
  IF (to_jsonb(NEW) - 'published') IS DISTINCT FROM (to_jsonb(OLD) - 'published')
     OR (OLD.published AND NOT NEW.published) THEN
    RAISE EXCEPTION 'audit_events is append-only (only published false->true allowed)';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;;

CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION audit_events_guard();

INSERT INTO alembic_version (version_num) VALUES ('0001') RETURNING alembic_version.version_num;

-- Running upgrade 0001 -> 0002

ALTER TABLE projects ADD COLUMN openproject_sync_dirty BOOLEAN DEFAULT (true) NOT NULL;

ALTER TABLE projects ADD COLUMN openproject_synced_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE projects ADD COLUMN openproject_reconciled_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE projects ADD COLUMN openproject_sync_error TEXT;

ALTER TABLE task_dependencies ADD COLUMN openproject_sync_error TEXT;

ALTER TABLE tasks ADD COLUMN openproject_sync_dirty BOOLEAN DEFAULT (true) NOT NULL;

ALTER TABLE tasks ADD COLUMN openproject_sync_error TEXT;

CREATE INDEX ix_tasks_sync_dirty ON tasks (project_id) WHERE openproject_sync_dirty;

UPDATE alembic_version SET version_num='0002' WHERE alembic_version.version_num = '0001';

-- Running upgrade 0002 -> 0003

ALTER TABLE workflow_runs ADD COLUMN resume_payload JSONB;

ALTER TABLE workflow_runs ADD COLUMN outcome VARCHAR(64);

ALTER TABLE workflow_runs ADD COLUMN error TEXT;

ALTER TABLE workflow_runs ADD COLUMN attempts INTEGER DEFAULT 0 NOT NULL;

ALTER TABLE workflow_runs ADD COLUMN started_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE workflow_runs ADD COLUMN finished_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_workflow_runs_status ON workflow_runs (status);

ALTER TABLE workflow_runs DROP CONSTRAINT ck_workflow_runs_workflowstatus;

ALTER TABLE workflow_runs ADD CONSTRAINT ck_workflow_runs_workflowstatus CHECK (status IN ('queued', 'running', 'interrupted', 'completed', 'failed', 'cancelled'));

ALTER TABLE approvals DROP CONSTRAINT ck_approvals_approvalstatus;

ALTER TABLE approvals ADD CONSTRAINT ck_approvals_approvalstatus CHECK (status IN ('pending', 'approved', 'changes_requested', 'rejected', 'expired', 'cancelled'));

ALTER TABLE artifacts DROP CONSTRAINT ck_artifacts_artifactkind;

ALTER TABLE artifacts ADD CONSTRAINT ck_artifacts_artifactkind CHECK (kind IN ('analysis', 'srs', 'plan', 'architecture', 'schema', 'api_spec', 'test_report', 'log', 'llm_trace', 'deploy_doc'));

UPDATE alembic_version SET version_num='0003' WHERE alembic_version.version_num = '0002';

-- Running upgrade 0003 -> 0004

ALTER TABLE a2a_tasks ADD COLUMN idempotency_key VARCHAR(255);

ALTER TABLE a2a_tasks ADD COLUMN result JSONB;

CREATE UNIQUE INDEX uq_a2a_tasks_idempotency_key ON a2a_tasks (idempotency_key) WHERE idempotency_key IS NOT NULL;

ALTER TABLE artifacts DROP CONSTRAINT ck_artifacts_artifactkind;

ALTER TABLE artifacts ADD CONSTRAINT ck_artifacts_artifactkind CHECK (kind IN ('analysis', 'srs', 'plan', 'review', 'architecture', 'schema', 'api_spec', 'test_report', 'log', 'llm_trace', 'deploy_doc'));

UPDATE alembic_version SET version_num='0004' WHERE alembic_version.version_num = '0003';

-- Running upgrade 0004 -> 0005

CREATE TABLE workspaces (
    project_id UUID NOT NULL, 
    task_id UUID, 
    key VARCHAR(64) NOT NULL, 
    repo_full_name VARCHAR(200) NOT NULL, 
    branch VARCHAR(255) NOT NULL, 
    base_branch VARCHAR(255) NOT NULL, 
    head_sha VARCHAR(40), 
    status VARCHAR(32) NOT NULL, 
    destroyed_at TIMESTAMP WITH TIME ZONE, 
    id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    CONSTRAINT pk_workspaces PRIMARY KEY (id), 
    CONSTRAINT fk_workspaces_project_id_projects FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE, 
    CONSTRAINT fk_workspaces_task_id_tasks FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE SET NULL, 
    CONSTRAINT uq_workspaces_key UNIQUE (key), 
    CONSTRAINT ck_workspaces_workspacestatus CHECK (status IN ('active', 'destroyed'))
);

CREATE INDEX ix_workspaces_project_task ON workspaces (project_id, task_id);

ALTER TABLE tool_invocations ADD COLUMN workspace_key VARCHAR(64);

ALTER TABLE tool_invocations ADD COLUMN agent VARCHAR(120);

ALTER TABLE tool_invocations ADD COLUMN reason TEXT;

ALTER TABLE tool_invocations ADD COLUMN result_summary TEXT;

ALTER TABLE tool_invocations ADD COLUMN error TEXT;

ALTER TABLE tool_invocations ADD COLUMN finished_at TIMESTAMP WITH TIME ZONE;

CREATE INDEX ix_tool_invocations_workspace ON tool_invocations (workspace_key);

ALTER TABLE pull_requests ADD COLUMN url TEXT;

ALTER TABLE pull_requests ADD COLUMN title VARCHAR(255);

ALTER TABLE pull_requests ADD COLUMN base_branch VARCHAR(255);

ALTER TABLE pull_requests ADD COLUMN ci_checked_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE github_repositories DROP CONSTRAINT uq_github_repositories_github_repo_id;

CREATE INDEX ix_github_repositories_repo_id ON github_repositories (github_repo_id);

UPDATE alembic_version SET version_num='0005' WHERE alembic_version.version_num = '0004';

-- Running upgrade 0005 -> 0006

ALTER TABLE users ADD COLUMN oidc_subject VARCHAR(512);

CREATE UNIQUE INDEX uq_users_oidc_subject ON users (oidc_subject) WHERE oidc_subject IS NOT NULL;

UPDATE alembic_version SET version_num='0006' WHERE alembic_version.version_num = '0005';

-- Running upgrade 0006 -> 0007

DELETE FROM webhook_events WHERE source = 'openproject';

DELETE FROM external_sync_log WHERE system = 'openproject';

ALTER TABLE webhook_events DROP CONSTRAINT ck_webhook_events_webhooksource;

ALTER TABLE webhook_events ADD CONSTRAINT ck_webhook_events_webhooksource CHECK (source IN ('github', 'jira'));

ALTER TABLE external_sync_log DROP CONSTRAINT ck_external_sync_log_externalsystem;

ALTER TABLE external_sync_log ADD CONSTRAINT ck_external_sync_log_externalsystem CHECK (system IN ('jira', 'github'));

DROP INDEX uq_projects_openproject_id;

ALTER TABLE projects DROP COLUMN openproject_id;

ALTER TABLE projects DROP COLUMN openproject_sync_dirty;

ALTER TABLE projects DROP COLUMN openproject_synced_at;

ALTER TABLE projects DROP COLUMN openproject_reconciled_at;

ALTER TABLE projects DROP COLUMN openproject_sync_error;

ALTER TABLE projects ADD COLUMN jira_label VARCHAR(255);

ALTER TABLE projects ADD COLUMN jira_sync_dirty BOOLEAN DEFAULT (true) NOT NULL;

ALTER TABLE projects ADD COLUMN jira_synced_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE projects ADD COLUMN jira_reconciled_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE projects ADD COLUMN jira_sync_error TEXT;

CREATE UNIQUE INDEX uq_projects_jira_label ON projects (jira_label) WHERE jira_label IS NOT NULL;

DROP INDEX ix_tasks_sync_dirty;

DROP INDEX uq_tasks_openproject_id;

ALTER TABLE tasks DROP COLUMN openproject_id;

ALTER TABLE tasks DROP COLUMN openproject_lock_version;

ALTER TABLE tasks DROP COLUMN openproject_sync_dirty;

ALTER TABLE tasks DROP COLUMN openproject_sync_error;

ALTER TABLE tasks ADD COLUMN jira_issue_id BIGINT;

ALTER TABLE tasks ADD COLUMN jira_issue_key VARCHAR(64);

ALTER TABLE tasks ADD COLUMN jira_sync_dirty BOOLEAN DEFAULT (true) NOT NULL;

ALTER TABLE tasks ADD COLUMN jira_sync_error TEXT;

CREATE INDEX ix_tasks_sync_dirty ON tasks (project_id) WHERE jira_sync_dirty;

CREATE UNIQUE INDEX uq_tasks_jira_issue_id ON tasks (jira_issue_id) WHERE jira_issue_id IS NOT NULL;

ALTER TABLE task_dependencies DROP COLUMN openproject_relation_id;

ALTER TABLE task_dependencies DROP COLUMN openproject_sync_error;

ALTER TABLE task_dependencies ADD COLUMN jira_link_id BIGINT;

ALTER TABLE task_dependencies ADD COLUMN jira_sync_error TEXT;

UPDATE projects SET jira_sync_dirty = false;

UPDATE tasks SET jira_sync_dirty = false;

UPDATE alembic_version SET version_num='0007' WHERE alembic_version.version_num = '0006';

COMMIT;

