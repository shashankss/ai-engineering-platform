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

## Pending (need the owner's answer)

1. **Docker host**: Docker Desktop (WSL2) on the dev machines, or a remote Linux host?
2. **GitHub auth**: GitHub App (recommended) or fine-grained PAT. Org or user account. A dedicated test repo for agent PRs.
3. **Models**: exact OpenRouter slugs for the Supervisor (OpenAI) and the Engineering Agent (Claude). Monthly budget. *Blocks Phase 3.*
4. **Auth**: local accounts now and OIDC later? Single team or multi-tenant?
