# Integration Design

Status: **Proposed (Phase 0)**.

Every integration sits behind an internal **port** (a Python `Protocol`) with one or more **adapters**.
Domain and workflow code depend only on ports. Unit tests use fakes. Integration tests use real services when credentials are present (`pytest -m integration`), and are skipped otherwise.

```
backend/app/integrations/
  llm/        port: LLMGateway          adapter: OpenRouterGateway
  jira/       port: IssueTracker        adapter: JiraClient
  github/     port: SourceControl       adapter: GitHubAppClient
  a2a/        port: AgentClient         adapter: A2AHttpClient
  tools/      port: ToolGateway         adapter: MCPToolGateway
  storage/    port: ArtifactStore       adapter: S3ArtifactStore (MinIO)
```

---

## 1. OpenRouter (LLM gateway)

- **Endpoint:** `https://openrouter.ai/api/v1/chat/completions` (OpenAI-compatible). Auth: `Authorization: Bearer $OPENROUTER_API_KEY`. Optional `HTTP-Referer` / `X-Title` headers set to a generic app name.
- **Model selection (env, per role):**
  - `SUPERVISOR_MODEL` (OpenAI family, e.g. `openai/<model>`). **The exact ID needs confirmation.**
  - `ENGINEERING_MODEL` (Anthropic family, e.g. `anthropic/claude-opus-5-5` or `anthropic/claude-sonnet-5-5`). **The exact OpenRouter slug needs confirmation.**
  - `*_FALLBACK_MODELS`: comma-separated list, passed as OpenRouter `models` for provider fallback.
- **Interface:**
  ```python
  class LLMGateway(Protocol):
      async def complete(self, req: LLMRequest) -> LLMResponse: ...
      def stream(self, req: LLMRequest) -> AsyncIterator[LLMChunk]: ...
  # LLMRequest: model, messages, tools?, tool_choice?, response_format? (json_schema), temperature, max_tokens, metadata{project_id, execution_id}
  # LLMResponse: content, tool_calls[], usage{prompt_tokens, completion_tokens, cost_usd?}, model, provider, generation_id, latency_ms
  ```
- **Structured output:** SRS, plans and reviews use `response_format: json_schema`, generated from Pydantic models. A parse failure gets one repair retry, then an error.
- **Usage and cost:** read `usage` from the response (request `usage: {include: true}`). If cost is missing, look it up asynchronously via `GET /api/v1/generation?id=…`. Persist to `llm_calls` (child of `agent_executions`).
- **Retries:** 429/408/5xx/network get exponential backoff (base 1s, ×2, jitter, max 5, honour `Retry-After`). 400/401/402/403 are not retried and get a typed error (`ProviderAuthError`, `InsufficientCreditsError`, …).
- **Budget guard:** before each call, check `projects.budget_usd` against accumulated cost. If exceeded, raise `BudgetExceeded`, which makes the workflow request intervention.
- **Logging:** prompts and completions go to the artifact store (if `LLM_TRACE_CAPTURE=true`), never to logs. Logs carry only IDs, token counts and cost.

## 2. A2A (agent-to-agent)

We implement the A2A protocol (JSON-RPC 2.0 over HTTP, SSE for streaming), using the official `a2a-sdk` Python package where it fits, behind our own `AgentClient` port.

- **Discovery:** each agent serves its Agent Card at `GET /.well-known/agent-card.json` (A2A also accepts the older `agent.json` path). On startup and every 5 min, the worker loads the cards of the agents listed in `AGENT_REGISTRY_URLS` and upserts them into `agent_definitions` (name, version, url, skills, capabilities, card hash).
- **Example card (Engineering):**
  ```json
  {
    "name": "claude-engineering-agent",
    "description": "Designs architecture, writes code and tests, opens PRs.",
    "url": "http://engineering-agent:8080/a2a",
    "version": "0.1.0",
    "protocolVersion": "0.3.0",
    "capabilities": {"streaming": true, "pushNotifications": true},
    "defaultInputModes": ["text/plain", "application/json"],
    "defaultOutputModes": ["text/markdown", "application/json"],
    "skills": [
      {"id": "architecture.design", "name": "Architecture design", "tags": ["design"]},
      {"id": "code.implement", "name": "Implement task", "tags": ["code"]},
      {"id": "code.fix", "name": "Fix defects", "tags": ["code"]},
      {"id": "pr.submit", "name": "Submit pull request", "tags": ["github"]}
    ],
    "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
    "security": [{"bearer": []}]
  }
  ```
