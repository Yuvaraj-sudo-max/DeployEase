#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Apply DB migrations, seed defaults, and restart control-plane services
APP_DIR="/opt/deployease/platform/backend"
VENV_DIR="/opt/deployease/venv"
ENV_FILE="/etc/deployease/deployease.env"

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
