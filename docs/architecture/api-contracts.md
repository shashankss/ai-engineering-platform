# API and Event Contracts

Status: **Partially implemented (Phase 1)**: health, auth, projects (create/list/get/timeline), analytics overview and the SSE stream. The live OpenAPI spec is served at `/api/v1/openapi.json`.

Phase 2 additions: `GET/POST /projects/{id}/tasks` (the GET returns `{tasks, dependencies, jira_browse_url}`), `GET/PATCH /tasks/{id}` (`If-Match: <version>` → 412), `POST /tasks/{id}/dependencies` (400 on cycles, 409 on duplicates), `POST /projects/{id}/jira/sync` (re-marks items for push and clears permanent errors), `POST /webhooks/jira` (`X-Hub-Signature: sha256=` HMAC → 401, duplicate `X-Atlassian-Webhook-Identifier` → 200, otherwise 202). `GET /projects/{id}` includes `jira: {enabled, label, url, synced_at, sync_pending, error}`. (Jira replaced OpenProject on 2026-12-19.)

Phase 3 additions: `GET /projects/{id}/workflow` (latest run: status, current_node, pending_interrupt, outcome, error), `POST /projects/{id}/workflow/retry` (failed → queued, continues from the checkpoint; 409 otherwise; starts a run if none), `GET /approvals?status=&type=&project_id=`, `GET /approvals/{id}`, `POST /approvals/{id}/decision` (`approve|request_changes|reject`; human approvers only; `request_changes` needs a comment; 409 if already decided or the workflow is not waiting), `GET /agents`, `GET /executions?project_id=&agent=&status=`, `GET /executions/{id}` (LLM calls, A2A task + message summaries), `GET /projects/{id}/artifacts?kind=`, `GET /artifacts/{id}`, `GET /artifacts/{id}/content`. `POST /projects` queues the lifecycle workflow and returns `X-Workflow-Run-Id` / `X-Workflow-Status-Url`. New events: `plan.applied`. A2A skill payloads: `contracts/aiep_contracts/skills.py`.

Phase 4 additions: `POST /internal/a2a/callbacks/{a2a_task_id}` (A2A push notification; header `X-A2A-Notification-Token`; body = A2A Task; 202 recorded / 200 duplicate / 401 bad token / 404 unknown / 400 not a Task or wrong task id; **not routed by Traefik**). `GET /agents` adds `circuit` (`closed|open|half_open`). `GET /executions/{id}` adds `artifacts`. Workflow `pending_interrupt` can be `{kind: "a2a", a2a_task_id, skill, node}`. Approval type `architecture` context: `architecture_artifact_id`, `schema_artifact_id`, `api_artifact_id`, `review_artifact_id`, `supervisor_verdict`, `findings`, `revision`, `revisions_left`. Artifact kinds add `review`. Engineering/review payloads: `contracts/aiep_contracts/engineering.py`.

Phase 1 notes:
- `POST /auth/login` returns `{access_token, token_type, expires_in}`, and `GET /auth/me` returns the current user.
- Money fields (`budget_usd`, `spent_usd`) are serialised as 2-decimal strings.
- The SSE stream also takes `?since=<stream id>` (as well as `Last-Event-ID`) so clients can resume.
- Browsers can't send `Authorization` with `EventSource`, so the UI reads the stream with `fetch`.

## 1. Conventions
- Base path `/api/v1`. JSON bodies use `snake_case`. Timestamps are ISO-8601 UTC.
- Auth: `Authorization: Bearer <JWT>` (session JWT for users, service JWT for agents/worker). OIDC is optional in Phase 7.
- Pagination is cursor-based: `?limit=50&cursor=…` → `{ "items": [...], "next_cursor": "…" | null }`.
- Errors use RFC 9457 problem+json: `{type, title, status, detail, instance, errors?[]}`.
- Mutations accept an `Idempotency-Key` header (stored 24 h). Updates use `If-Match: <version>` → 412 on conflict.
- Long-running actions return `202 Accepted` with `{ "workflow_run_id": …, "status_url": … }`.

## 2. REST resources

### Projects and requirements
| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/projects` | member | `{name, requirement_text, repo?: {mode: "create"\|"existing", full_name?}, budget_usd?}` → 202, starts the lifecycle workflow |
| GET | `/projects` | viewer | filters: `status, health, owner` |
| GET | `/projects/{id}` | viewer | Includes summary counts (tasks by status, pending approvals, spend) |
| POST | `/projects/{id}/pause` · `/resume` · `/cancel` | member (owner) / admin | |
| GET | `/projects/{id}/requirements` | viewer | Revisions |
| POST | `/projects/{id}/requirements` | member | New revision → re-plan (needs approval if past architecture) |
| GET | `/projects/{id}/timeline` | viewer | Audit events for the project, paginated |

### Tasks (mirror of Jira)
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/projects/{id}/tasks` | viewer | `?kind=&status=&tree=true` |
| GET | `/tasks/{id}` | viewer | Includes dependencies, executions, PRs, test runs |
| PATCH | `/tasks/{id}` | member | Limited fields (priority, status → `blocked`/`cancelled`). Written through to Jira |

