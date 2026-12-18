# System Architecture — AI Engineering Platform

Status: **Proposed (Phase 0)**. Awaiting approval before Phase 1 implementation.

## 1. Purpose

A self-hosted platform where a user submits a software requirement and collaborating AI agents carry it
through specification, planning, architecture, implementation, testing, review, and release preparation.
Humans approve the critical stages. One command center shows what each agent is doing, which task it owns,
what it has produced, and what needs a human.

## 2. Systems of record

| Concern | Authoritative system | Platform keeps |
|---|---|---|
| Projects, work packages, lifecycle status | **OpenProject** | Mirror rows + `openproject_id` external IDs, sync cursor |
| Source code, branches, PRs, CI results | **GitHub** | Repo/branch/PR/check references, webhook log |
| Agent executions, A2A tasks, approvals, audit, costs | **PostgreSQL** (platform) | Full record |
| Workflow state | **PostgreSQL** (LangGraph checkpointer) | Checkpoints per thread |
| Large artifacts (SRS, architecture docs, logs, test reports) | **Object storage (MinIO / S3)** | URI + SHA-256 + size + metadata |

If a mirror row disagrees with its source system, the source system wins. A reconciler job repairs drift.

## 3. Context diagram

```mermaid
flowchart LR
  user([Human: requester / approver]) -->|browser| ui[Command Center UI]
  ui --> api[Platform API]
  api --> pg[(PostgreSQL)]
  api --> redis[(Redis)]
  worker[Workflow Worker<br/>LangGraph] --> pg
  worker --> redis
  worker -->|A2A| sup[Supervisor Agent<br/>OpenAI via OpenRouter]
  worker -->|A2A| eng[Engineering Agent<br/>Claude via OpenRouter]
  sup --> openrouter[(OpenRouter)]
  eng --> openrouter
  eng -->|MCP| mcp[MCP Tool Servers<br/>fs / terminal / github]
  mcp --> sandbox[Sandbox Workspaces]
  mcp --> github[(GitHub)]
  worker --> op[(OpenProject)]
  github -->|webhooks| api
  worker --> minio[(Object Storage)]
```

## 4. Container view and service responsibilities

| Service | Tech | Responsibility | Does NOT |
|---|---|---|---|
| `traefik` | Traefik v3 | TLS, routing, rate limits, and forward-auth for the UI and API | Business logic |
| `frontend` | React + TS + Vite | The 7 command-center modules. Live updates over SSE | Talk to external systems directly |
| `api` | FastAPI + Pydantic | REST `/api/v1`, auth, approvals (human-only), webhook intake (verify → persist → enqueue), SSE event stream | Run LLM calls or long tasks |
| `worker` | Python, arq on Redis + LangGraph | Runs lifecycle graphs, OpenProject sync, webhook processors, retries, reconciler | Serve HTTP to users |
| `supervisor-agent` | Python A2A server | SRS, acceptance criteria, WBS, validation, review, and correction requests. OpenAI model via OpenRouter | Get write access to repos or the sandbox |
| `engineering-agent` | Python A2A server | Architecture, schema, API specs, code, tests, debugging, PRs. Claude model via OpenRouter. Uses MCP tools | Approve anything. Merge to protected branches |
| `mcp-gateway` | MCP servers (fs, terminal, github) | Tool execution scoped to a workspace. Policy check on every call | Run outside the sandbox scope |
| `sandbox-runner` | Docker-in-Docker or rootless Podman | One ephemeral container per workspace, with CPU/memory/time limits and egress allow-list | Mount host paths |
| `postgres` | PostgreSQL 16 | Platform data + LangGraph checkpoints | Store large files |
| `redis` | Redis 7 | Job queue, event streams (`Redis Streams`), locks, rate-limit buckets | Act as the durable source of truth |
| `minio` | MinIO | Versioned artifact storage | — |
| `openproject` | OpenProject (official image) | Project and task system of record | — |

