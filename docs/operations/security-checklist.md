# Security checklist (Phase 7 hardening review)

Each item says how it is enforced and where it is verified. "Test" means an automated test in CI; "Live" means checked on the running Docker stack (results in `docs/progress.md`).

## Identity and access
| # | Control | Enforced by | Verified |
|---|---|---|---|
| 1 | Every API call is authenticated (JWT); roles admin > approver > member > viewer | `app/api/deps.py` | Test (`test_api.py`) |
| 2 | Agents can request approvals, never decide them; requesters can't decide their own | `services/approvals.py` | Test (`test_workflow.py`, `test_quality.py`) |
| 3 | Security and deployment approvals need an admin | `REQUIRED_ROLE` | Test + UI gate |
| 4 | Login throttling per email and per client IP (429 + Retry-After) | `core/throttle.py` | Test (`test_hardening.py`) |
| 5 | Optional SSO (OIDC code flow + PKCE, state/nonce single use, JWKS-verified ID token, asymmetric algorithms only, verified email, role from claim, default viewer) | `services/sso.py`, `integrations/oidc.py` | Test (`test_sso.py`, fake IdP with real RS256 keys) |
| 6 | Pending approvals can expire (`APPROVAL_TTL_HOURS`) | `approvals.expire_due` | Test |

## Secrets
| # | Control | Enforced by | Verified |
|---|---|---|---|
| 7 | No secrets in code, tests, logs, commits; logs scrub known secrets and bearer tokens | log scrubbers; **gitleaks over the full git history on every PR** (`.gitleaks.toml`) | CI (history clean: 44 commits, one test placeholder allowlisted; a fake GitHub token in a scratch repo is caught) |
| 8 | Production secrets are Docker secret files, not environment variables; empty variables can't shadow them | `docker-compose.prod.yml`, `secrets_dir`, `env_ignore_empty` | Live (prod overlay: env empty, values from files) + Test |
| 9 | Each service gets only its own secrets; agents never get GitHub or tool credentials | compose per-service `secrets:` / blanked env | Review + Live |
| 10 | Rotation procedure for every secret | `deploy/secrets/init.py --rotate`, runbook | Documented |

## Transport and web
| # | Control | Enforced by | Verified |
|---|---|---|---|
| 11 | HTTPS with HSTS; HTTP redirects to HTTPS | Traefik prod config | Live (TLS on the prod overlay) |
| 12 | Security headers: CSP (API `default-src 'none'`, UI self-only), frame deny, nosniff, no-referrer, COOP/CORP, no-store | API middleware, nginx, Traefik | Test + Live |
| 13 | Internal endpoints (agent callbacks, tool audit, metrics) unreachable from outside | Traefik `noop@internal` (418) | Live |
| 14 | Webhooks verified (GitHub HMAC-SHA256, Jira HMAC-SHA256), deduplicated, persisted before acknowledged | `api/v1/webhooks.py` | Test |

## Agents, tools and sandboxes
| # | Control | Enforced by | Verified |
|---|---|---|---|
| 15 | AI-generated code runs only in sandbox containers: non-root, read-only root fs, no capabilities, no-new-privileges, CPU/memory/pids limits, own workspace only, no Docker socket | `sandbox/runner.py` | Test + Live (18 escape checks) |
| 16 | Sandbox egress only through an allow-list proxy (package registries, GitHub) | `aiep_sandbox.proxy`, internal network | Test + Live |
| 17 | gVisor runtime available for sandboxes | `SANDBOX_RUNTIME=runsc` | Test (spec); needs gVisor on the host |
| 18 | Tool policy: paths stay in the workspace, no `.git`, command allow/deny list, pushes only to the task branch, never protected branches, no merge tool | `mcp/aiep_mcp/policy.py` | Test + Live |
| 19 | Every tool call recorded before it runs (fail closed), contents stored as size + hash | `mcp/aiep_mcp/tools.py`, tool audit API | Test + Live |
| 20 | Per-execution, short-lived tool tokens bound to one workspace/branch; never stored | `contracts/tooltoken.py` | Test |
| 21 | Untrusted text (requirements, repo content, CI logs, reviews) only in fenced data blocks in prompts | `common/prompts.py`, golden prompts | Test |
| 22 | Merges only after a recorded human code-review approval, pinned to the approved commit | `workflows/quality.py` | Test + Live (real GitHub) |
| 23 | No deployment without a recorded human deployment approval; nothing is deployed automatically | `deploy_approval` | Test |
| 24 | Per-agent concurrency limit and circuit breaker | `delegation.py`, `core/circuit.py` | Test + Live |

## Data and operations
| # | Control | Enforced by | Verified |
|---|---|---|---|
| 25 | Audit log append-only (database trigger); every state change has an event | migration trigger, outbox | Test (PostgreSQL) + audit-completeness test |
| 26 | Backups with a tested restore (checksums, row counts, checkpoints, artifacts) | `deploy/backup/*` | Live: restore drill **and a real in-place restore** (`deploy/e2e/phase7_restore.py`: healthy in 24 s, same rows/projects, post-backup data gone, artifacts byte-identical) |
| 27 | Point-in-time recovery possible | WAL archiving in prod overlay | Config check |
| 28 | Dependencies scanned for known vulnerabilities on every PR | CI `audit` jobs (pip-audit/OSV, npm audit) | CI + local run: none found |
| 29 | Monitoring and alerts (API down/errors/latency, failed workflows, backlogs, denial spikes) | `deploy/monitoring/*` | Live (Prometheus rules loaded, Tempo traces, Grafana) |
| 30 | Least-privilege GitHub token (one repository; no admin) | owner's fine-grained PAT | Probed live (permissions listed in deployment guide) |

## Known limitations (accepted for this release)
- Single team (no multi-tenancy); every user sees every project. Pending owner decision 4.
- Branch protection on the private test repository is not available on the free GitHub plan; the platform's own policy is the guard there.
- Alert routing (Alertmanager) is not configured; alerts show in Prometheus/Grafana.
- MCP client calls from agents (httpx2) are not traced; the gateway's own spans and audit records cover tool calls.

## Sign-off
| Role | Name | Date | Decision |
|---|---|---|---|
| Owner | | | ☐ approved ☐ approved with conditions ☐ not approved |
