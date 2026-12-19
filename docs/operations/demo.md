# Running a demo

A 10-minute walkthrough of the full lifecycle: requirement → SRS → architecture → code, tests and a real PR → CI → review → merge → release.

## Option A: fast and predictable (scripted agents, ~6 minutes)

The real agent code runs with a scripted model instead of OpenRouter, so every step answers in seconds and always works. The pull requests, CI runs and merges on GitHub are real.

```bash
# repo root, stack up
docker compose -f deploy/docker-compose.yml --env-file .env stop supervisor-agent engineering-agent
for role in supervisor engineering; do
  docker run -d --rm --name aiep-stub-$role --network aiep_core --network-alias $role-agent \
    --env-file .env -e AGENT_PUBLIC_URL=http://$role-agent:8080 -e STUB_BUGGY_FIRST=1 \
    -e GITHUB_TOKEN= -e MCP_TOKEN_SECRET= -e MCP_ADMIN_TOKEN= -e TOOL_AUDIT_TOKEN= -e SANDBOX_RUNNER_TOKEN= \
    -v "$PWD/deploy/e2e/stub_agents.py:/srv/stub_agents.py:ro" aiep-engineering-agent python /srv/stub_agents.py $role
done
docker network connect --alias engineering-agent aiep_tools aiep-stub-engineering
```

`STUB_BUGGY_FIRST=1` makes the first commit of each task fail CI on purpose, so the audience sees the QA → bug → fix loop. Leave it out for a clean run.

Afterwards, bring the real agents back:
```bash
docker stop aiep-stub-supervisor aiep-stub-engineering
docker compose -f deploy/docker-compose.yml --env-file .env up -d supervisor-agent engineering-agent
```
While the stubs run, restart platform services only with `--no-deps`, or Compose starts the real agents again alongside them.

## Option B: real free models (slower, less predictable)

Use the running real agents. Each step takes from seconds to a few minutes and free models are sometimes rate-limited or give weaker output; good for showing "real AI", not for a timed slot. A safe pattern: start the project before the meeting and show it waiting at the SRS approval.

## The walkthrough (UI at http://127.0.0.1:8080)

1. **Sign in** as `BOOTSTRAP_ADMIN_EMAIL` (password: `BOOTSTRAP_ADMIN_PASSWORD` in `.env`).
2. **Portfolio → New project**: name it, paste a short requirement, e.g. *"A tiny Python utility library for a calculator: an add function for two integers, with unit tests."*
3. **Project page**: the workflow panel shows the stages advancing; Documents shows the analysis and SRS.
4. **Approvals**: approve the SRS (show the acceptance criteria), then the architecture (components, data model, API, the Supervisor's review).
5. **Jira**: the project page's *Open in Jira* link shows the epics, stories and sub-tasks the platform created (if Jira is configured, see `deploy/jira/README.md`).
6. **Development** section on the project page / Development page: the task branch, the PR on GitHub (`aiep-sandbox`), CI failing then passing after the fix round, the bug task.
7. **Approvals → code review**: the PR link, CI status, the Supervisor's findings and acceptance coverage → approve → the platform merges the PR (agents never merge).
8. **Execution History**: per agent step, the LLM calls and every MCP tool call (writes, test runs, denials).
9. After the last task: **release** approval (deliverable report, release notes) → **deployment** approval → project **completed**, deployment document under Documents.
10. **Analytics**: CI pass rates, rework, approval times, model usage. **Grafana** (http://127.0.0.1:3000, monitoring profile): the platform dashboard; traces in Tempo.

Tip: `python deploy/e2e/phase6_lifecycle.py .env` drives the same run end to end and approves everything itself, as a fallback if you'd rather narrate than click.

## On a different machine (e.g. the office laptop)

1. `git pull` on `main`.
2. `.env` is local to each machine. Compare it with `.env.example` and add what is missing since the last session there: the Phase 5–7 settings and secrets (`MCP_TOKEN_SECRET`, `MCP_ADMIN_TOKEN`, `SANDBOX_RUNNER_TOKEN`, `TOOL_AUDIT_TOKEN`: any long random values), `GITHUB_TOKEN`, `OPENROUTER_API_KEY`, `GITHUB_DEFAULT_REPO=shashankss/aiep-sandbox`, `DEV_MAX_TASKS_PER_RUN=0`.
3. `docker compose -f deploy/docker-compose.yml --env-file .env up -d --build` (add `--profile monitoring` for Grafana). Migrations run automatically.
4. If port 8080 is taken there, set `HTTP_PORT` in `.env`. If `localhost` misbehaves, use `127.0.0.1`.