### Why the agents are separate services
- Each agent has its own A2A endpoint and Agent Card, so it can be discovered and swapped independently. Adding QA, Security, DevOps or Documentation agents means adding a new service with a new card. The orchestrator stays unchanged.
- Each agent gets its own credentials. The Supervisor never holds GitHub write tokens.
- An agent can crash or be scaled without losing workflow state, because that state lives in the worker's checkpoints.

## 5. Agent model

```mermaid
classDiagram
  class AgentCard { name; url; version; skills[]; capabilities{streaming,pushNotifications}; securitySchemes }
  class BaseAgent { <<interface>> +card() AgentCard; +handle(task: A2ATask) AsyncIterator~TaskEvent~ }
  class SupervisorAgent
  class EngineeringAgent
  class QAAgent:::future
  class SecurityAgent:::future
  class DevOpsAgent:::future
  class DocsAgent:::future
  BaseAgent <|-- SupervisorAgent
  BaseAgent <|-- EngineeringAgent
  BaseAgent <|-- QAAgent
  BaseAgent <|-- SecurityAgent
  BaseAgent <|-- DevOpsAgent
  BaseAgent <|-- DocsAgent
  classDef future stroke-dasharray: 5 5
```

- **Skills** listed on each card (routing keys used by the orchestrator):
  - Supervisor: `requirements.analyze`, `srs.generate`, `plan.decompose`, `architecture.validate`, `code.review`, `deliverable.validate`.
  - Engineering: `architecture.design`, `schema.design`, `api.design`, `code.implement`, `code.fix`, `tests.write`, `pr.submit`, `docs.deploy`.
- The orchestrator (LangGraph in `worker`) picks an agent by skill from the `agent_definitions` registry. Agents never call each other directly. All delegation goes through the orchestrator, which keeps the audit trail complete and keeps approvals enforced.

> Design decision: the prompt describes the Supervisor "delegating" to Claude. We implement this as the
> **Supervisor deciding** and the **orchestrator dispatching**. The Supervisor's output is a structured plan,
> and the graph performs the A2A call. This stops an LLM from bypassing approval gates or making unbounded calls.

## 6. Lifecycle workflow (LangGraph)

One graph instance (thread) per project. `thread_id = project.id`. Checkpoints are stored with the LangGraph Postgres saver.

```mermaid
stateDiagram-v2
  [*] --> intake: 1 requirement submitted
  intake --> srs: 2 Supervisor: SRS + acceptance criteria
  srs --> srs_approval: HITL (optional, policy)
  srs_approval --> op_project: 3 create OpenProject project
  op_project --> plan: 4 epics/stories/tasks/deps → OpenProject
  plan --> arch: 5 dispatch architecture.design → Claude
  arch --> arch_validate: 6 docs, schema, API spec artifacts
  arch_validate --> arch: issues found (≤ N loops)
  arch_validate --> arch_approval: 7 HITL architecture approval
  arch_approval --> arch: rejected w/ feedback
  arch_approval --> dev_loop: approved
  state dev_loop {
    [*] --> pick_task: 8 next ready task (deps satisfied)
    pick_task --> implement: 9 Claude + MCP in sandbox
    implement --> pr: 10 branch, commit, PR
    pr --> await_ci: 11 webhook: checks/PR events
    await_ci --> qa: 12 QA (CI + test evidence)
    qa --> rework: 13 failed → rework task
    rework --> implement: 14 code.fix
    qa --> review: passed
    review --> code_approval: 15 Supervisor validation → HITL code review
    code_approval --> implement: changes requested
    code_approval --> pick_task: approved/merged
  }
  dev_loop --> release_approval: all tasks done
  release_approval --> deploy_prep: 16 HITL release + deployment
  deploy_prep --> close: 17 update OpenProject, archive artifacts
  close --> [*]
```

