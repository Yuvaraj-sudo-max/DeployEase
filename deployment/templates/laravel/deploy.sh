#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Laravel (Apache + PHP + Composer)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
APP_PORT="${APP_PORT:-80}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"
bash "${BOOTSTRAP_DIR}/install_php.sh"
bash "${BOOTSTRAP_DIR}/install_composer.sh"
bash "${BOOTSTRAP_DIR}/install_apache.sh"
bash "${BOOTSTRAP_DIR}/configure_application.sh"

RELEASE_DIR="/opt/deployease/apps/${APP_SLUG}/releases/${DEPLOYMENT_ID}"
CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
SHARED_ENV="/opt/deployease/apps/${APP_SLUG}/shared/.env"

if [[ -f "${SHARED_ENV}" ]]; then
  cp "${SHARED_ENV}" "${RELEASE_DIR}/.env"
elif [[ -f "${RELEASE_DIR}/.env.example" ]]; then
  cp "${RELEASE_DIR}/.env.example" "${RELEASE_DIR}/.env"
fi

sudo -u deployease composer install --working-dir="${RELEASE_DIR}" --no-dev --optimize-autoloader --no-interaction

if [[ -f "${RELEASE_DIR}/.env" ]] && ! grep -q "^APP_KEY=base64:" "${RELEASE_DIR}/.env"; then
  sudo -u deployease php "${RELEASE_DIR}/artisan" key:generate --force
fi

if [[ "${RUN_MIGRATIONS:-false}" == "true" ]]; then
  if ! grep -q "^DB_HOST=" "${RELEASE_DIR}/.env"; then
    echo "[ERROR] RUN_MIGRATIONS=true requires explicit DB_HOST configuration in .env" >&2
    exit 1
  fi
  sudo -u deployease php "${RELEASE_DIR}/artisan" migrate --force
fi

chown -R deployease:www-data "${RELEASE_DIR}"
chmod -R 775 "${RELEASE_DIR}/storage" "${RELEASE_DIR}/bootstrap/cache"

VHOST="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
cat > "${VHOST}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${CURRENT_DIR}/public
    <Directory ${CURRENT_DIR}/public>
        Options -Indexes +FollowSymLinks
        AllowOverride All
        Require all granted
    </Directory>
    ErrorLog /var/log/deployease/${APP_SLUG}-apache-error.log
    CustomLog /var/log/deployease/${APP_SLUG}-apache-access.log combined
</VirtualHost>
EOF
a2ensite "deployease-${APP_SLUG}.conf" >/dev/null
apache2ctl configtest
systemctl restart apache2

CHECK_URL="http://127.0.0.1:${APP_PORT}/" bash "${BOOTSTRAP_DIR}/health_check.sh"
echo "[SUCCESS] Laravel deployment complete for ${APP_SLUG}"
