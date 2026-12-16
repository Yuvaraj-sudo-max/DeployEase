#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: WordPress (Apache + PHP + Configured DB Connection)
# Required env: APP_SLUG, DEPLOYMENT_ID, REPO_URL, BRANCH_NAME

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../scripts/common.sh
source "${SCRIPT_DIR}/../../scripts/common.sh"

APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
REPO_URL="${REPO_URL:?REPO_URL is required}"
BRANCH_NAME="${BRANCH_NAME:-main}"
APP_PORT="${APP_PORT:-80}"

log_info "Starting WordPress deployment for ${APP_SLUG} (deployment ${DEPLOYMENT_ID})"

ensure_apt_packages apache2 php libapache2-mod-php php-mysql php-gd php-curl php-mbstring php-xml php-zip php-intl mysql-client git curl tar

RELEASE_DIR="$(prepare_release_dirs "${APP_SLUG}" "${DEPLOYMENT_ID}")"
clone_branch_to_release "${REPO_URL}" "${BRANCH_NAME}" "${RELEASE_DIR}" "${GITHUB_AUTH_HEADER:-}"

if [[ ! -f "${RELEASE_DIR}/wp-load.php" ]]; then
  log_info "Downloading official WordPress core..."
  curl -fsSL https://wordpress.org/latest.tar.gz -o /tmp/wordpress.tar.gz
  tar -xzf /tmp/wordpress.tar.gz -C /tmp/
  cp -rn /tmp/wordpress/* "${RELEASE_DIR}/"
  rm -rf /tmp/wordpress /tmp/wordpress.tar.gz
fi

ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"
if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

if [[ "${WORDPRESS_INIT_LOCAL_DB:-false}" == "true" ]]; then
  ensure_apt_packages mysql-server
  systemctl enable mysql
  systemctl start mysql
  DB_NAME="${WORDPRESS_DB_NAME:-wordpress}"
  DB_USER="${WORDPRESS_DB_USER:-wp_user}"
  DB_PASS="${WORDPRESS_DB_PASSWORD:?WORDPRESS_DB_PASSWORD required for local DB init}"
  mysql -e "CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\`; CREATE USER IF NOT EXISTS '${DB_USER}'@'localhost' IDENTIFIED BY '${DB_PASS}'; GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO '${DB_USER}'@'localhost'; FLUSH PRIVILEGES;"
fi

if [[ ! -f "${RELEASE_DIR}/wp-config.php" && -f "${RELEASE_DIR}/wp-config-sample.php" ]]; then
  cp "${RELEASE_DIR}/wp-config-sample.php" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/database_name_here/${WORDPRESS_DB_NAME:-wordpress}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/username_here/${WORDPRESS_DB_USER:-wp_user}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/password_here/${WORDPRESS_DB_PASSWORD:-}/g" "${RELEASE_DIR}/wp-config.php"
  sed -i "s/localhost/${WORDPRESS_DB_HOST:-localhost}/g" "${RELEASE_DIR}/wp-config.php"
fi

activate_release_symlink "${APP_SLUG}" "${DEPLOYMENT_ID}"

CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
chown -R www-data:www-data "/opt/deployease/apps/${APP_SLUG}"
find "${RELEASE_DIR}" -type d -exec chmod 755 {} \;
find "${RELEASE_DIR}" -type f -exec chmod 644 {} \;

VHOST_CONF="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
cat > "${VHOST_CONF}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${CURRENT_DIR}

    <Directory ${CURRENT_DIR}>
        Options FollowSymLinks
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
log_success "WordPress deployment complete for ${APP_SLUG}"