### Execution semantics
- **Long-running steps never block a node.** A node submits an A2A task and then calls `interrupt()` while it waits for an external event (A2A task completed, webhook, approval). The event handler resumes the thread with `Command(resume=payload)`.
- **Human-in-the-loop:** approval nodes create an `approvals` row and interrupt. Only `POST /api/v1/approvals/{id}/decision` from an authenticated human with the right role can resume them.
- **Retries:** each node has a retry policy (exponential backoff with jitter, max attempts per error class). Provider errors (429/5xx), A2A transport errors and GitHub/OpenProject 5xx are retried. Validation and policy errors are not.
- **Bounded loops:** architecture revision ≤ 3, rework per task ≤ 5 (configurable). After the limit the workflow escalates to a human (`blocked` + approval of type `intervention`).
- **Recovery:** on worker restart, the reconciler finds threads with pending interrupts and checks the A2A task state and GitHub/OpenProject state, so missed events cannot leave work hanging. Every external side effect is idempotent (see integration design §7).
- **Cancellation and pause:** users can pause or cancel a project. The graph checks a cancel flag between nodes and sends A2A `tasks/cancel` to running agent tasks.

## 7. Event backbone

- Domain events (`project.created`, `task.status_changed`, `agent.execution.started`, `approval.requested`, …) are written to `audit_events` **in the same DB transaction** as the state change (transactional outbox). An outbox relay then publishes them to Redis Stream `events`.
- Consumers: the SSE fan-out in `api`, the OpenProject sync, and metrics. Consumers are idempotent by `event_id`.
- Envelope and catalogue: see `api-contracts.md` §4.

## 8. Observability

- Structured JSON logs (`structlog`) with `trace_id`, `project_id`, `execution_id` and `agent`. A secret-redaction processor runs on every log line.
- OpenTelemetry traces across api → worker → agent → MCP. Export via OTLP (optional collector + Grafana Tempo in Phase 7).
- Prometheus metrics: execution latency, token usage and cost per model, retry counts, queue depth, webhook lag.
- `agent_executions` records model, tokens, cost, duration, status and error per LLM/agent step. This is the data source for Execution History and Analytics.

## 9. Security architecture (summary — details in integration-design §8)

- Secrets come only from env or Docker secrets, and never from the DB in plaintext. Provider tokens are encrypted at rest (envelope encryption with a key from env/KMS).
- RBAC roles: `admin`, `approver`, `member`, `viewer`. Approvals need `approver`, and an approver can't approve a request they raised.
- Agents authenticate to the platform with per-agent service tokens. Agent tokens are **not allowed** to call the approval decision endpoint (enforced in code + tested).
- Sandboxes: no host mounts, no Docker socket, read-only root FS except `/workspace`, non-root user, seccomp default, egress allow-list (package registries, GitHub), CPU/mem/pids/time limits.
- All repo content, issue text, PR comments and webhook payloads are **untrusted**. They go into prompts only inside delimited data blocks, never as system instructions. Tool calls are gated by policy, whatever the model says.
- Production deployment requires a recorded human approval. The deployment step only prepares artifacts. It never pushes to prod by itself.

## 10. Key risks

| Risk | Mitigation |
|---|---|
| A2A / MCP SDK churn | Thin internal ports (`A2AClient`, `ToolGateway`) with adapters. Contract tests |
| OpenProject ↔ platform drift | Outbox-driven writes, periodic reconcile by `lockVersion`/`updatedAt`, OpenProject wins |
| Runaway cost | Per-project token/cost budgets checked before each LLM call. Hard stop → intervention approval |
| Prompt injection from repo content | Untrusted-data framing, tool policy gate, no privileged tools for the Supervisor, human approvals |
| Sandbox escape | Rootless runtime, no socket, gVisor optional in Phase 7, egress allow-list |
| Webhook loss/duplication | Persist-then-ack, unique delivery ID, reconciler polls GitHub for missed check results |
| Windows dev host without Docker | Docker Desktop + WSL2 required for full stack. Backend unit tests run natively |
