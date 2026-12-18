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

## Pending (need the owner's answer)

1. ~~Docker host~~: Docker Desktop on the office machine (done 2026-12-18). Home machine: confirm when resuming.
2. **GitHub auth**: GitHub App (recommended) or fine-grained PAT. Org or user account. A dedicated test repo for agent PRs.
3. ~~Models~~: free OpenRouter models (decided 2026-12-18). Budget is effectively $0. The `DEFAULT_PROJECT_BUDGET_USD` guard still applies if paid models are ever enabled.
4. **Auth**: local accounts now and OIDC later? Single team or multi-tenant?
5. **Artifact store** (by Phase 3): which S3-compatible image replaces `minio/minio` (e.g. a pinned MinIO build from another registry, SeaweedFS or Garage)?
