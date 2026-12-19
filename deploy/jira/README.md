# Jira Cloud: one-time setup

The platform keeps its tasks in sync with **one Jira Cloud project**. Each platform project becomes a **label**
(`aiep-<project-slug>`) on all of its issues, so one Jira project can hold many platform projects, and the
platform's full hierarchy fits Jira's levels:

| Platform | Jira |
|---|---|
| project | label `aiep-<slug>` on every issue (the project page links to a Jira search for it) |
| epic | Epic |
| story, or a task/bug directly under an epic | Story / Task / Bug, child of the Epic |
| task or bug under a story or task | Sub-task of the nearest Story/Task (Jira sub-tasks cannot nest) |
| dependency (blocks or follows) | "Blocks" link |
| status | workflow transition (To Do, In Progress, In Review, Done; see below) |

Two-way sync:
- **Platform → Jira:** the worker pushes changes every 5 s.
- **Jira → platform:** the reconcile job runs every minute, plus webhooks if you register one.

An issue that someone creates in Jira with a project's label is imported as a platform task.

## 1. Jira site and project
1. Use an existing Jira Cloud site or create a free one at <https://www.atlassian.com/software/jira/free>. The free plan allows up to 10 users.
2. Create a project. Use **Scrum** or **Kanban**, either team-managed or company-managed, and give it a key such as `AIEP`.
3. Optional: add an **In Review** status to the workflow (and **Blocked** if you want it). Without them:
   - *in review* shows as **In Progress** in Jira;
   - *blocked* leaves the Jira status unchanged.
   
   The platform keeps the real status in both cases. `check.py` (below) shows exactly what your workflow supports.

## 2. Account and API token
The sync acts as one Atlassian account. A dedicated bot account is best, but on the free plan it takes one of the 10 seats. Your own account also works.

The account needs these project permissions: Browse projects, Create, Edit, Transition and Link issues. In a team-managed project, the *Member* role has all of them.

1. Sign in as that account at <https://id.atlassian.com/manage-profile/security/api-tokens>.
2. Choose **Create API token**, the classic token. Do not use *Create API token with scopes*, because scoped tokens need a different base URL.
3. Copy the token **straight into `.env`**. Never paste it into a chat, an issue or a commit.

```dotenv
JIRA_URL=https://<your-site>.atlassian.net
JIRA_EMAIL=<the account's email>
JIRA_API_TOKEN=<token>
JIRA_PROJECT_KEY=AIEP
```

For the production overlay, run `python deploy/secrets/init.py --from-env`. This moves the token into `secrets/jira_api_token`.

## 3. Check, then restart
```bash
backend/.venv/Scripts/python deploy/jira/check.py .env       # Linux/macOS: backend/.venv/bin/python
docker compose -f deploy/docker-compose.yml --env-file .env up -d api worker
```
`check.py` is read-only. It confirms:
- the sign-in and the project;
- that each issue type, status, priority and the link type the platform uses exists;
- which fallbacks apply.

If your names differ, override them in `.env` with JSON, for example `JIRA_STATUS_MAP={"in_review":"Code Review"}`. The same goes for `JIRA_TYPE_MAP` and `JIRA_PRIORITY_MAP`.

Then, on a project page, **Sync now** pushes that project to Jira. Projects created before Jira was configured are only exported when you do this. To verify end to end, run `python deploy/e2e/jira_two_way.py .env`.

## 4. Optional: webhooks (only when Jira can reach the platform)
Jira Cloud can only call a public HTTPS URL. A local machine never gets webhooks, and the reconcile job covers that case, with a delay of up to a minute. On a public deployment:

1. Generate a secret, for example `python -c "import secrets; print(secrets.token_urlsafe(32))"`, and put it in `.env` as `JIRA_WEBHOOK_SECRET`.
2. In Jira, as a site admin, open *Settings → System → WebHooks → Create a WebHook* and set:
   - URL: `https://<PUBLIC_HOST>/api/v1/webhooks/jira`
   - Secret: the same value
   - JQL: `project = AIEP`
   - Events: Issue **created** and **updated**
3. Jira signs each delivery with `X-Hub-Signature: sha256=…`. The platform rejects unsigned or wrongly signed deliveries with 401 and records an audit event. Retries are deduplicated by `X-Atlassian-Webhook-Identifier`.

A webhook is only a wake-up call: the worker then reads the issue's current state from the API.

## Notes
- Statuses change through the workflow's transitions, never by setting a field. The sync takes the first status it can reach from the issue's current one: the preferred status first, then fallbacks. If neither is reachable, it leaves the issue as it is and logs a warning. This is not counted as a sync failure.
- Conflicts:
  - A pending local change wins on push.
  - Otherwise Jira wins inbound for title, status, priority and parent (an epic moved in Jira).
  - Descriptions are not pulled back, because the platform's copy carries the `aiep-ref:<task-id>` marker.
- Duplicate-safe creates work in two steps. An intent row is written before the API call. If a response is lost, the next attempt first looks for the `aiep-ref` marker under the project's label.
- Live client test (creates and then deletes a few issues under a throw-away label):
  `JIRA_TEST_URL=… JIRA_TEST_EMAIL=… JIRA_TEST_API_TOKEN=… JIRA_TEST_PROJECT=AIEP pytest -m integration -k jira -s` in `backend/`.
