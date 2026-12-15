#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH_HOST="${SSH_HOST:-md}"
REMOTE_DIR="${REMOTE_DIR:-/opt/opportunity-radar}"
MODE="git"
SERVICE="all"
RUN_MIGRATIONS=false
PUSH_FIRST=false
DRY_RUN=false
BRANCH="${DEPLOY_BRANCH:-main}"

usage() {
  cat <<'EOF'
Usage: ./scripts/deploy_vps.sh [options]

Options:
  --mode <git|sync>        Deploy via remote git pull (default: git) or local rsync
  --service <all|web|api|bot>
                           Target service(s) to rebuild and restart (default: all)
  --migrate                Apply idempotent SQL migrations (backend/db/migrations/*.sql)
  --push                   In git mode, push local branch to origin before remote pull
  --host <ssh-host>        SSH host alias (default: $SSH_HOST or "md")
  --dir <remote-dir>       Remote repo directory (default: $REMOTE_DIR or "/opt/opportunity-radar")
  --dry-run                Print planned actions without executing remote changes
  -h, --help               Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      MODE="${2:-}"
      shift 2
      ;;
    --service)
      SERVICE="${2:-}"
      shift 2
      ;;
    --migrate)
      RUN_MIGRATIONS=true
      shift
      ;;
    --push)
      PUSH_FIRST=true
      shift
      ;;
    --host)
      SSH_HOST="${2:-}"
      shift 2
      ;;
    --dir)
      REMOTE_DIR="${2:-}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ "$MODE" != "git" && "$MODE" != "sync" ]]; then
  echo "Invalid --mode: $MODE (expected 'git' or 'sync')" >&2
  exit 1
fi

if [[ "$SERVICE" != "all" && "$SERVICE" != "web" && "$SERVICE" != "api" && "$SERVICE" != "bot" ]]; then
  echo "Invalid --service: $SERVICE (expected 'all', 'web', 'api', or 'bot')" >&2
  exit 1
fi

APP_VERSION="2.4.1"
if [[ -f "$ROOT_DIR/VERSION" ]]; then
  APP_VERSION="$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")"
fi
GIT_SHA="$(git -C "$ROOT_DIR" rev-parse --short HEAD 2>/dev/null || echo "")"

echo "==> Opportunity Radar VPS Deploy"
echo "    Host:    $SSH_HOST:$REMOTE_DIR"
echo "    Mode:    $MODE (service: $SERVICE)"
echo "    Version: v$APP_VERSION ${GIT_SHA:+($GIT_SHA)}"

if ! ssh -o BatchMode=yes -o ConnectTimeout=8 "$SSH_HOST" "test -d '$REMOTE_DIR'" >/dev/null 2>&1; then
  echo "ERROR: Cannot reach $SSH_HOST or remote directory $REMOTE_DIR does not exist." >&2
  exit 1
fi

if [[ "$MODE" == "git" ]]; then
  if [[ "$PUSH_FIRST" == true ]]; then
    if [[ -n "$(git -C "$ROOT_DIR" status --porcelain)" ]]; then
      echo "ERROR: Local working tree has uncommitted changes; commit before --push or use --mode sync." >&2
      exit 1
    fi
    echo "==> Pushing local $BRANCH to origin..."
    if [[ "$DRY_RUN" == false ]]; then
      git -C "$ROOT_DIR" push origin "$BRANCH"
    fi
  fi

  echo "==> Updating remote git repository ($BRANCH)..."
  REMOTE_SYNC_CMD="cd '$REMOTE_DIR' && git fetch origin '$BRANCH' && git pull --ff-only origin '$BRANCH'"
  if [[ "$DRY_RUN" == true ]]; then
    echo "[dry-run] ssh $SSH_HOST \"$REMOTE_SYNC_CMD\""
  else
    ssh "$SSH_HOST" "$REMOTE_SYNC_CMD"
  fi
else
  echo "==> Syncing local workspace to $SSH_HOST:$REMOTE_DIR via rsync..."
  RSYNC_ARGS=(
    -az --delete
    --exclude ".git"
    --exclude ".env"
    --exclude ".env.*"
    --exclude "docker-compose.override.yml"
    --exclude "backups"
    --exclude "node_modules"
    --exclude ".next"
    --exclude ".venv"
    --exclude "__pycache__"
    --exclude ".pytest_cache"
    --exclude "*.pyc"
    --exclude "*.tsbuildinfo"
    --exclude ".DS_Store"
  )
  if [[ "$DRY_RUN" == true ]]; then
    RSYNC_ARGS+=(--dry-run)
  fi
  rsync "${RSYNC_ARGS[@]}" "$ROOT_DIR/" "$SSH_HOST:$REMOTE_DIR/"
fi

BUILD_CMDS=()
case "$SERVICE" in
  all)
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' api")
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' bot")
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' --build-arg GIT_SHA='$GIT_SHA' web")
    ;;
  web)
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' --build-arg GIT_SHA='$GIT_SHA' web")
    ;;
  api)
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' api")
    ;;
  bot)
    BUILD_CMDS+=("docker compose --profile app build --build-arg APP_VERSION='$APP_VERSION' bot")
    ;;
esac

REMOTE_DEPLOY_SCRIPT="set -euo pipefail
cd '$REMOTE_DIR'
"

for cmd in "${BUILD_CMDS[@]}"; do
  REMOTE_DEPLOY_SCRIPT+="$cmd
"
done

if [[ "$RUN_MIGRATIONS" == true ]]; then
  REMOTE_DEPLOY_SCRIPT+="echo '==> Running SQL migrations...'
for sql in backend/db/migrations/*.sql; do
  echo \"  applying \$sql\"
  docker exec -i opportunity_radar_postgres psql -U \"\${POSTGRES_USER:-radar}\" -d \"\${POSTGRES_DB:-opportunity_radar}\" < \"\$sql\"
done
"
fi

if [[ "$SERVICE" == "all" ]]; then
  REMOTE_DEPLOY_SCRIPT+="docker compose --profile app up -d
"
elif [[ "$SERVICE" == "web" ]]; then
  REMOTE_DEPLOY_SCRIPT+="docker compose --profile app up -d --no-deps web
"
elif [[ "$SERVICE" == "api" ]]; then
  REMOTE_DEPLOY_SCRIPT+="docker compose --profile app up -d --no-deps api
"
elif [[ "$SERVICE" == "bot" ]]; then
  REMOTE_DEPLOY_SCRIPT+="docker compose --profile app up -d --no-deps bot
"
fi

REMOTE_DEPLOY_SCRIPT+="echo '==> Waiting for services to become healthy...'
for i in \$(seq 1 30); do
  api_ok=true
  web_ok=true
  if [[ '$SERVICE' == 'all' || '$SERVICE' == 'api' ]]; then
    if ! curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
      api_ok=false
    fi
  fi
  if [[ '$SERVICE' == 'all' || '$SERVICE' == 'web' ]]; then
    if ! curl -fsS -o /dev/null http://127.0.0.1:3000/login 2>&1; then
      web_ok=false
    fi
  fi
  if [[ \"\$api_ok\" == true && \"\$web_ok\" == true ]]; then
    break
  fi
  sleep 2
done
docker compose --profile app ps
curl -fsS http://127.0.0.1:8000/health || true
echo ''
"

echo "==> Building and restarting service(s): $SERVICE..."
if [[ "$DRY_RUN" == true ]]; then
  echo "[dry-run] Would run on $SSH_HOST:"
  echo "$REMOTE_DEPLOY_SCRIPT"
else
  ssh "$SSH_HOST" bash -s <<<"$REMOTE_DEPLOY_SCRIPT"
fi

echo "==> Deploy finished (v$APP_VERSION ${GIT_SHA:+($GIT_SHA)})."