- **Methods used:** `message/send` (non-blocking, returns a Task), `message/stream` (SSE status/artifact updates), `tasks/get`, `tasks/cancel`, `tasks/pushNotificationConfig/set`.
- **Task lifecycle mapping:**

  | A2A state | Platform `a2a_tasks.state` | Workflow reaction |
  |---|---|---|
  | `submitted` / `working` | same | wait |
  | `input-required` | `input_required` | route to Supervisor or to a human approval |
  | `completed` | `completed` | resume graph with artifacts |
  | `failed` / `rejected` | same | retry policy → else intervention |
  | `canceled` | `canceled` | stop |

- **Async completion:** the agent pushes to `POST /api/v1/internal/a2a/callbacks/{a2a_task_id}`. Each task has its own bearer token, which is verified. The reconciler also polls `tasks/get` for tasks that go quiet, in case a callback is lost.
- **Message content:** the orchestrator sends `DataPart` (a JSON object validated by a per-skill Pydantic schema: `{project_id, task_ref, inputs, constraints, artifact_refs[]}`) plus a `TextPart` instruction. Agents return `Artifact`s. Large outputs are returned as `FilePart` with a URI in our artifact store, not inline.
- **Auth:** the orchestrator → agent hop uses a service JWT (audience = agent). The agent → platform callback uses the per-task token. mTLS is optional in Phase 7.

## 3. MCP (tool access)

The Engineering Agent is an **MCP client**. Tool servers run in `mcp-gateway`.

| Server | Tools | Scope |
|---|---|---|
| `fs` | `read_file`, `write_file`, `list_dir`, `search`, `apply_patch` | Rooted at `/workspaces/{workspace_id}`. Path traversal and symlinks out are rejected |
| `terminal` | `run_command` (argv, cwd, timeout) | Runs **inside the workspace sandbox container** via the sandbox-runner API. Command allow/deny lists. Output truncated and stored as an artifact |
| `git`/`github` | `git_status`, `git_commit`, `create_branch`, `push`, `open_pull_request`, `get_checks` | Scoped installation token for **one repo**. Branch prefix `ai/{project_slug}/` enforced. No pushes to protected branches. No merge tool |

- **Policy gate:** each call carries `{agent, workspace_id, project_id, execution_id}` metadata. `ToolPolicy` (config in `config/tool-policies.yaml`, overridable per project) decides allow/deny. Every call is written to `tool_invocations` (args hashed or redacted, result summary, duration, exit code).
- **Transport:** streamable HTTP between agent and gateway, authenticated with a per-execution token minted by the worker and bound to one workspace.
- **Workspace lifecycle:** the worker creates the workspace (clones the repo into a volume, starts a sandbox container) → the agent works → it is torn down after the PR or a TTL (default 2 h). Volumes are not shared across projects.

### As implemented (Phase 5)
- **Services:** `mcp-gateway` (`mcp/`, MCP SDK 2.3, streamable HTTP at `/mcp`, admin API `/admin/workspaces`), `sandbox-runner` (`sandbox/`, Docker Engine API, the only holder of the Docker socket) and `egress-proxy` (CONNECT allow-list). The gateway exposes one flat tool set (`fs`, `terminal`, `git`, `github` are audit categories): `read_file`, `write_file`, `delete_file`, `list_dir`, `search`, `run_command`, `git_status`, `git_diff`, `git_commit`, `push`, `open_pull_request`, `get_checks`. No `apply_patch` (full-file writes) and no merge tool.
- **Token:** HMAC-signed claims (`contracts/aiep_contracts/tooltoken.py`) minted by the worker for each agent execution (workspace, repo, branch, branch prefix, base branch, execution id, expiry). Not stored anywhere.
- **Workspace:** the worker calls `POST /admin/workspaces` (idempotent) with a key derived from project + task. The gateway clones into `/workspaces/<key>` with the git dir in `/gitdirs/<key>` (never visible to the sandbox), checks out `ai/<project slug>/<task>` from the base (or continues the already-pushed branch), then the runner starts the container, which mounts only that sub-path. The worker deletes the workspace after CI; the runner's reaper removes containers older than 2 h.
- **Policy:** code defaults + env (see `mcp/aiep_mcp/policy.py`, `config.py`); not a YAML file.
- **Audit:** `POST /api/v1/internal/tool-invocations` before each call (decision + reason), `PATCH …/{id}` after (exit code, duration, content-free summary). Fail closed. Contents are stored as size + hash. Command output is returned to the agent, not stored as an artifact (the summary keeps sizes and exit codes).