### Agents and executions
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/agents` | viewer | Registry + live status + circuit breaker state |
| GET | `/agents/{name}` | viewer | Card, model, recent executions |
| PATCH | `/agents/{name}` | admin | `enabled`, `default_model` |
| GET | `/executions` | viewer | `?project_id=&agent=&status=&from=&to=` |
| GET | `/executions/{id}` | viewer | LLM calls, tool invocations, A2A messages, artifacts |
| POST | `/executions/{id}/retry` | member | Only for `failed` |
| POST | `/executions/{id}/cancel` | member | |

### Development workspace
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/projects/{id}/repository` | viewer | Repo, branches |
| GET | `/projects/{id}/pull-requests` | viewer | With CI status |
| GET | `/projects/{id}/test-runs` | viewer | |
| GET | `/artifacts/{id}` | viewer | Metadata + short-lived pre-signed download URL |

### Approvals (human-only decisions)
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/approvals` | viewer | `?status=pending&type=` |
| GET | `/approvals/{id}` | viewer | Context: artifacts, diffs, PR links, Supervisor assessment |
| POST | `/approvals/{id}/decision` | **approver, user tokens only** | `{decision: "approve"\|"reject"\|"request_changes", comment}`. 403 for service tokens and for the requester themselves. Resumes the workflow |

### Analytics
| Method | Path | Role | Notes |
|---|---|---|---|
| GET | `/analytics/overview` | viewer | Project counts, health, approvals pending, blocked tasks |
| GET | `/analytics/usage` | viewer | Tokens/cost by model/agent/project over time |
| GET | `/analytics/delivery` | viewer | Task throughput, cycle time, rework rate, defect trend |

### Integrations, webhooks and internal
| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/webhooks/github` | HMAC | 202 / 200 duplicate / 401 bad signature |
| POST | `/webhooks/jira` | HMAC | same |
| POST | `/internal/a2a/callbacks/{a2a_task_id}` | per-task token | A2A push notifications |
| GET | `/health/live`, `/health/ready` | none | Readiness checks DB + Redis |
| GET | `/metrics` | internal network | Prometheus |

### Live updates
`GET /api/v1/events/stream?project_id=` is **Server-Sent Events**. Each SSE `data:` is an event envelope (§4), filtered by the caller's permissions. `Last-Event-ID` resumes from the Redis Stream position. We pick SSE over WebSockets because traffic is one-way and it works through proxies more easily.

## 3. Core schemas (Pydantic, abbreviated)

```python
class ProjectCreate(BaseModel):
    name: constr(min_length=3, max_length=120)
    requirement_text: constr(min_length=20, max_length=50_000)
    repo: RepoSpec | None = None
    budget_usd: condecimal(gt=0) | None = None

class SRS(BaseModel):                       # Supervisor structured output
    title: str
    summary: str
    functional_requirements: list[Requirement]      # id, statement, priority (MoSCoW)
    non_functional_requirements: list[Requirement]
    acceptance_criteria: list[AcceptanceCriterion]  # id, given, when, then, req_ids
    assumptions: list[str]
    open_questions: list[str]

class WorkPlan(BaseModel):                  # Supervisor structured output
    epics: list[PlanItem]                   # each: ref, title, description, children[], depends_on[refs], skill, estimate
    
class DelegationRequest(BaseModel):         # A2A DataPart payload, per skill
    project_id: UUID
    task_ref: UUID | None
    skill: str
    inputs: dict
    constraints: dict                      # e.g. repo, branch_prefix, max_files, budget
    artifact_refs: list[ArtifactRef]

class ReviewVerdict(BaseModel):
    verdict: Literal["accept", "revise", "reject"]
    findings: list[Finding]                # severity, location, description, suggestion
    criteria_coverage: dict[str, Literal["met", "partial", "unmet"]]
```

## 4. Internal event envelope

Published to the Redis Stream `events` (and stored in `audit_events`):

```json
{
  "event_id": "0190f0d2-…",
  "event_type": "task.status_changed",
  "version": 1,
  "occurred_at": "2026-12-18T10:00:00Z",
  "actor": {"type": "agent", "id": "claude-engineering-agent"},
  "project_id": "…",
  "entity": {"type": "task", "id": "…"},
  "trace_id": "…",
  "data": {"from": "in_progress", "to": "in_review", "jira_key": "AIEP-12"}
}
```

