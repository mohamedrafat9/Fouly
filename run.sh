#!/usr/bin/env bash
# Local development launcher for Uniboot AI.
#
# Starts PostgreSQL and Qdrant (Docker Compose), then the FastAPI backend and
# the Vite frontend. It never runs migrations, ingests documents, or touches
# databases/volumes, and it only stops the processes it started itself.
set -Eeuo pipefail
set -m

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
UVICORN_BIN="$BACKEND_DIR/.venv/bin/uvicorn"
BACKEND_HOST="127.0.0.1"
FRONTEND_HOST="localhost"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"

HEALTH_URL="http://${BACKEND_HOST}:${BACKEND_PORT}/api/v1/health"
READY_URL="http://${BACKEND_HOST}:${BACKEND_PORT}/api/v1/health/ready"
BACKEND_URL="http://${BACKEND_HOST}:${BACKEND_PORT}"
FRONTEND_URL="http://${FRONTEND_HOST}:${FRONTEND_PORT}"

LOG_DIR="$(mktemp -d "${TMPDIR:-/tmp}/uniboot-run.XXXXXX")"
BACKEND_LOG="$LOG_DIR/backend.log"
FRONTEND_LOG="$LOG_DIR/frontend.log"
touch "$BACKEND_LOG" "$FRONTEND_LOG"

STARTED_COMPOSE=0
STARTED_BACKEND=0
STARTED_FRONTEND=0
BACKEND_PID=""
FRONTEND_PID=""
TAIL_PID=""

if [ -t 1 ]; then
  C_BLUE=$'\033[1;36m'; C_GREEN=$'\033[1;32m'
  C_YELLOW=$'\033[1;33m'; C_RED=$'\033[1;31m'; C_OFF=$'\033[0m'
else
  C_BLUE=""; C_GREEN=""; C_YELLOW=""; C_RED=""; C_OFF=""
fi

say()  { printf '%s[run]%s %s\n' "$C_BLUE" "$C_OFF" "$*"; }
ok()   { printf '%s[ok]%s %s\n' "$C_GREEN" "$C_OFF" "$*"; }
warn() { printf '%s[warn]%s %s\n' "$C_YELLOW" "$C_OFF" "$*" >&2; }
die()  { printf '%s[error]%s %s\n' "$C_RED" "$C_OFF" "$*" >&2; exit 1; }

