#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: PHP (Apache + PHP + MySQL Client)
# Required env: APP_SLUG, DEPLOYMENT_ID, REPO_URL, BRANCH_NAME
# Optional env: DOCUMENT_ROOT (default "."), APP_PORT (default 80), GITHUB_AUTH_HEADER

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../scripts/common.sh
source "${SCRIPT_DIR}/../../scripts/common.sh"

APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
REPO_URL="${REPO_URL:?REPO_URL is required}"
BRANCH_NAME="${BRANCH_NAME:-main}"
DOCUMENT_ROOT_REL="${DOCUMENT_ROOT:-.}"
APP_PORT="${APP_PORT:-80}"

log_info "Starting PHP deployment for ${APP_SLUG} (deployment ${DEPLOYMENT_ID})"

ensure_apt_packages apache2 php libapache2-mod-php php-mysql php-curl php-mbstring php-xml php-zip git mysql-client curl

RELEASE_DIR="$(prepare_release_dirs "${APP_SLUG}" "${DEPLOYMENT_ID}")"
clone_branch_to_release "${REPO_URL}" "${BRANCH_NAME}" "${RELEASE_DIR}" "${GITHUB_AUTH_HEADER:-}"

if [[ -f "/opt/deployease/apps/${APP_SLUG}/shared/.env" ]]; then
  ln -sfn "/opt/deployease/apps/${APP_SLUG}/shared/.env" "${RELEASE_DIR}/.env"
fi

activate_release_symlink "${APP_SLUG}" "${DEPLOYMENT_ID}"

DOC_ROOT="/opt/deployease/apps/${APP_SLUG}/current"
if [[ "${DOCUMENT_ROOT_REL}" != "." ]]; then
  DOC_ROOT="${DOC_ROOT}/${DOCUMENT_ROOT_REL}"
fi

chown -R www-data:www-data "/opt/deployease/apps/${APP_SLUG}"
chmod -R 755 "/opt/deployease/apps/${APP_SLUG}"

VHOST_CONF="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
cat > "${VHOST_CONF}" <<EOF
<VirtualHost *:${APP_PORT}>
    ServerAdmin webmaster@localhost
    DocumentRoot ${DOC_ROOT}

    <Directory ${DOC_ROOT}>
        Options Indexes FollowSymLinks
        AllowOverride All
        Require all granted
    </Directory>

    ErrorLog \${APACHE_LOG_DIR}/${APP_SLUG}-error.log
    CustomLog \${APACHE_LOG_DIR}/${APP_SLUG}-access.log combined
</VirtualHost>
EOF

a2enmod rewrite >/dev/null
a2dissite 000-default.conf >/dev/null 2>&1 || true
a2ensite "deployease-${APP_SLUG}.conf" >/dev/null
apache2ctl configtest
systemctl enable apache2
systemctl restart apache2

verify_local_http "http://127.0.0.1:${APP_PORT}/" 8 2
log_success "PHP deployment complete for ${APP_SLUG}"
