#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Node.js (PM2/systemd + Nginx)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
APP_PORT="${APP_PORT:?APP_PORT must be configured explicitly (e.g. 3000)}"
ENTRY_POINT="${ENTRY_POINT:-}"
BUILD_COMMAND="${BUILD_COMMAND:-}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"
bash "${BOOTSTRAP_DIR}/install_nodejs.sh"
bash "${BOOTSTRAP_DIR}/install_nginx.sh"
bash "${BOOTSTRAP_DIR}/configure_application.sh"

RELEASE_DIR="/opt/deployease/apps/${APP_SLUG}/releases/${DEPLOYMENT_ID}"
CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"

cd "${RELEASE_DIR}"
if [[ -f "package-lock.json" ]]; then
  sudo -u deployease npm ci --omit=dev
else
  sudo -u deployease npm install --omit=dev
fi

if [[ -n "${BUILD_COMMAND}" ]]; then
  sudo -u deployease bash -lc "cd '${RELEASE_DIR}' && ${BUILD_COMMAND}"
fi

set -a
# shellcheck disable=SC1090
[[ -f "${ENV_FILE}" ]] && source "${ENV_FILE}"
export PORT="${APP_PORT}"
set +a

if [[ -n "${ENTRY_POINT}" ]]; then
  EXEC_CMD="/usr/bin/env PORT=${APP_PORT} /usr/bin/node ${CURRENT_DIR}/${ENTRY_POINT}"
else
  EXEC_CMD="/usr/bin/env PORT=${APP_PORT} /usr/bin/npm start"
fi

APP_SLUG="${APP_SLUG}" EXEC_START="${EXEC_CMD}" bash "${BOOTSTRAP_DIR}/configure_systemd.sh"

NGINX_CONF="/etc/nginx/sites-available/deployease-${APP_SLUG}"
cat > "${NGINX_CONF}" <<EOF
server {
    listen 80;
    server_name _;

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
        proxy_cache_bypass \$http_upgrade;
    }
}
EOF
ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/deployease-${APP_SLUG}"
nginx -t
systemctl restart nginx

CHECK_URL="http://127.0.0.1/" bash "${BOOTSTRAP_DIR}/health_check.sh"
echo "[SUCCESS] Node.js deployment complete for ${APP_SLUG}"
