#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PRESERVE_STATE=false
while (( $# )); do
  case "$1" in
    --preserve-state) PRESERVE_STATE=true ;;
    *) echo "Usage: $0 [--preserve-state]" >&2; exit 2 ;;
  esac
  shift
done
readonly PRESERVE_STATE

if [[ ! -f ".env" ]]; then
  echo ".env not found. Copy .env.example to .env first." >&2
  exit 1
fi

if [[ ! -x ".venv/bin/fastapi" ]]; then
  echo ".venv is missing or incomplete. Create it and install requirements first." >&2
  exit 1
fi

set -a
source .env
set +a

source docker/celery-workers.sh
validate_celery_workers

: "${APP_HOST:=127.0.0.1}"
: "${APP_PORT:=8080}"
: "${DEV_ALLOW_REMOTE_BIND:=false}"
: "${DEV_PURGE_CELERY_QUEUE:=true}"
: "${DEV_FORWARDED_ALLOW_IPS:=127.0.0.1}"
export APP_HOST APP_PORT DEV_ALLOW_REMOTE_BIND DEV_PURGE_CELERY_QUEUE DEV_FORWARDED_ALLOW_IPS

# Apply this after .env so the explicit command-line mode always wins.
if [[ "$PRESERVE_STATE" == "true" ]]; then
  APP_HOST=127.0.0.1
  DEV_ALLOW_REMOTE_BIND=false
  DEV_RESTART_EXISTING_PROCESSES=false
  DEV_PURGE_CELERY_QUEUE=false
  DEV_SEED_TEST_ACCOUNTS=false
  DEV_START_CELERY=true
  DEV_START_BRAVE=false
  export APP_HOST DEV_ALLOW_REMOTE_BIND DEV_RESTART_EXISTING_PROCESSES DEV_PURGE_CELERY_QUEUE DEV_SEED_TEST_ACCOUNTS DEV_START_CELERY DEV_START_BRAVE
fi

if ! RUNNING_COMPOSE_SERVICES="$(docker compose --profile runtime ps --services --status running 2>/dev/null)"; then
  echo "Could not inspect the current Compose project before startup. Check Docker Compose and retry; no services were started." >&2
  exit 1
fi

if grep -Fxq "openscribe" <<<"$RUNNING_COMPOSE_SERVICES"; then
  echo "The openscribe app service is already running in this Compose project (runtime profile). Stop it manually with 'docker compose --profile runtime stop openscribe', then start the host development server; this launcher will not stop it." >&2
  exit 1
fi

if [[ "$PRESERVE_STATE" == "true" ]]; then
  docker compose up --no-recreate -d postgres redis vault
else
  docker compose up -d postgres redis vault
fi

.venv/bin/python scripts/security/check_service_exposure.py

if [[ "$PRESERVE_STATE" == "true" ]]; then
  echo "Checking the existing scoped Vault identity without bootstrapping..."
  .venv/bin/python scripts/check_local_vault.py
else
  echo "Bootstrapping persistent local Vault..."
  .venv/bin/python scripts/bootstrap_local_vault.py
fi

if [[ "$PRESERVE_STATE" == "true" && -n "${LOCAL_VAULT_RUNTIME_TOKEN_FILE:-}" ]]; then
  export VAULT_TOKEN_FILE="$LOCAL_VAULT_RUNTIME_TOKEN_FILE"
  unset VAULT_TOKEN
elif [[ -f ".local/vault-runtime/token" ]]; then
  export VAULT_TOKEN_FILE="${ROOT_DIR}/.local/vault-runtime/token"
  unset VAULT_TOKEN
fi

APP_BIND_HOST="$(
.venv/bin/python - <<'PY'
import os

from app.dev_safety import resolve_dev_bind_host

allow_remote = os.getenv("DEV_ALLOW_REMOTE_BIND", "false").strip().lower() == "true"
print(resolve_dev_bind_host(host=os.getenv("APP_HOST"), allow_remote=allow_remote))
PY
)"
export APP_BIND_HOST

if [[ "${DEV_RESTART_EXISTING_PROCESSES:-true}" == "true" ]]; then
  echo "Stopping existing processes..."

  pkill -f 'fastapi dev app/main.py' 2>/dev/null || true
  pkill -f 'fastapi.*app/main.py' 2>/dev/null || true
  pkill -f 'uvicorn.*app.main:app' 2>/dev/null || true
  pkill -f 'celery -A app.celery_app:celery_app worker' 2>/dev/null || true
  pkill -f 'celery -A app.celery_app:celery_app beat' 2>/dev/null || true
  pkill -f 'brave-browser.*--remote-debugging-port=9222' 2>/dev/null || true

  sleep 1