## 4. Jira Cloud (replaced OpenProject on 2026-12-19)

- **API:** Jira Cloud REST API v3, base `${JIRA_URL}/rest/api/3`. Auth: basic auth with a bot account's email and a classic API token. The account needs Browse, Create, Edit, Transition and Link issues in one project.
- **Layout:** one Jira project (`JIRA_PROJECT_KEY`) for the whole platform. A platform project is a **label** (`aiep-<slug>`, stored in `projects.jira_label`) on all of its issues. There is nothing to create remotely for a project, and no admin rights are needed.
- **Hierarchy** (`mapping.level_of`):

  | Platform | Jira |
  |---|---|
  | epic | Epic |
  | task with no parent, or a story/task/bug under an epic | standard issue (Story/Task/Bug), whose parent is the Epic |
  | anything under a standard issue or sub-task | Sub-task of the nearest standard ancestor, because Jira sub-tasks cannot nest |

  A type the project lacks (e.g. no Story in a Kanban project) falls back to Task.
- **Operations:**
  - `POST /issue` with labels, parent and an ADF description. Priority is set only when it is on the create screen (`createmeta`).
  - `PUT /issue/{id}` for summary, description, priority, and an Epic parent for standard issues.
  - `GET/POST /issue/{id}/transitions` for status.
  - `POST /issueLink` with type "Blocks". Jira answers 201 with no body, so the link id is read back from `issuelinks`; this also makes the call idempotent.
  - `POST /search/jql` (enhanced search, `nextPageToken` pagination).
- **Status:** changed by workflow transitions only. Each platform status has a preferred Jira name and fallbacks:
  - *ready* → To Do;
  - *in_review* → In Review, else In Progress;
  - *cancelled* → Cancelled, else Done.

  If no candidate is reachable from the current status, the issue keeps its status and a warning is logged; this is not a sync failure. Inbound, a Jira status that is a candidate of the local status is "no change", so READY is not downgraded to NEW by "To Do". Names are configurable (`JIRA_STATUS_MAP`, `JIRA_TYPE_MAP`, `JIRA_PRIORITY_MAP`).
- **Outbound:** row-level outbox.
  - Local changes set `jira_sync_dirty` in the same transaction. The worker pushes every 5 s (`jira_push_job`, under the Redis lock `lock:jira_sync`).
  - Creates write an `external_sync_log` intent row *before* the call and embed `aiep-ref:<task uuid>` in the description. A retry after an unknown outcome scans the project's label for the marker, so a lost response can't produce a duplicate.
  - Jira has no optimistic lock: a pending local change simply overwrites the remote fields.
- **Errors:** retryable errors (5xx/429/network) keep the item dirty. Permanent errors (400 validation, 401/403) are stored on the row, shown in the UI and lower project health. "Sync now" (`POST /projects/{id}/jira/sync`) clears them, and also exports a project created before Jira was configured.
- **Inbound:**
  - *Reconcile, every minute:* JQL `labels = <label> AND updated >= "-Nm"`. Relative minutes avoid the bot user's time zone. The window overlaps by 2 minutes.
  - *Webhooks, optional:* only when Jira can reach the platform over HTTPS. The admin webhook with a secret sends `X-Hub-Signature: sha256=…`, verified with HMAC. Deliveries are deduplicated by `X-Atlassian-Webhook-Identifier`. The payload is only a wake-up: the worker reads the issue from the API.
  - Jira wins (title, status, priority, Epic parent) unless the task has an unpushed local change. Applying an identical state is a no-op, so echoes don't loop.
  - Issues that people create with a project's label are imported.
- **Dependencies:** `A blocks-on B` and `A follows B` both become "B blocks A". Jira has no "follows" type.
- **Setup and checks:** `deploy/jira/README.md`. `deploy/jira/check.py` validates the configured names against the live project (read-only). `deploy/e2e/jira_two_way.py` is the live end-to-end check.

## 5. GitHub

