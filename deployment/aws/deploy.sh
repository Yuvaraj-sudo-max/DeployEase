#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Detect IMDSv2 Control-Plane Instance ID, migrate DB, seed defaults, restart services
APP_DIR="/opt/deployease/platform/backend"
VENV_DIR="/opt/deployease/venv"
ENV_FILE="/etc/deployease/deployease.env"

# Auto-populate CONTROL_PLANE_INSTANCE_ID via IMDSv2 so self-protection guard is always armed on EC2
if ! grep -q "^CONTROL_PLANE_INSTANCE_ID=i-" "${ENV_FILE}" 2>/dev/null; then
  IMDS_TOKEN=$(curl -sS -m 2 -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 60" || true)
  if [[ -n "${IMDS_TOKEN}" ]]; then
    CP_ID=$(curl -sS -m 2 -H "X-aws-ec2-metadata-token: ${IMDS_TOKEN}" \
      "http://169.254.169.254/latest/meta-data/instance-id" || true)
    if [[ "${CP_ID}" == i-* ]]; then
      sed -i '/^CONTROL_PLANE_INSTANCE_ID=/d' "${ENV_FILE}" 2>/dev/null || true
      echo "CONTROL_PLANE_INSTANCE_ID=${CP_ID}" >> "${ENV_FILE}"
      echo "Armed CONTROL_PLANE_INSTANCE_ID=${CP_ID} via IMDSv2."
    fi
  fi
fi

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

cd "${APP_DIR}"
export FLASK_APP=wsgi.py
"${VENV_DIR}/bin/flask" db upgrade
"${VENV_DIR}/bin/flask" seed-defaults

systemctl restart deployease-web deployease-worker nginx
echo "DeployEase control-plane deployment complete."
