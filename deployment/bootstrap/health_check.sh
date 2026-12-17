#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent local HTTP health verification
CHECK_URL="${CHECK_URL:-http://127.0.0.1/}"
RETRIES="${RETRIES:-12}"
DELAY_SEC="${DELAY_SEC:-3}"

CODE="000"
for ((i=1; i<=RETRIES; i++)); do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "${CHECK_URL}" || echo "000")
  if [[ "${CODE}" =~ ^[23][0-9][0-9]$ ]]; then
    echo "[SUCCESS] Health check passed (HTTP ${CODE}) on ${CHECK_URL}"
    exit 0
  fi
  echo "[INFO] Waiting for health check (${i}/${RETRIES}, HTTP=${CODE})..."
  sleep "${DELAY_SEC}"
done

echo "[ERROR] Health check failed after ${RETRIES} attempts (last HTTP=${CODE}) on ${CHECK_URL}" >&2
exit 1