- **Auth:** **GitHub App** recommended. It gives fine-grained per-repo permissions and short-lived installation tokens: `contents:write`, `pull_requests:write`, `checks:read`, `statuses:read`, `metadata:read`, `administration:write` only if repo creation is enabled. A fine-grained PAT fallback is supported for local dev.
- **Operations:** create repo (optional, gated by approval), create branch (`git/refs`), commit (via git in the sandbox, pushed with the installation token), open PR, request reviewers, read check runs, read the combined status.
- **Branch protection:** the platform expects `main` to be protected (required checks + human review). The App has no bypass. **Agents cannot merge.** Merge is a human action, or a platform action that runs only after a recorded `code_review` approval.
- **Webhooks** → `POST /api/v1/webhooks/github`:
  1. Verify `X-Hub-Signature-256` (HMAC-SHA256, constant-time compare). Reject on mismatch → 401.
  2. Insert into `webhook_events` with unique `(source, delivery_id)` from `X-GitHub-Delivery`. On conflict → 200 (duplicate, no-op).
  3. Enqueue `process_webhook(event_id)` → 202. Processing is idempotent and keyed on entity + action + head SHA.
  - Events: `push`, `pull_request`, `pull_request_review`, `check_suite`, `check_run`, `workflow_run`, `installation`.
- **CI results:** `check_suite.completed` / `workflow_run.completed` on a tracked PR head SHA → create a `test_runs` row → resume the waiting workflow node. JUnit artifacts are fetched when available.

### As implemented (Phase 5)
- **Auth:** fine-grained **PAT** on the owner's account, scoped to the test repo `shashankss/aiep-sandbox` (owner decision). The `SourceControl` port keeps a GitHub App adapter possible later. The platform uses the token read-only (repo, PRs, check runs, statuses); the MCP gateway uses it to push and open PRs. Agents never get it.
- **Writes:** commits are made with git in the gateway and pushed over HTTPS (token passed through git's environment config). PRs are opened idempotently (an open PR for the branch is reused). Branch protection on the private test repo is not available on the free plan, so the gateway's policy enforces "never push to protected branches".
- **Webhooks:** `push`, `pull_request`, `check_suite`, `check_run`, `workflow_run`, `status`. CI is re-evaluated through the API for the head SHA (all check runs + statuses), not taken from one payload. A **poller** checks open PRs with pending CI every `CI_POLL_SECONDS` and gives up after `CI_TIMEOUT_MINUTES` (neutral). Both paths apply CI once per head SHA and resume the waiting workflow run.
- **Repos:** a repository may be linked to several projects; branches are separated by `ai/<project slug>/`.

## 6. Artifact storage

- S3 API (MinIO in Compose). Bucket `artifacts`, versioning enabled. Key layout: `projects/{project_id}/{kind}/{artifact_id}/{version}/{filename}`.
- DB row stores `uri, sha256, size_bytes, content_type, version`. Code is **not** stored here. It lives in GitHub, referenced by repo/branch/SHA/path.

## 7. Idempotency and reliability rules (all integrations)

1. Every outbound side effect has a deterministic idempotency key: `{workflow_thread}:{node}:{attempt-independent-step}`.
2. External IDs are recorded **before** the workflow moves on. A replayed node first looks up an existing external ID.
3. Inbound webhooks are persisted before they are acknowledged. Processors are idempotent.
4. Reconcilers (A2A tasks, GitHub checks, Jira) cover lost events.
5. Circuit breaker per integration (open after N consecutive failures). The open state is shown in the Agent Control Center.

## 8. Security controls per integration

| Integration | Credential | Storage | Least privilege |
|---|---|---|---|
| OpenRouter | API key | env / Docker secret | Per-key spend limit configured in OpenRouter |
| Jira Cloud | Bot account API token (classic) | env / secret file | Project permissions only (no Jira admin); one project |
| GitHub | App private key + app ID | Docker secret file | Per-repo installation tokens (1 h TTL), no admin, no bypass |
| GitHub webhooks | Webhook secret | secret | HMAC-SHA256 verification |
| Jira webhooks (optional) | Webhook secret | secret | HMAC-SHA256 verification |
| Agents | Service JWT (per agent) | secret | Cannot call approval decisions or admin endpoints |
| MCP | Per-execution token | minted at runtime, in memory | One workspace, expires with the execution |

- Secrets are redacted in logs by key name patterns and by known secret values (registered at startup).
- User-supplied integration tokens (if multi-tenant later) are encrypted with AES-GCM using `PLATFORM_ENCRYPTION_KEY`.
