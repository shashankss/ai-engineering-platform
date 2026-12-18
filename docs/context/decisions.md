# Decision Log

Architecture and process decisions, including ones made in conversation that the code doesn't show.
Format: date, decision, why. Add new entries at the bottom of each section.

## Made

| Date | Decision | Why |
|---|---|---|
| 2026-12-18 | Agents never call each other. The Supervisor *decides* and the LangGraph orchestrator *dispatches* over A2A | Keeps approval gates and the audit trail complete. An LLM can't bypass approvals |
| 2026-12-18 | Systems of record: OpenProject = tasks/lifecycle, GitHub = code/PRs, PostgreSQL = executions/approvals/audit, MinIO = large artifacts | Required by the brief. Avoids storing code in the DB |
| 2026-12-18 | Transactional outbox (`audit_events`) → Redis Stream `events` → SSE | Every state change is audited and published atomically |
| 2026-12-18 | `audit_events` is append-only, enforced by a PG trigger (only `published` may flip false→true) | Tamper-resistant audit history |
| 2026-12-18 | Enums stored as VARCHAR + CHECK, not native PG enums | Easier migrations |
| 2026-12-18 | Plain (ASC) composite indexes, no DESC indexes | PG scans backwards. DESC expression indexes broke `alembic check` |
| 2026-12-18 | Approval decisions and project creation are **human-only**. Service (agent) tokens get 403 | The brief: "prevent agents from independently authorizing privileged actions" |
| 2026-12-18 | Traefik uses the file provider (no Docker socket mount) | Least privilege |
| 2026-12-18 | UI reads SSE with `fetch` streaming, not `EventSource` | `EventSource` can't send an `Authorization` header |
| 2026-12-18 | Money serialised as 2-dp strings in the API | No float rounding. Stable output |
| 2026-12-18 | Containers use Python 3.12. Local dev works on 3.14 | Library wheel availability |
| 2026-12-18 | Local tests: SQLite + fakeredis. Real PostgreSQL tests behind `TEST_POSTGRES_URL` and run in CI | No Docker/PG on the office machine. Auto mode blocked downloading PG binaries |
| 2026-12-18 | Git workflow: one branch per phase (`phase-N/<name>`), PR into `main` | Reviewable milestones |
| 2026-12-18 | Commit author: `shashankss.sonawane <shashankss@users.noreply.github.com>` (repo-local config) | Public repo: keep the personal email out of history |

