# Data Model — Initial ERD

Status: **Implemented (Phase 1)**: `backend/app/persistence/models.py`, migration `backend/alembic/versions/20261218_0001_initial_schema.py`.

## Conventions
- PKs are `uuid` (v7, time-ordered). Timestamps are `timestamptz` (`created_at`, `updated_at`).
- Enums are Postgres `text` + `CHECK` constraints (easier migrations than native enums).
- External IDs are kept in dedicated columns (`openproject_id`, `github_*`) with partial unique indexes.
- Large content is **never** stored inline. `artifacts` holds object-store URIs. Code lives in GitHub.
- `audit_events` is append-only: a DB role without UPDATE/DELETE, plus a trigger that rejects changes.
- Mutable rows have optimistic concurrency via `version int`.

## ERD

```mermaid
erDiagram
  users ||--o{ projects : owns
  users ||--o{ approvals : decides
  projects ||--o{ requirements : has
  projects ||--o{ tasks : has
  projects ||--o{ agent_executions : runs
  projects ||--o{ artifacts : produces
  projects ||--o| github_repositories : uses
  projects ||--o{ approvals : requires
  projects ||--o{ workflow_runs : drives
  tasks ||--o{ tasks : "parent of"
  tasks ||--o{ task_dependencies : "blocked by"
  tasks ||--o{ agent_executions : "worked by"
  tasks ||--o{ pull_requests : "implemented in"
  agent_definitions ||--o{ agent_executions : performs
  agent_executions ||--o{ llm_calls : makes
  agent_executions ||--o{ tool_invocations : invokes
  agent_executions ||--o| a2a_tasks : "realised as"
  a2a_tasks ||--o{ a2a_messages : exchanges
  a2a_tasks ||--o{ artifacts : returns
  github_repositories ||--o{ pull_requests : has
  pull_requests ||--o{ test_runs : "checked by"
  tasks ||--o{ test_runs : "validated by"
  workflow_runs ||--o{ approvals : pauses_for
  webhook_events }o--|| projects : "relates to (nullable)"

  users {
    uuid id PK
    text email UK
    text display_name
    text role "admin|approver|member|viewer"
    text password_hash "nullable if OIDC"
    timestamptz created_at
  }
  projects {
    uuid id PK
    text slug UK
    text name
    text status "draft|planning|architecture|development|qa|release|completed|cancelled|blocked"
    text health "green|amber|red"
    uuid owner_id FK
    int openproject_id UK "nullable"
    numeric budget_usd
    numeric spent_usd
    int version
  }
  requirements {
    uuid id PK
    uuid project_id FK
    int revision
    text raw_text
    uuid srs_artifact_id FK "nullable"
    jsonb acceptance_criteria
    text status "submitted|analysed|approved|superseded"
  }
  tasks {
    uuid id PK
    uuid project_id FK
    uuid parent_id FK "nullable"
    text kind "epic|story|task|bug|rework"
    text title
    text status "new|ready|in_progress|in_review|blocked|done|cancelled"
    text priority "low|normal|high|critical"
    text assigned_agent "nullable (skill/agent name)"
    int openproject_id UK "nullable"
    int openproject_lock_version
    timestamptz synced_at
    int version
  }
  task_dependencies {
    uuid task_id PK,FK
    uuid depends_on_task_id PK,FK
    text relation "blocks|follows"
    int openproject_relation_id
  }
  agent_definitions {
    uuid id PK
    text name UK
    text role "supervisor|engineering|qa|security|devops|docs"
    text card_url
    jsonb card "full Agent Card"
    text card_sha256
    text default_model
    bool enabled
    timestamptz last_seen_at
  }
  agent_executions {
    uuid id PK
    uuid project_id FK
    uuid task_id FK "nullable"
    uuid agent_id FK
    text skill
    text workflow_node
    text status "queued|running|waiting|succeeded|failed|cancelled"
    int attempt
    text model
    int prompt_tokens
    int completion_tokens
    numeric cost_usd
    timestamptz started_at
    timestamptz finished_at
    text error_class
    text error_message
    uuid parent_execution_id "nullable"
  }
  llm_calls {
    uuid id PK
    uuid execution_id FK
    text model
    text provider
    text generation_id
    int prompt_tokens
    int completion_tokens
    numeric cost_usd
    int latency_ms
    text status
    uuid trace_artifact_id "nullable"
  }
  tool_invocations {
    uuid id PK
    uuid execution_id FK
    text server "fs|terminal|github"
    text tool
    text args_digest
    jsonb args_redacted
    text decision "allowed|denied"
    int exit_code
    int duration_ms
    uuid output_artifact_id "nullable"
  }
  a2a_tasks {
    uuid id PK
    uuid execution_id FK
    text remote_task_id UK
    text context_id
    text agent_url
    text state "submitted|working|input_required|completed|failed|canceled|rejected"
    text callback_token_hash
    timestamptz last_event_at
  }
  a2a_messages {
    uuid id PK
    uuid a2a_task_id FK
    text message_id UK
    text direction "outbound|inbound"
    text role "user|agent"
    jsonb parts_summary "small parts inline; large parts as artifact refs"
    timestamptz created_at
  }
  artifacts {
    uuid id PK
    uuid project_id FK
    uuid a2a_task_id FK "nullable"
    text kind "srs|architecture|schema|api_spec|test_report|log|llm_trace|deploy_doc"
    text name
    int version
    text uri
    text sha256
    bigint size_bytes
    text content_type
  }
  github_repositories {
    uuid id PK
    uuid project_id FK
    bigint github_repo_id UK
    text full_name
    bigint installation_id
    text default_branch
  }
  pull_requests {
    uuid id PK
    uuid repository_id FK
    uuid task_id FK
    int number
    bigint github_pr_id UK
    text head_branch
    text head_sha
    text state "open|closed|merged"
    text ci_status "pending|success|failure|neutral"
  }
  test_runs {
    uuid id PK
    uuid task_id FK
    uuid pull_request_id FK "nullable"
    text source "ci|sandbox|qa_agent"
    text head_sha
    text status "running|passed|failed|error"
    int total
    int failed
    uuid report_artifact_id "nullable"
    bigint github_check_suite_id
  }
  approvals {
    uuid id PK
    uuid project_id FK
    uuid workflow_run_id FK
    text type "srs|architecture|code_review|security|release|deployment|intervention"
    text status "pending|approved|rejected|expired|cancelled"
    text requested_by "agent or user ref"
    uuid decided_by FK "nullable"
    text decision_comment
    jsonb context "artifact refs, PR refs, summary"
    timestamptz due_at
    timestamptz decided_at
  }
  workflow_runs {
    uuid id PK
    uuid project_id FK
    text graph_name
    text thread_id UK "LangGraph thread"
    text status "running|interrupted|completed|failed|cancelled"
    text current_node
    jsonb pending_interrupt
  }
  audit_events {
    bigint id PK "identity"
    uuid event_id UK
    timestamptz occurred_at
    text actor_type "user|agent|system|webhook"
    text actor_id
    text event_type
    text entity_type
    uuid entity_id
    uuid project_id
    jsonb payload
    text trace_id
    bool published "outbox flag"
  }
  webhook_events {
    uuid id PK
    text source "github|openproject"
    text delivery_id
    text event_type
    bool signature_valid
    jsonb payload
    text status "received|processing|processed|failed|ignored"
    int attempts
    uuid project_id "nullable"
    timestamptz received_at
  }
  external_sync_log {
    uuid id PK
    text system "openproject|github"
    text idempotency_key UK
    text operation
    text external_id
    text status
    timestamptz created_at
  }
```

