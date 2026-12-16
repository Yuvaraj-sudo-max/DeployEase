#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Python Flask (Nginx + Gunicorn + systemd)
# Required env: APP_SLUG, DEPLOYMENT_ID, REPO_URL, BRANCH_NAME, APP_PORT, ENTRY_POINT

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../scripts/common.sh
source "${SCRIPT_DIR}/../../scripts/common.sh"

APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
REPO_URL="${REPO_URL:?REPO_URL is required}"
BRANCH_NAME="${BRANCH_NAME:-main}"
APP_PORT="${APP_PORT:-5000}"
ENTRY_POINT="${ENTRY_POINT:-app:app}"
WORKERS="${GUNICORN_WORKERS:-2}"

log_info "Starting Python Flask deployment for ${APP_SLUG} (deployment ${DEPLOYMENT_ID})"

ensure_apt_packages python3 python3-pip python3-venv nginx git curl

RELEASE_DIR="$(prepare_release_dirs "${APP_SLUG}" "${DEPLOYMENT_ID}")"
clone_branch_to_release "${REPO_URL}" "${BRANCH_NAME}" "${RELEASE_DIR}" "${GITHUB_AUTH_HEADER:-}"

VENV_DIR="${RELEASE_DIR}/.venv"
if [[ ! -d "${VENV_DIR}" ]]; then
  python3 -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip -q
if [[ -f "${RELEASE_DIR}/requirements.txt" ]]; then
  "${VENV_DIR}/bin/pip" install -r "${RELEASE_DIR}/requirements.txt" -q
fi
"${VENV_DIR}/bin/pip" install gunicorn -q

activate_release_symlink "${APP_SLUG}" "${DEPLOYMENT_ID}"

CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"
touch "${ENV_FILE}"
chmod 600 "${ENV_FILE}"

SERVICE_NAME="deployease-${APP_SLUG}"
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=DeployEase Flask Service (${APP_SLUG})
After=network.target

[Service]
Type=simple
WorkingDirectory=${CURRENT_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${CURRENT_DIR}/.venv/bin/gunicorn --workers ${WORKERS} --bind 127.0.0.1:${APP_PORT} ${ENTRY_POINT}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

NGINX_CONF="/etc/nginx/sites-available/${SERVICE_NAME}"
cat > "${NGINX_CONF}" <<EOF
server {
    listen 80;
    server_name _;

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF

rm -f /etc/nginx/sites-enabled/default
ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/${SERVICE_NAME}"
nginx -t
systemctl enable nginx
systemctl restart nginx

verify_local_http "http://127.0.0.1/" 12 2
log_success "Flask deployment complete for ${APP_SLUG}"
