#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Verify control-plane services and health endpoint
systemctl is-active --quiet mysql
systemctl is-active --quiet nginx
systemctl is-active --quiet deployease-web
systemctl is-active --quiet deployease-worker

HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1/api/v1/health)
if [[ "${HTTP_CODE}" != "200" ]]; then
  echo "Health check failed with HTTP ${HTTP_CODE}" >&2
  exit 1
fi
echo "DeployEase control-plane health check PASSED (HTTP 200)."
