# Bundled OpenProject — one-time setup

OpenProject runs inside our Compose stack (`openproject` service, http://localhost:8081, all-in-one image).
It needs about **4 GB RAM** and takes **3–5 minutes** to initialise on first start.

## Automated setup (recommended, verified 2026-12-18 on OpenProject 15.5.1)
From the repo root, once `openproject` reports **healthy** (`docker compose -f deploy/docker-compose.yml ps`):

```bash
bash deploy/openproject/bootstrap.sh
```

The script is idempotent and safe to rerun. It:
- creates the non-admin `aiep-bot` user with a global role that grants **Create projects** only;
- enables the platform's types (Task, Epic, User story, Bug) for new projects;
- rotates the bot's API token and writes it to `.env` as `OPENPROJECT_API_KEY` (never printed);
- creates or updates the signed webhook to `http://api:8000/api/v1/webhooks/openproject`;
- sets journal aggregation to 0 so webhooks fire immediately;
- restarts `api` and `worker`.

To verify: `python deploy/e2e/openproject_two_way.py .env`.

Change the `admin` / `admin` password at http://localhost:8081 on first use.

## Manual setup (reference: what the script does)

## 1. First login
1. `make up`, then wait until `docker compose -f deploy/docker-compose.yml logs -f openproject` is quiet.
2. Open http://localhost:8081 and sign in as `admin` / `admin`. Change the password when prompted.

## 2. Create the platform bot user (least privilege)
1. *Administration → Users and permissions → Users → + User*: login `aiep-bot`, any email, **not** an administrator. Set a password and activate the user.
2. *Administration → Users and permissions → Roles and permissions → + Role*: name `AIEP Bot (global)`, tick **Global role**, and grant **Create projects** only.
3. On the bot user's page, open the *Global roles* tab and add `AIEP Bot (global)`.
   OpenProject gives the creator of a project the role set in *Administration → Projects → Settings → "Role given to a non-admin user who creates a project"* (default **Project admin**). That role must allow managing work packages and relations.

## 3. API key
1. *Administration → API and webhooks → API*: make sure **Enable API tokens** is on.
2. Sign in as `aiep-bot` → *My account → Access tokens → API → + API token*. Copy the token.
3. In `.env`: `OPENPROJECT_API_KEY=<token>`, then `make up` again (restarts the worker).

## 4. Webhook (OpenProject → platform)
*Administration → API and webhooks → Webhooks → + New webhook*:
- Payload URL: `http://api:8000/api/v1/webhooks/openproject` (the Compose network name)
- Signature secret: the value of `OPENPROJECT_WEBHOOK_SECRET` in `.env`
- Events: **Work packages: created, updated**
- Enabled for: all projects

The platform verifies the `X-OP-Signature` HMAC and rejects unsigned calls. The worker also reconciles every 5 minutes, so a lost webhook only delays a change.

## 5. Verify
```bash
cd backend
OPENPROJECT_TEST_URL=http://localhost:8081 OPENPROJECT_TEST_API_KEY=<token> \
  .venv/Scripts/python -m pytest -m integration -k openproject -rs
```
Then create a project and a few tasks in the Command Center. They should appear in OpenProject within about 5 s. Change a status in OpenProject, and the Command Center updates live.

## Status names
The default mapping (platform → OpenProject) is `new→New, ready→Scheduled, in_progress→In progress, in_review→In testing, blocked→On hold, done→Closed, cancelled→Rejected`.
If your instance uses different names, override them as JSON in `.env`, for example
`OPENPROJECT_STATUS_MAP={"in_review":"Developed"}`.