fi

.venv/bin/python - <<'PY'
import os
import socket

host = os.environ["APP_BIND_HOST"]
port = int(os.environ["APP_PORT"])

probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    probe.bind((host, port))
except OSError as exc:
    raise SystemExit(
        f"FastAPI port {host}:{port} is already in use. "
        "Stop the process using that port or set APP_PORT to a free port in .env."
    ) from exc
finally:
    probe.close()
PY

echo "Waiting for Postgres to accept connections..."
.venv/bin/python - <<'PY'
import os
import time

from sqlalchemy import create_engine, text


database_url = os.environ["DATABASE_URL"]
engine = create_engine(database_url, future=True)

deadline = time.time() + 30
last_error = None

while time.time() < deadline:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        break
    except Exception as exc:
        last_error = exc
        time.sleep(1)
else:
    raise SystemExit(f"Postgres did not become ready in time: {last_error}")
PY

.venv/bin/alembic upgrade head

if [[ "${DEV_SEED_TEST_ACCOUNTS:-true}" == "true" ]]; then
  .venv/bin/python scripts/seed_dev_accounts.py
fi

CELERY_WORKER_PIDS=()
CELERY_BEAT_PID=""
BRAVE_PID=""
APP_PID=""
VAULT_RENEWAL_PID=""

cleanup() {
  echo "Cleaning up processes..."

  local -a pids=("${CELERY_WORKER_PIDS[@]}")
  [[ -z "$CELERY_BEAT_PID" ]] || pids+=("$CELERY_BEAT_PID")
  [[ -z "$VAULT_RENEWAL_PID" ]] || pids+=("$VAULT_RENEWAL_PID")
  [[ -z "$APP_PID" ]] || pids+=("$APP_PID")
  [[ -z "$BRAVE_PID" ]] || pids+=("$BRAVE_PID")
  if (( ${#pids[@]} )); then
    kill -TERM "${pids[@]}" 2>/dev/null || true
    wait "${pids[@]}" 2>/dev/null || true
  fi
}

trap cleanup EXIT
trap 'exit 143' INT TERM

.venv/bin/python scripts/renew_vault_token.py &
VAULT_RENEWAL_PID=$!

if [[ "${DEV_START_CELERY:-true}" == "true" ]]; then
  if [[ "${DEV_PURGE_CELERY_QUEUE}" == "true" ]]; then
    echo "Purging stale Celery tasks from all dev queues..."
    .venv/bin/celery -A app.celery_app:celery_app purge -f >/dev/null 2>&1 || true
  fi
  echo "Starting Celery workers ($CELERY_WORKER_MODE)..."
  start_celery_workers .venv/bin/celery
  echo "Starting Celery Beat for scheduled retention and Vault cleanup..."
  .venv/bin/celery -A app.celery_app:celery_app beat --loglevel "${CELERY_LOG_LEVEL:-INFO}" &
  CELERY_BEAT_PID=$!
fi

if [[ "${DEV_START_BRAVE:-true}" == "true" ]]; then
  echo "Starting Brave with remote debugging..."

  brave-browser \
    --remote-debugging-port=9222 \
    --user-data-dir=/tmp/brave-mcp-profile \
    "http://localhost:${APP_PORT}" \
    >/dev/null 2>&1 &

  BRAVE_PID=$!
fi

echo "Starting FastAPI on ${APP_BIND_HOST}:${APP_PORT} with trusted proxy ${DEV_FORWARDED_ALLOW_IPS}..."
DEEPGRAM_LIVE_LOG_PATH="${DEEPGRAM_LIVE_LOG_PATH-${ROOT_DIR}/.local/logs/deepgram-live.jsonl}" \
.venv/bin/uvicorn app.main:app \
  --host "${APP_BIND_HOST}" \
  --port "${APP_PORT}" \
  --reload \
  --reload-dir "${ROOT_DIR}/app" \
  --no-access-log \
  --proxy-headers \
  --forwarded-allow-ips "${DEV_FORWARDED_ALLOW_IPS}" &
APP_PID=$!

# A failed worker or Beat stops the dev runtime instead of leaving queued work stranded.
set +e
wait -n "$VAULT_RENEWAL_PID" "$APP_PID" "${CELERY_WORKER_PIDS[@]}" ${CELERY_BEAT_PID:+"$CELERY_BEAT_PID"}
status=$?
set -e
exit "$status"
