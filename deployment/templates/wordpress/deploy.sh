#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: WordPress (Apache + PHP + Explicit DB Configuration)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
APP_PORT="${APP_PORT:-80}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"
bash "${BOOTSTRAP_DIR}/install_php.sh"
bash "${BOOTSTRAP_DIR}/install_apache.sh"
bash "${BOOTSTRAP_DIR}/configure_application.sh"

RELEASE_DIR="/opt/deployease/apps/${APP_SLUG}/releases/${DEPLOYMENT_ID}"
CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

if [[ ! -f "${RELEASE_DIR}/wp-load.php" ]]; then
  echo "[INFO] Downloading official WordPress core..."
  curl -fsSL https://wordpress.org/latest.tar.gz -o /tmp/wordpress.tar.gz
  tar -xzf /tmp/wordpress.tar.gz -C /tmp/
  cp -rn /tmp/wordpress/* "${RELEASE_DIR}/"
  rm -rf /tmp/wordpress /tmp/wordpress.tar.gz
fi

if [[ ! -f "${RELEASE_DIR}/wp-config.php" && -f "${RELEASE_DIR}/wp-config-sample.php" ]]; then
  : "${WORDPRESS_DB_NAME:?WORDPRESS_DB_NAME must be explicitly configured}"
  : "${WORDPRESS_DB_USER:?WORDPRESS_DB_USER must be explicitly configured}"
  : "${WORDPRESS_DB_PASSWORD:?WORDPRESS_DB_PASSWORD must be explicitly configured}"
  : "${WORDPRESS_DB_HOST:?WORDPRESS_DB_HOST must be explicitly configured}"
  cp "${RELEASE_DIR}/wp-config-sample.php" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/database_name_here/${WORDPRESS_DB_NAME}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/username_here/${WORDPRESS_DB_USER}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/password_here/${WORDPRESS_DB_PASSWORD}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/localhost/${WORDPRESS_DB_HOST}/g" "${RELEASE_DIR}/wp-config.php"
fi

chown -R www-data:www-data "${RELEASE_DIR}"
find "${RELEASE_DIR}" -type d -exec chmod 755 {} \;
find "${RELEASE_DIR}" -type f -exec chmod 644 {} \;

VHOST="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
cat > "${VHOST}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${CURRENT_DIR}
    <Directory ${CURRENT_DIR}>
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
echo "[SUCCESS] WordPress deployment complete for ${APP_SLUG}"
