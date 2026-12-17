#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: PHP (Apache or Nginx + PHP-FPM)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
WEB_SERVER="${WEB_SERVER:-apache}"
APP_PORT="${APP_PORT:-80}"
DOCUMENT_ROOT_REL="${DOCUMENT_ROOT:-.}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"
bash "${BOOTSTRAP_DIR}/install_php.sh"

if [[ "${WEB_SERVER}" == "nginx" ]]; then
  bash "${BOOTSTRAP_DIR}/install_nginx.sh"
else
  bash "${BOOTSTRAP_DIR}/install_apache.sh"
fi

bash "${BOOTSTRAP_DIR}/configure_application.sh"

CURRENT_DIR="/opt/deployease/apps/${APP_SLUG}/current"
DOC_ROOT="${CURRENT_DIR}"
if [[ "${DOCUMENT_ROOT_REL}" != "." ]]; then
  DOC_ROOT="${CURRENT_DIR}/${DOCUMENT_ROOT_REL}"
fi

if [[ -f "/opt/deployease/apps/${APP_SLUG}/shared/.env" ]]; then
  ln -sfn "/opt/deployease/apps/${APP_SLUG}/shared/.env" "${CURRENT_DIR}/.env"
fi

if [[ "${WEB_SERVER}" == "nginx" ]]; then
  PHP_SOCK=$(find /run/php -name "php*-fpm.sock" | head -n 1 || true)
  NGINX_CONF="/etc/nginx/sites-available/deployease-${APP_SLUG}"
  cat > "${NGINX_CONF}" <<EOF
server {
    listen ${APP_PORT};
    server_name _;
    root ${DOC_ROOT};
    index index.php index.html;

    location / {
        try_files \$uri \$uri/ /index.php?\$query_string;
    }

    location ~ \.php$ {
        include snippets/fastcgi-php.conf;
        fastcgi_pass unix:${PHP_SOCK:-/run/php/php8.3-fpm.sock};
    }
}
EOF
  ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/deployease-${APP_SLUG}"
  nginx -t
  systemctl restart php*-fpm nginx
else
  VHOST="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
  cat > "${VHOST}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${DOC_ROOT}
    <Directory ${DOC_ROOT}>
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
fi

CHECK_URL="http://127.0.0.1:${APP_PORT}/" bash "${BOOTSTRAP_DIR}/health_check.sh"
echo "[SUCCESS] PHP deployment complete for ${APP_SLUG}"
