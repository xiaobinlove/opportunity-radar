#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

PG_USER="${POSTGRES_USER:-radar}"
PG_DB="${POSTGRES_DB:-opportunity_radar}"
BACKUP_DIR="${ROOT_DIR}/backups"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_FILE="${BACKUP_DIR}/opportunity_radar_${TIMESTAMP}.sql.gz"

echo "[backup_db] Backing up database '${PG_DB}' to ${BACKUP_FILE}..."
docker compose exec -T postgres pg_dump -U "$PG_USER" -d "$PG_DB" | gzip > "$BACKUP_FILE"

echo "[backup_db] Pruning backups older than ${RETENTION_DAYS} days..."
find "$BACKUP_DIR" -type f -name "opportunity_radar_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete

echo "[backup_db] Done."