| 2026-12-18 | **OpenProject is bundled** in our Compose stack (openproject/openproject:15 all-in-one, :8081) | Owner's decision |
| 2026-12-18 | Phase 2 branched from `phase-1/foundation` (not yet merged) | Keeps PRs stacked and reviewable |
| 2026-12-18 | Sync uses a row-level outbox (`openproject_sync_dirty`) and worker polling instead of enqueueing from the API | No queue client in the API; crash-safe; simple to reason about |
| 2026-12-18 | Conflict policy: a pending local change wins on push (retried with fresh lockVersion); otherwise OpenProject wins inbound | Matches "OpenProject is authoritative" without losing in-flight user edits |
| 2026-12-18 | Work packages created by people in OpenProject are imported as platform tasks | True two-way sync |
| 2026-12-18 | Duplicate-safe creates: intent row in `external_sync_log` + `aiep-ref:<uuid>` marker in the description | OpenProject has no idempotency keys |
| 2026-12-18 | OpenProject setup is scripted (`deploy/openproject/bootstrap.sh`, via `rails runner`), not manual | Repeatable on every machine. The token goes straight into `.env` and is never printed |
| 2026-12-18 | OpenProject `journal_aggregation_time_minutes=0` in our bundled instance | Otherwise webhooks are delayed ~5 min |
| 2026-12-18 | User-facing `version` (If-Match) is bumped explicitly on content changes only. No ORM `version_id_col` | Background sync/health writes caused spurious 412s and StaleDataError |
| 2026-12-18 | OpenProject push and reconcile run under a Redis lock (`lock:openproject_sync`) | arq `unique` doesn't stop a long run overlapping the next tick, and overlapping runs duplicated work packages |
| 2026-12-18 | Platform forbids dependencies between a task and its ancestor/descendant | OpenProject rejects them as circular |
| 2026-12-18 | Platform runs on `HTTP_PORT=8080` on the office machine | Port 80 is held by a Windows system process |
| 2026-12-18 | MinIO moved to the optional `artifacts` profile. S3-compatible store choice deferred to Phase 3 | `minio/minio` image is no longer pullable |
| 2026-12-18 | **Free OpenRouter models only** (owner: "use free models"). Supervisor `z-ai/glm-5.3:free` → fallbacks `google/gemma-4-31b-it:free`, `openrouter/free`. Engineering `nvidia/nemotron-3-ultra-550b-a55b:free` → `z-ai/glm-5.3:free`, `openrouter/free`. The gateway refuses paid slugs unless `LLM_ALLOW_PAID=true` | Owner's choice. OpenRouter has **no free OpenAI or Anthropic models** (checked the live catalogue: 17 free models), so the brief's "OpenAI Supervisor / Claude engineer" becomes "best free substitute", switchable by env |
| 2026-12-18 | Picks: GLM 5.3 for the Supervisor (tools + structured output, 1M context). Nemotron 3 Ultra for engineering (largest free tool-calling model). Versioned slugs, not `~…-latest` aliases | Reproducible behaviour. Supervisor output must be JSON-schema validated |
| 2026-12-18 | Structured output = `response_format` json_schema + local Pydantic validation + one repair round trip | Free models follow schemas loosely |
| 2026-12-18 | **Shared `contracts/` package** (`aiep-contracts`, pure Pydantic): A2A v0.3 subset, `SkillRequest`/`SkillResult`/`LLMUsage`, SRS/WorkPlan schemas. Backend and agents both depend on it | "Agents never import backend internals", without duplicating wire schemas |
| 2026-12-18 | **Agents live in `agents/` (`aiep_agents`)**; the OpenRouter gateway moved there from the backend. Agents report per-call usage in their A2A result (also on failure); the platform records it in `llm_calls` | Agents call LLMs, the worker doesn't. Cost accounting stays in one place (platform DB) |
| 2026-12-18 | Own minimal A2A JSON-RPC implementation (card, `message/send` blocking/non-blocking, `tasks/get`, `tasks/cancel`), not the `a2a-sdk` yet | Small surface, no SDK churn; spec-shaped wire format. SDK contract tests planned for Phase 4 |
| 2026-12-18 | Phase 3 uses **blocking** `message/send`; agents dedupe by `messageId` so a retry after a lost response does not re-run | Simple and correct for Supervisor calls. Async delegation (push + reconciler) is Phase 4 |
| 2026-12-18 | Budget: orchestrator checks `remaining_budget` before dispatch and passes it as `constraints.max_cost_usd`; the agent's `MeteredGateway` stops a skill that overruns | Budget enforced on both sides of A2A |
| 2026-12-18 | Workflow trigger: project creation inserts `workflow_runs(status=queued)` in the same transaction; approvals re-queue with `resume_payload`. The worker dispatcher claims queued runs (conditional UPDATE / SKIP LOCKED) and runs each as an arq job under a Redis lock per run. Stale `running` runs without a live lock are re-queued | Same "no queue client in the API" pattern as OpenProject sync. Crash-safe |
| 2026-12-18 | LangGraph checkpoints in PostgreSQL schema `lg` (AsyncPostgresSaver, psycopg pool); in-memory saver for SQLite dev/tests | Durable across worker restarts (verified live). Not managed by Alembic |
| 2026-12-18 | Graph v1 nodes: intake → analyze → srs → srs_approval (interrupt) → op_project → plan → done. Request changes loops to `srs` (≤ `SRS_MAX_REVISIONS`, then project blocked); reject blocks the project | Stages 1-4 of the brief |
| 2026-12-18 | Approvals add a `changes_requested` status. Decision needs a human approver (service tokens 403), not the requester, and the run must be waiting for that approval (else 409). Request changes needs a comment | Agents can request, never grant |
| 2026-12-18 | Plan node idempotency: tasks + a `plan.applied` audit event in one transaction; a replay finds the marker | LangGraph re-runs failed/interrupted nodes |
| 2026-12-18 | Transient agent failures (`retryable` SkillFailure, no agent registered yet) are retried in-node (LangGraph RetryPolicy, 3 attempts); other failures fail the run, which a person can retry (continues from the checkpoint) | Free models hit rate limits |
| 2026-12-18 | **Artifact store**: `ArtifactStore` port + local-volume adapter (`local:` URIs, shared `artifacts` volume, immutable, path-checked). Content served by `GET /artifacts/{id}/content` | Unblocks Phase 3 while the S3 image question is open |
| 2026-12-18 | Untrusted text (requirement, reviewer feedback, earlier model output) goes into prompts only inside tagged data blocks with closing tags neutralised; prompts are versioned files with golden-file tests | Prompt-injection hygiene; prompt changes are reviewable |
| 2026-12-18 | **Phase 4 async A2A**: design skills use non-blocking `message/send` with `pushNotificationConfig` (callback URL + random per-task token, only its SHA-256 stored). Callback `POST /api/v1/internal/a2a/callbacks/{id}` records the terminal task and re-queues the waiting run in one transaction. A reconciler polls `tasks/get` for quiet tasks every 30 s; TaskNotFound (agent restarted) → retryable `AgentTaskLost` | No workflow state in worker memory: worker restarts mid-task are safe (verified live) |
| 2026-12-18 | Delegated workflow steps are **two nodes** (`<step>` submit, `<step>_wait` collect/interrupt). Retries route back through the graph; a permanent failure goes to `halt`, which fails the run and, on a person's retry (new run attempt), routes back to the failed step | LangGraph replays the resume value on in-node retries, so one-node submit+interrupt+retry would not pause again for a resubmitted task |
| 2026-12-18 | Submission idempotency: `a2a_tasks.idempotency_key` = `run:step:revision` (partial unique). Collecting a failed task releases the key so a retry submits afresh. Artifacts link to their A2A task (`artifacts.a2a_task_id`), so replays don't duplicate them | Replays and duplicate callbacks are no-ops |
| 2026-12-18 | Early-callback race: when the runner records an `a2a` interrupt it checks whether the task is already terminal and re-queues at once | A callback may land between the node's interrupt and the runner's bookkeeping |
| 2026-12-18 | Circuit breaker per agent (Redis, 5 consecutive transport failures → open 60 s, half-open probe) on async submits; state shown in the Agent Control Center | Fail fast when an agent is down |
| 2026-12-18 | Graph v2 adds stages 5-7: arch → schema → api (Engineering) → validate (Supervisor `architecture.validate`; `revise` loops ≤ `ARCH_MAX_AUTO_REVISIONS`=2, then the human sees it anyway with the verdict) → architecture approval (request changes ≤ `ARCH_MAX_REVISIONS`=3; reject blocks). Approval → project `development` | Stages 5-7 of the brief |
| 2026-12-18 | Agent callbacks are internal-network only: Traefik routes `/api/v1/internal` to `noop@internal` (418); agents call `http://api:8000`. **Restart Traefik after editing `deploy/traefik/dynamic.yml` on Windows** (bind-mount file watching doesn't fire) | Least exposure |
| 2026-12-18 | A2A wire compatibility is tested against the official `a2a-sdk` v0.3 models (`a2a.compat.v0_3.types`, dev-only dependency) | Spec conformance without adopting the SDK runtime |
| 2026-12-18 | Windows dev hosts with **Smart App Control** on: use pure-Python SQLAlchemy (`--no-binary sqlalchemy`), the pure mypy wheel, and rolldown's WASI binding (`NAPI_RS_FORCE_WASI=1`). Run PostgreSQL/psycopg tests in a Linux container | SAC blocks freshly downloaded unsigned native modules; we don't weaken the OS policy |
| 2026-12-18 | **GitHub auth = fine-grained PAT on the owner's user account (`shashankss`)**, not a GitHub App (owner's choice). The token lives only in `.env` (`GITHUB_TOKEN`), scoped to the dedicated test repo `shashankss/aiep-sandbox` only, with Contents, Pull requests, Commit statuses/Checks (read), Actions (read), Metadata (read) and Webhooks permissions. The GitHub client stays behind a port so a GitHub App adapter can be added later | Owner's choice. Simpler setup for a single-owner capstone; no app installation flow |
| 2026-12-18 | **MCP via the official Python SDK, pinned `mcp==2.3.0`** (v2 API: `MCPServer`, `Client`, streamable HTTP) for both the gateway and the agent client | Current major version; in-process ASGI tests exercise the real wire protocol |
| 2026-12-18 | **Sandbox = stock `python:3.12-slim`** started per workspace through the Docker Engine API by a separate `sandbox-runner` (the only service with the Docker socket; non-root user + the socket's group). No custom image | Generated code only needs Python; git runs in the gateway. Node projects would need an image change |
| 2026-12-18 | Workspace files: one shared volume `aiep_workspaces`, each sandbox mounts **only its sub-path** (Docker volume sub-paths, Engine API ≥ 1.45). Git metadata lives in a separate `gitdirs` volume mounted only in the gateway; git commands disable hooks/fsmonitor | Sandbox code cannot plant hooks or config that the gateway would execute; no host mounts |
| 2026-12-18 | Egress: sandboxes on an `internal` network; a small **CONNECT-only allow-list proxy** (`aiep_sandbox.proxy`, ports 443, hosts pypi/npm/GitHub) is the only way out. Replaces the `ubuntu/squid` placeholder | Small, testable, logs every decision; no TLS interception |
| 2026-12-18 | **Tool tokens**: HMAC-SHA256 signed claims (stdlib, shared code in `contracts/`), minted by the worker per agent execution with the new execution id (`delegation.submit(bind_inputs=…)`), verified by the gateway. Never stored: the A2A trail keeps input names only | Each tool call is attributable to one execution and bounded to one workspace/branch; no token database |
| 2026-12-18 | **Audit before execution, fail closed**: the gateway records every tool call (allowed or denied, with the reason) on the platform's internal API before running it; if that fails, the call is refused. Args stored redacted (file contents/PR bodies as size + hash) | "Every tool call is audited" holds even when the platform is down |
| 2026-12-18 | Tool policy is code defaults + env (`allowed_commands`, protected branches), not `config/tool-policies.yaml` | No YAML dependency; shells, git, network and privilege tools stay denied even if allow-listed |
| 2026-12-18 | The GitHub PAT is held by the platform (read: repo, PRs, checks) and the MCP gateway (push, open PR). Agents and their containers get it blanked explicitly in compose | Least privilege per service; agents never hold repository credentials |
| 2026-12-18 | A PR is recorded from GitHub's API (`get_pull`), not from the agent's output; the head branch must be the task branch | Evidence over model claims |
| 2026-12-18 | CI results: signed webhooks **and** a poller (every `CI_POLL_SECONDS`, timeout `CI_TIMEOUT_MINUTES` → neutral). Applied once per PR head SHA | A local platform is not reachable by GitHub; webhooks can be lost |
| 2026-12-18 | Development stage bounded: `DEV_MAX_TASKS_PER_RUN=1` by default; CI pass → task `in_review` (humans merge), CI failure → `blocked` until the Phase 6 rework loop | Small, reviewable increments on free models |
| 2026-12-18 | One GitHub repo may be linked to several projects (dropped the unique `github_repo_id`); branches are separated by the per-project prefix `ai/<slug>/` | Demo projects share the single test repo |
| 2026-12-18 | With the development stage on and GitHub/tools not configured, the run **fails at `repo` with a clear message** (retryable after configuration) instead of silently ending | Visible, actionable; `DEVELOPMENT_STAGE_ENABLED=false` restores the Phase 4 ending |

## Pending (need the owner's answer)

1. ~~Docker host~~: Docker Desktop on the office machine (done 2026-12-18). Home machine: confirm when resuming.
2. ~~GitHub auth~~: fine-grained PAT on the owner's user account (decided 2026-12-18). Test repo created: private `shashankss/aiep-sandbox` (README, `pytest` CI workflow, first run green). **Still needed: the owner creates the PAT** (fine-grained PATs can only be created in the GitHub web UI) and puts it in `.env` as `GITHUB_TOKEN`.
3. ~~Models~~: free OpenRouter models (decided 2026-12-18). Budget is effectively $0. The `DEFAULT_PROJECT_BUDGET_USD` guard still applies if paid models are ever enabled.
4. **Auth**: local accounts now and OIDC later? Single team or multi-tenant?
5. **Artifact store**: which S3-compatible image replaces `minio/minio` (e.g. a pinned MinIO build from another registry, SeaweedFS or Garage)? Not blocking: Phase 3 uses a local-volume store behind the `ArtifactStore` port.
