#!/usr/bin/env bash
# Runs the PWA end-to-end tests against a throwaway backend + a production PWA build.
#   bash scripts/run_e2e.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
API_PORT=5055
PWA_PORT=3105

cleanup() { kill "${API_PID:-}" "${PWA_PID:-}" 2>/dev/null || true; }
trap cleanup EXIT

( cd "$ROOT/backend" && RESQNET_ENV=development SECRET_KEY=e2e-secret-e2e-secret-e2e-secret \
    DATABASE_PATH="$TMP/c.db" IOT_DATABASE_PATH="$TMP/i.db" UPLOAD_FOLDER="$TMP/up" \
    RESQNET_SEED_PASSWORD=E2e-Seed-123 RATELIMIT_ENABLED=0 \
    CORS_ORIGINS="http://localhost:$PWA_PORT" PORT=$API_PORT uv run python app.py >"$TMP/api.log" 2>&1 ) &
API_PID=$!

cd "$ROOT/field-responder-ui"
NEXT_PUBLIC_API_URL="http://127.0.0.1:$API_PORT/api" NEXT_PUBLIC_SOCKET_URL="http://127.0.0.1:$API_PORT" npx next build >"$TMP/build.log" 2>&1
npx next start -p $PWA_PORT >"$TMP/pwa.log" 2>&1 &
PWA_PID=$!

for _ in $(seq 1 60); do curl -sf "http://127.0.0.1:$API_PORT/health" >/dev/null && curl -sf "http://localhost:$PWA_PORT/login" >/dev/null && break; sleep 1; done
E2E_API_URL="http://127.0.0.1:$API_PORT/api" PWA_URL="http://localhost:$PWA_PORT" npx playwright test "$@"
