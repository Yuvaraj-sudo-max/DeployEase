#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Node.js (Nginx + PM2)
# Required env: APP_SLUG, DEPLOYMENT_ID, REPO_URL, BRANCH_NAME, APP_PORT

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../scripts/common.sh
source "${SCRIPT_DIR}/../../scripts/common.sh"

APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
REPO_URL="${REPO_URL:?REPO_URL is required}"
BRANCH_NAME="${BRANCH_NAME:-main}"
APP_PORT="${APP_PORT:-3000}"
ENTRY_POINT="${ENTRY_POINT:-}"
NODE_MAJOR="${NODE_MAJOR:-20}"

log_info "Starting Node.js deployment for ${APP_SLUG} (deployment ${DEPLOYMENT_ID})"

ensure_apt_packages curl ca-certificates gnupg nginx git

if ! command -v node >/dev/null 2>&1; then
  log_info "Installing Node.js ${NODE_MAJOR}.x LTS..."
  curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash -
  apt-get install -y -qq nodejs
fi

if ! command -v pm2 >/dev/null 2>&1; then
  npm install -g pm2
fi

RELEASE_DIR="$(prepare_release_dirs "${APP_SLUG}" "${DEPLOYMENT_ID}")"
clone_branch_to_release "${REPO_URL}" "${BRANCH_NAME}" "${RELEASE_DIR}" "${GITHUB_AUTH_HEADER:-}"

cd "${RELEASE_DIR}"
if [[ -f "package-lock.json" ]]; then
  npm ci --omit=dev
else
  npm install --omit=dev
fi

activate_release_symlink "${APP_SLUG}" "${DEPLOYMENT_ID}"

CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"
touch "${ENV_FILE}"
chmod 600 "${ENV_FILE}"

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
export PORT="${APP_PORT}"
set +a

PM2_NAME="deployease-${APP_SLUG}"
pm2 delete "${PM2_NAME}" >/dev/null 2>&1 || true

if [[ -n "${ENTRY_POINT}" ]]; then
  pm2 start "${CURRENT_DIR}/${ENTRY_POINT}" --name "${PM2_NAME}" --cwd "${CURRENT_DIR}"
else
  pm2 start npm --name "${PM2_NAME}" --cwd "${CURRENT_DIR}" -- start
fi
pm2 save
pm2 startup systemd -u root --hp /root >/dev/null 2>&1 || true

NGINX_CONF="/etc/nginx/sites-available/${PM2_NAME}"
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

rm -f /etc/nginx/sites-enabled/default
ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/${PM2_NAME}"
nginx -t
systemctl enable nginx
systemctl restart nginx

verify_local_http "http://127.0.0.1/" 12 2
log_success "Node.js deployment complete for ${APP_SLUG}"
