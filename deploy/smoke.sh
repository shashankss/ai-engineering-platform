#!/usr/bin/env bash
# Smoke test against a running stack (make up). Requires BOOTSTRAP_ADMIN_* in .env.
set -euo pipefail
BASE="${BASE_URL:-http://localhost}"
set -a; source .env; set +a
curl -fsS "$BASE/api/v1/health/ready" && echo
TOKEN=$(curl -fsS -X POST "$BASE/api/v1/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$BOOTSTRAP_ADMIN_EMAIL\",\"password\":\"$BOOTSTRAP_ADMIN_PASSWORD\"}" | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
timeout 8 curl -fsSN "$BASE/api/v1/events/stream" -H "Authorization: Bearer $TOKEN" > /tmp/aiep-sse.txt &
sleep 1
curl -fsS -X POST "$BASE/api/v1/projects" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Smoke test","requirement_text":"Smoke test requirement created by deploy/smoke.sh."}' && echo
wait || true
grep -q "event: project.created" /tmp/aiep-sse.txt && echo "SMOKE OK: project.created received over SSE" || { echo "SMOKE FAILED"; exit 1; }
