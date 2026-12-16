#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Install Python virtualenv and Gunicorn
APP_DIR="/opt/deployease/platform"
VENV_DIR="/opt/deployease/venv"

python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/backend/requirements.txt"
echo "Virtualenv and Gunicorn configured at ${VENV_DIR}."
