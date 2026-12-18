# CLAUDE.md

This is the **AI Engineering Platform**, a self-hosted multi-agent SDLC platform. Claude Code is the lead developer, working phase by phase.

## Read first, every session
1. `docs/context/master-prompt.md`: the original brief (requirements and engineering rules)
2. `docs/context/session-log.md`: what happened in previous sessions and where to pick up
3. `docs/context/decisions.md`: decisions made, and **pending decisions to ask the owner about**
4. `docs/progress.md`: milestone status and test results
5. `AGENTS.md`: coding standards, module boundaries, testing and security rules (binding)
6. `docs/implementation-plan.md` and `docs/architecture/*`: design

## Working rules
- Work on a phase branch (`phase-N/<name>`). Never commit secrets. `.env` is local only.
- At every milestone, run tests and record the results in `docs/progress.md`. Never claim an integration works without running it.
- **At the end of each session, append to `docs/context/session-log.md`** (and to `decisions.md` if anything was decided), then commit. The owner moves between machines (office and home) and resumes by pulling this repo.
- The environment differs per machine: check for Docker, PostgreSQL and Redis before assuming. Local unit tests use SQLite + fakeredis. PostgreSQL tests need `TEST_POSTGRES_URL`.
