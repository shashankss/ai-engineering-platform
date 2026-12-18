#!/usr/bin/env bash
# One-time (re-runnable) setup of the bundled OpenProject. Run from the repo root once OpenProject is healthy:
#   bash deploy/openproject/bootstrap.sh
# Writes OPENPROJECT_API_KEY into .env (never printed) and restarts api + worker.
set -euo pipefail
COMPOSE="docker compose -f deploy/docker-compose.yml --env-file .env"
CONTAINER=$($COMPOSE ps -q openproject)
[ -n "$CONTAINER" ] || { echo "openproject is not running"; exit 1; }
set -a; source .env; set +a
[ -n "${OPENPROJECT_WEBHOOK_SECRET:-}" ] || { echo "OPENPROJECT_WEBHOOK_SECRET missing in .env"; exit 1; }

docker cp deploy/openproject/bootstrap.rb "$CONTAINER:/tmp/aiep_bootstrap.rb"
export AIEP_WEBHOOK_URL="http://api:8000/api/v1/webhooks/openproject"
export AIEP_WEBHOOK_SECRET="$OPENPROJECT_WEBHOOK_SECRET"
export AIEP_JOURNAL_AGGREGATION_MINUTES="${OPENPROJECT_JOURNAL_AGGREGATION_MINUTES:-0}"
OUT=$(docker exec -e AIEP_WEBHOOK_URL -e AIEP_WEBHOOK_SECRET -e AIEP_JOURNAL_AGGREGATION_MINUTES "$CONTAINER" \
      bash -lc 'cd /app && bundle exec rails runner /tmp/aiep_bootstrap.rb' 2>/dev/null | grep '^AIEP_')
docker exec "$CONTAINER" rm -f /tmp/aiep_bootstrap.rb
TOKEN=$(printf '%s\n' "$OUT" | sed -n 's/^AIEP_API_TOKEN=//p')
[ -n "$TOKEN" ] || { echo "bootstrap failed (no token returned)"; exit 1; }

python - "$TOKEN" <<'PY'
import re, sys
p = ".env"; s = open(p, encoding="utf-8").read()
s = re.sub(r"^OPENPROJECT_API_KEY=.*$", "OPENPROJECT_API_KEY=" + sys.argv[1], s, flags=re.M)
open(p, "w", encoding="utf-8", newline="\n").write(s)
PY
printf '%s\n' "$OUT" | grep -v '^AIEP_API_TOKEN='
echo "OPENPROJECT_API_KEY written to .env"
$COMPOSE up -d api worker >/dev/null 2>&1
echo "api and worker restarted with OpenProject sync enabled"