LangGraph checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) are created by `langgraph-checkpoint-postgres`'s `setup()` in a separate schema `lg`. They are not managed by Alembic. `workflow_runs.thread_id` links to them.

## Indexes (initial)

| Table | Index | Purpose |
|---|---|---|
| projects | `(status)`, `(owner_id)` | Portfolio filters |
| tasks | `(project_id, status)`, `(parent_id)`, unique partial `(openproject_id) WHERE openproject_id IS NOT NULL` | Workspace, sync |
| task_dependencies | `(depends_on_task_id)` | "What does finishing X unblock" |
| agent_executions | `(project_id, started_at)`, `(agent_id, status)`, `(task_id)`, partial `(status) WHERE status IN ('queued','running','waiting')` | Control center, history |
| llm_calls | `(execution_id)`, `(model, created_at)` | Cost analytics |
| tool_invocations | `(execution_id)` | History drill-down |
| a2a_tasks | unique `(remote_task_id)`, `(state, last_event_at)` | Callbacks, reconciler |
| artifacts | `(project_id, kind, version)` | Latest artifact by kind |
| pull_requests | unique `(repository_id, number)`, `(head_sha)` | Webhook routing |
| test_runs | `(task_id, created_at)`, `(head_sha)` | QA gate |
| approvals | partial `(project_id) WHERE status='pending'`, `(type, status)` | Approval center |
| audit_events | `(project_id, occurred_at)`, `(entity_type, entity_id)`, partial `(id) WHERE NOT published` | Timeline, outbox relay |
| webhook_events | unique `(source, delivery_id)`, `(status, received_at)` | Idempotency, retries |
| idempotency_keys | PK `(key, principal)` | `Idempotency-Key` replay for mutating API calls |

Indexes are plain ascending B-tree indexes. PostgreSQL scans them backwards for `ORDER BY ... DESC`, so separate DESC indexes are not needed, and plain indexes keep `alembic check` reliable.
The generated DDL is in `schema-postgres.sql`. Regenerate it with `alembic upgrade head --sql`.

## Retention
- `audit_events`: kept indefinitely (monthly partitions from Phase 7).
- `webhook_events.payload`: nulled after 30 days for processed events. The metadata row is kept.
- `llm_trace` artifacts: 90 days by default (`LLM_TRACE_RETENTION_DAYS`).
