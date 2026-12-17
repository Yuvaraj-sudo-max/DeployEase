#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Configure systemd services, least-privilege service user, and logrotate
APP_DIR="/opt/deployease/platform/backend"
VENV_DIR="/opt/deployease/venv"
ENV_FILE="/etc/deployease/deployease.env"

if ! id -u deployease >/dev/null 2>&1; then
  useradd --system --create-home --shell /bin/bash deployease
fi

mkdir -p /etc/deployease /var/log/deployease /opt/deployease
chown -R deployease:deployease /opt/deployease /var/log/deployease
chmod 750 /etc/deployease
if [[ -f "${ENV_FILE}" ]]; then
  chown root:deployease "${ENV_FILE}"
  chmod 640 "${ENV_FILE}"
fi

cat > /etc/systemd/system/deployease-web.service <<EOF
[Unit]
Description=DeployEase Control Plane Web Service (Gunicorn)
After=network.target mysql.service

[Service]
Type=simple
User=deployease
Group=deployease
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/gunicorn --workers 3 --bind 127.0.0.1:8000 --timeout 120 wsgi:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/deployease-worker.service <<EOF
[Unit]
Description=DeployEase Background Deployment & Monitoring Worker
After=network.target mysql.service

[Service]
Type=simple
User=deployease
Group=deployease
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/python worker.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/logrotate.d/deployease <<EOF
/var/log/deployease/*.log {
    daily
    missingok
    rotate 14
    compress
    notifempty
    copytruncate
}
EOF

systemctl daemon-reload
systemctl enable deployease-web deployease-worker
echo "Systemd services (deployease-web, deployease-worker) and logrotate configured."
