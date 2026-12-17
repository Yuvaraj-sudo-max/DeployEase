#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Configure hardened systemd service running as restricted 'deployease' user
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
EXEC_START="${EXEC_START:?EXEC_START is required}"
RUN_USER="${RUN_USER:-deployease}"

APP_BASE="/opt/deployease/apps/${APP_SLUG}"
CURRENT_DIR="${APP_BASE}/current"
ENV_FILE="${APP_BASE}/shared/.env"
SERVICE_NAME="deployease-${APP_SLUG}"

touch "${ENV_FILE}"
chown "${RUN_USER}:${RUN_USER}" "${ENV_FILE}"
chmod 600 "${ENV_FILE}"

cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=DeployEase Managed Application (${APP_SLUG})
After=network.target

[Service]
Type=simple
User=${RUN_USER}
Group=${RUN_USER}
WorkingDirectory=${CURRENT_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${EXEC_START}
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
StandardOutput=append:/var/log/deployease/${APP_SLUG}.log
StandardError=append:/var/log/deployease/${APP_SLUG}.error.log

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"
echo "[SUCCESS] Systemd service ${SERVICE_NAME} started as user ${RUN_USER}."
