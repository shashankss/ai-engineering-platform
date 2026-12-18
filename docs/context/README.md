# Resuming Work on Another Machine

Everything needed to continue is in this repository. Nothing depends on a particular laptop or chat history.

## 1. Get the code

```bash
git clone https://github.com/shashankss/ai-engineering-platform.git
cd ai-engineering-platform
git fetch --all
git checkout phase-1/foundation   # or whichever branch is newest; see "Current state" in docs/progress.md
git config user.name  "shashankss.sonawane"
git config user.email "shashankss@users.noreply.github.com"   # keep personal email out of the public history
```

## 2. Set up tooling

| Tool | Needed for |
|---|---|
| Python 3.12+ | backend (`cd backend && python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"`; on Linux/macOS use `.venv/bin/`) |
| Node 24 | frontend (`cd frontend && npm install`) |
| Docker Desktop | full stack (`cp .env.example .env`, fill in secrets, `make up`, `make smoke`) |

Secrets are **never** in the repo. Recreate `.env` from `.env.example` on each machine.

## 3. Resume with Claude Code

Open Claude Code in the repo root. `CLAUDE.md` is loaded automatically and points Claude at the right files. Then paste:

> Resume the AI Engineering Platform project. Read CLAUDE.md, docs/context/session-log.md,
> docs/context/decisions.md and docs/progress.md, check `git log` and `git status`, inspect this
> machine's environment (Docker? PostgreSQL?), then tell me where we are and the next recommended step.

## 4. Before you leave a machine

Ask Claude to "update the session log and push", or do it by hand:
1. Append an entry to `docs/context/session-log.md` (requests, what was done, what's open).
2. Add any new decisions to `docs/context/decisions.md`. Update `docs/progress.md` at milestones.
3. Commit and `git push`.

## Files in this folder

- `master-prompt.md`: the original project brief, verbatim
- `session-log.md`: every session's requests, outcomes and open items
- `decisions.md`: decisions made (with reasons) and decisions pending
