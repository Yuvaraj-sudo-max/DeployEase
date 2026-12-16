#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Configure systemd services for DeployEase Web (Gunicorn) and Worker
APP_DIR="/opt/deployease/platform/backend"
VENV_DIR="/opt/deployease/venv"
ENV_FILE="/etc/deployease/deployease.env"

mkdir -p /etc/deployease /var/log/deployease
chmod 750 /etc/deployease

cat > /etc/systemd/system/deployease-web.service <<EOF
[Unit]
Description=DeployEase Control Plane Web Service (Gunicorn)
After=network.target mysql.service

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/gunicorn --workers 3 --bind 127.0.0.1:8000 --timeout 60 wsgi:app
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
echo "Systemd services and logrotate configured."
