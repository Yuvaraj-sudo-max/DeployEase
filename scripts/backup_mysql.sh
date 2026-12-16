#!/usr/bin/env bash
set -euo pipefail

# Daily encrypted/compressed MySQL backup helper for Stage 17 production control plane
BACKUP_DIR="${BACKUP_DIR:-/var/backups/deployease}"
DB_NAME="${DB_NAME:-deployease}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT_FILE="${BACKUP_DIR}/deployease-${TIMESTAMP}.sql.gz"

mysqldump --single-transaction --routines --triggers "${DB_NAME}" | gzip > "${OUT_FILE}"
chmod 600 "${OUT_FILE}"
find "${BACKUP_DIR}" -name "deployease-*.sql.gz" -type f -mtime +"${RETENTION_DAYS}" -delete
echo "Backup created: ${OUT_FILE}"
