#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Laravel (Apache + PHP + Composer)
# Required env: APP_SLUG, DEPLOYMENT_ID, REPO_URL, BRANCH_NAME

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../scripts/common.sh
source "${SCRIPT_DIR}/../../scripts/common.sh"

APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
REPO_URL="${REPO_URL:?REPO_URL is required}"
BRANCH_NAME="${BRANCH_NAME:-main}"
APP_PORT="${APP_PORT:-80}"

log_info "Starting Laravel deployment for ${APP_SLUG} (deployment ${DEPLOYMENT_ID})"

ensure_apt_packages apache2 php libapache2-mod-php php-mysql php-curl php-mbstring php-xml php-zip php-bcmath php-intl unzip git curl

if ! command -v composer >/dev/null 2>&1; then
  log_info "Installing Composer globally..."
  curl -sS https://getcomposer.org/installer -o /tmp/composer-setup.php
  php /tmp/composer-setup.php --install-dir=/usr/local/bin --filename=composer
  rm -f /tmp/composer-setup.php
fi

RELEASE_DIR="$(prepare_release_dirs "${APP_SLUG}" "${DEPLOYMENT_ID}")"
clone_branch_to_release "${REPO_URL}" "${BRANCH_NAME}" "${RELEASE_DIR}" "${GITHUB_AUTH_HEADER:-}"

SHARED_ENV="/opt/deployease/apps/${APP_SLUG}/shared/.env"
if [[ -f "${SHARED_ENV}" ]]; then
  cp "${SHARED_ENV}" "${RELEASE_DIR}/.env"
elif [[ -f "${RELEASE_DIR}/.env.example" ]]; then
  cp "${RELEASE_DIR}/.env.example" "${RELEASE_DIR}/.env"
fi

log_info "Installing Composer production dependencies..."
COMPOSER_ALLOW_SUPERUSER=1 composer install --working-dir="${RELEASE_DIR}" --no-dev --optimize-autoloader --no-interaction

if [[ -f "${RELEASE_DIR}/.env" ]] && ! grep -q "^APP_KEY=base64:" "${RELEASE_DIR}/.env"; then
  php "${RELEASE_DIR}/artisan" key:generate --force
fi

if [[ "${RUN_MIGRATIONS:-false}" == "true" ]]; then
  php "${RELEASE_DIR}/artisan" migrate --force
fi

php "${RELEASE_DIR}/artisan" config:cache || true
php "${RELEASE_DIR}/artisan" route:cache || true

activate_release_symlink "${APP_SLUG}" "${DEPLOYMENT_ID}"

CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
chown -R www-data:www-data "/opt/deployease/apps/${APP_SLUG}"
chmod -R 775 "${RELEASE_DIR}/storage" "${RELEASE_DIR}/bootstrap/cache"

VHOST_CONF="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
cat > "${VHOST_CONF}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${CURRENT_DIR}/public

    <Directory ${CURRENT_DIR}/public>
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

verify_local_http "http://127.0.0.1:${APP_PORT}/" 10 2
log_success "Laravel deployment complete for ${APP_SLUG}"