### Event catalogue (v1)
- `project.created|status_changed|health_changed|completed|cancelled`
- `requirement.submitted|analysed|approved`
- `task.created|updated|status_changed|assigned`, `task.rework_created`
- `workflow.started|node_entered|interrupted|resumed|completed|failed`
- `agent.execution.queued|started|progress|succeeded|failed|retrying|cancelled`
- `agent.llm_call.completed` (tokens, cost), `agent.tool.invoked|denied`
- `a2a.task.submitted|state_changed|artifact_received`
- `artifact.created`
- `approval.requested|decided|expired`
- `github.branch_created|pr_opened|pr_updated|pr_merged|ci_completed`
- `testrun.started|completed`
- `jira.sync_succeeded|sync_failed|drift_detected`
- `webhook.received|rejected|processed`
- `budget.threshold_reached|exceeded`

Rules: the `data` schema for each `event_type@version` lives in `backend/app/events/schemas.py`. Consumers ignore unknown types. Breaking changes bump `version`.

## 5. Background job contracts (arq on Redis)

| Job | Args | Idempotency |
|---|---|---|
| `run_workflow_step` | `thread_id, resume_payload?` | LangGraph checkpoint + Redis lock per thread |
| `process_webhook` | `webhook_event_id` | `webhook_events.status` transition |
| `jira_sync` | `audit_event_id` | `external_sync_log.idempotency_key` |
| `relay_outbox` | — (periodic) | `audit_events.published` |
| `reconcile` | `scope` (a2a\|github\|jira) (periodic) | read-compare-repair |
| `workspace_teardown` | `workspace_id` | no-op if already gone |

## 6. A2A surface (per agent)
- `GET /.well-known/agent-card.json`
- `POST /a2a` with JSON-RPC methods `message/send`, `message/stream` (SSE), `tasks/get`, `tasks/cancel`, `tasks/pushNotificationConfig/set`, `tasks/resubscribe`
- Push target: `POST {platform}/api/v1/internal/a2a/callbacks/{a2a_task_id}`

## Phase 5 additions (as implemented)
| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/projects/{id}/development` | viewer | Repository, PRs (CI status, test runs), workspaces, sandbox test runs, whether GitHub/tools are configured |
| GET / PUT / DELETE | `/projects/{id}/repository` | viewer / member / member | PUT `{full_name, default_branch?}` is validated on GitHub (exists, token can push); wakes a run waiting for a repository |
| POST | `/webhooks/github` | HMAC (`X-Hub-Signature-256`) | 202 accepted / 200 duplicate (`X-GitHub-Delivery`) / 401 bad signature / 503 secret not set |
| POST | `/internal/tool-invocations` | `TOOL_AUDIT_TOKEN` (internal network only) | MCP gateway, before each tool call: execution, workspace, server, tool, args digest + redacted args, decision, reason |
| PATCH | `/internal/tool-invocations/{id}` | same | After the call: exit code, duration, result summary, error (first completion wins) |
| GET | `/executions/{id}` | viewer | now includes `tool_invocations` |

New events: `github.repository_linked|repository_unlinked`, `workspace.created|destroyed`; used: `github.pr_opened|pr_updated|pr_merged|ci_completed`, `testrun.completed`, `agent.tool.invoked|denied`.
New workflow interrupt kinds: `repository` (waiting for a link) and `ci` (`pull_request_id`, `number`).
New skills (Engineering Agent): `code.implement`, `tests.write` (input `DevInput` with `tools: ToolAccess`), `pr.submit` (`PrInput` → `PrOutput`); see `contracts/aiep_contracts/development.py`.

## Phase 6 additions (as implemented)
| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/pull-requests?state=` | viewer | Agent PRs across projects (project, task, CI, test runs) |
| GET | `/analytics/costs?days=` | viewer | LLM calls, tokens and cost by model, agent, project and day |
| GET | `/analytics/delivery?project_id=` | viewer | Tasks by status, rework bugs, PRs, CI pass rate and first-time pass rate, approval latency, tool calls |
| GET | `/metrics` | internal network only | Prometheus text format |
| POST | `/approvals/{id}/decision` | approver; **admin** for `security` and `deployment` | 403 names the required role; an expired approval answers 409 |

Approval types used by the workflow: `srs`, `architecture`, `code_review`, `security`, `intervention`, `release`, `deployment`. Context keys per type are shown by the Approval Center (PR number/url/head SHA/CI/review artifact; escalation `reason`; `deliverable_artifact_id`).
New skills: Engineering `code.fix` (DevInput with `feedback`), Supervisor `code.review` (`CodeReviewInput` → `CodeReview`) and `deliverable.validate` (`DeliverableInput` → `DeliverableReport`); see `contracts/aiep_contracts/quality.py`.
New events: `task.qa_completed`, `github.pr_merge_failed`, `release.prepared`; used: `task.rework_created`, `approval.expired`, `project.completed`, `github.pr_merged`.