stop_group() {
  # Stop one process group started by this launcher (TERM, then KILL).
  local pid="$1" name="$2" i=0
  [ -n "$pid" ] || return 0
  kill -0 "$pid" 2>/dev/null || return 0
  say "stopping $name"
  kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 25 ]; do
    sleep 0.2
    i=$((i + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  fi
  wait "$pid" 2>/dev/null || true
}

cleanup() {
  trap - EXIT INT TERM
  if [ -n "$TAIL_PID" ]; then kill "$TAIL_PID" 2>/dev/null || true; fi
  if [ "$STARTED_FRONTEND" -eq 1 ]; then stop_group "$FRONTEND_PID" "frontend"; fi
  if [ "$STARTED_BACKEND" -eq 1 ]; then stop_group "$BACKEND_PID" "backend"; fi
  if [ "$STARTED_COMPOSE" -eq 1 ]; then
    say "PostgreSQL and Qdrant were left running; data and volumes preserved."
  fi
  say "logs kept at $LOG_DIR"
}

on_signal() {
  cleanup
  exit 130
}

trap cleanup EXIT
trap on_signal INT TERM HUP

port_in_use() {
  local host="$1" port="$2"
  if command -v nc >/dev/null 2>&1; then
    nc -z "$host" "$port" >/dev/null 2>&1
    return $?
  fi
  (exec 3<>"/dev/tcp/${host}/${port}") 2>/dev/null
}

backend_healthy() {
  curl -fsS --max-time 2 "$HEALTH_URL" 2>/dev/null | grep -q 'uniboot-ai'
}

frontend_serving() {
  curl -fsS --max-time 2 "$FRONTEND_URL" 2>/dev/null | grep -q '<title>Uniboot AI</title>'
}

env_value() {
  # Read a non-secret setting from the root .env without sourcing it.
  local key="$1" fallback="$2" line=""
  if [ -f "$ROOT_DIR/.env" ]; then
    line="$(grep -E "^${key}=" "$ROOT_DIR/.env" | tail -n 1 || true)"
  fi
  if [ -n "$line" ]; then printf '%s' "${line#*=}"; else printf '%s' "$fallback"; fi
}

wait_until() {
  local desc="$1" timeout="$2" check="$3"
  local deadline=$((SECONDS + timeout))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if "$check"; then return 0; fi
    sleep 1
  done
  warn "timed out waiting for $desc"
  return 1
}

# --- 1. Required tools -------------------------------------------------------
for tool in docker curl npm; do
  command -v "$tool" >/dev/null 2>&1 || die "'$tool' is required but was not found in PATH."
done
docker info >/dev/null 2>&1 || die "Docker is installed but not running. Start Docker Desktop, then retry."
docker compose version >/dev/null 2>&1 || die "'docker compose' is not available. Enable Docker Compose v2."

# --- 2. Required configuration and layout -----------------------------------
[ -f "$ROOT_DIR/docker-compose.yml" ] || die "docker-compose.yml not found in $ROOT_DIR."
[ -f "$ROOT_DIR/.env" ] || die "Root .env is missing (Compose needs POSTGRES_PASSWORD). Copy .env.example to .env and fill it in."
[ -f "$BACKEND_DIR/.env" ] || die "backend/.env is missing. Copy backend/.env.example to backend/.env and configure providers."
[ -x "$UVICORN_BIN" ] || die "Backend virtualenv uvicorn not found at $UVICORN_BIN. Create backend/.venv and install the backend."
grep -q '"dev"' "$FRONTEND_DIR/package.json" 2>/dev/null || die "frontend/package.json has no 'dev' script."
[ -d "$FRONTEND_DIR/node_modules" ] || die "Frontend dependencies are missing. Run: cd frontend && npm install"

docker compose config --quiet >/dev/null 2>&1 \
  || die "Docker Compose configuration is invalid. Check $ROOT_DIR/.env (e.g. POSTGRES_PASSWORD) and docker-compose.yml."

SERVICES="$(docker compose config --services 2>/dev/null)" \
  || die "Could not read Docker Compose services."
for service in postgres qdrant; do
  printf '%s\n' "$SERVICES" | grep -qx "$service" \
    || die "Compose service '$service' is missing. Available: $(printf '%s ' $SERVICES)"
done

POSTGRES_PORT="$(env_value POSTGRES_PORT 5435)"
QDRANT_PORT="$(env_value QDRANT_PORT 6335)"

# --- 3. Backing services -----------------------------------------------------
say "starting PostgreSQL and Qdrant (no recreate, volumes untouched)..."
docker compose up -d --no-recreate postgres qdrant >/dev/null \
  || die "Could not start Compose services. Inspect: docker compose logs postgres qdrant"
STARTED_COMPOSE=1

PG_CONTAINER="$(docker compose ps -q postgres 2>/dev/null || true)"
[ -n "$PG_CONTAINER" ] || die "PostgreSQL container is not running. Inspect: docker compose logs postgres"

pg_healthy() {
  local status
  status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$PG_CONTAINER" 2>/dev/null || true)"
  [ "$status" = "healthy" ] || [ "$status" = "running" ]
}
qdrant_ready() {
  curl -fsS --max-time 2 "http://${BACKEND_HOST}:${QDRANT_PORT}/readyz" >/dev/null 2>&1 \
    || curl -fsS --max-time 2 "http://${BACKEND_HOST}:${QDRANT_PORT}/collections" >/dev/null 2>&1
}

wait_until "PostgreSQL" 90 pg_healthy \
  || die "PostgreSQL did not become healthy. Inspect: docker compose logs postgres"
ok "PostgreSQL ready on ${BACKEND_HOST}:${POSTGRES_PORT}"
wait_until "Qdrant" 90 qdrant_ready \
  || die "Qdrant did not become ready. Inspect: docker compose logs qdrant"
ok "Qdrant ready on ${BACKEND_HOST}:${QDRANT_PORT}"

# --- 4. Backend --------------------------------------------------------------
if port_in_use "$BACKEND_HOST" "$BACKEND_PORT"; then
  backend_healthy || die "Port $BACKEND_PORT is in use by something that is not the Uniboot backend.
Find it with: lsof -nP -iTCP:$BACKEND_PORT -sTCP:LISTEN
Stop that process, or choose another backend port. This launcher never kills unrelated processes."
  ok "backend already running on port $BACKEND_PORT; reusing it"
else
  say "starting backend (uvicorn factory)..."
  ( cd "$BACKEND_DIR" && exec "$UVICORN_BIN" uniboot.main:create_app --factory --reload --port "$BACKEND_PORT" ) \
    >"$BACKEND_LOG" 2>&1 &
  BACKEND_PID=$!
  STARTED_BACKEND=1
  wait_until "backend health endpoint" 90 backend_healthy || {
    tail -n 30 "$BACKEND_LOG" >&2 || true
    die "Backend did not become healthy. See $BACKEND_LOG"
  }
  ok "backend healthy on $BACKEND_URL"
fi

if ! curl -fsS --max-time 5 "$READY_URL" >/dev/null 2>&1; then
  warn "readiness is not 200 yet ($READY_URL)."
  warn "Migrations and ingestion are manual by design; this launcher never runs them."
  warn "If the schema or vectors are missing: cd backend && .venv/bin/alembic upgrade head"
fi

# --- 5. Frontend -------------------------------------------------------------
if port_in_use "$FRONTEND_HOST" "$FRONTEND_PORT"; then
  frontend_serving || die "Port $FRONTEND_PORT is in use by something that is not the Uniboot frontend.
Find it with: lsof -nP -iTCP:$FRONTEND_PORT -sTCP:LISTEN
Stop that process, or choose another frontend port. This launcher never kills unrelated processes."
  ok "frontend already running on port $FRONTEND_PORT; reusing it"
else
  say "starting frontend (npm run dev)..."
  ( cd "$FRONTEND_DIR" && exec npm run dev -- --strictPort ) >"$FRONTEND_LOG" 2>&1 &
  FRONTEND_PID=$!
  STARTED_FRONTEND=1
  wait_until "frontend" 90 frontend_serving || {
    tail -n 30 "$FRONTEND_LOG" >&2 || true
    die "Frontend did not respond. See $FRONTEND_LOG"
  }
  ok "frontend responding on $FRONTEND_URL"
fi

# --- 6. Summary and log streaming -------------------------------------------
printf '\n%sUniboot AI is running%s\n' "$C_GREEN" "$C_OFF"
printf '  Frontend : %s\n' "$FRONTEND_URL"
printf '  Backend  : %s\n' "$BACKEND_URL"
printf '  Health   : %s\n' "$HEALTH_URL"
printf '  Readiness: %s\n\n' "$READY_URL"

if [ "$STARTED_BACKEND" -eq 0 ] && [ "$STARTED_FRONTEND" -eq 0 ]; then
  say "both backend and frontend were already running; nothing to manage"
  exit 0
fi

say "streaming logs; press Ctrl+C to stop the processes this launcher started"
tail -n +1 -F "$BACKEND_LOG" "$FRONTEND_LOG" 2>/dev/null &
TAIL_PID=$!

while :; do
  if [ "$STARTED_BACKEND" -eq 1 ] && ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    warn "backend exited unexpectedly"
    tail -n 20 "$BACKEND_LOG" >&2 || true
    exit 1
  fi
  if [ "$STARTED_FRONTEND" -eq 1 ] && ! kill -0 "$FRONTEND_PID" 2>/dev/null; then
    warn "frontend exited unexpectedly"
    tail -n 20 "$FRONTEND_LOG" >&2 || true
    exit 1
  fi
  sleep 2
done
