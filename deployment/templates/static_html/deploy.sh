#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Static HTML/CSS/JS (Nginx or Apache)
# Supports both SOURCE_TYPE=zip_upload (ARTIFACT_URL) and SOURCE_TYPE=github (REPO_URL)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
WEB_SERVER="${WEB_SERVER:-nginx}"
APP_PORT="${APP_PORT:-80}"
DOCUMENT_ROOT_REL="${DOCUMENT_ROOT:-.}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"

if [[ "${WEB_SERVER}" == "apache" ]]; then
  bash "${BOOTSTRAP_DIR}/install_apache.sh"
else
  bash "${BOOTSTRAP_DIR}/install_nginx.sh"
fi

bash "${BOOTSTRAP_DIR}/configure_application.sh"

DOC_ROOT="/opt/deployease/apps/${APP_SLUG}/current"
if [[ "${DOCUMENT_ROOT_REL}" != "." ]]; then
  DOC_ROOT="${DOC_ROOT}/${DOCUMENT_ROOT_REL}"
fi

if [[ ! -f "${DOC_ROOT}/index.html" ]]; then
  echo "[ERROR] index.html not found in ${DOC_ROOT}" >&2
  exit 1
fi

if [[ "${WEB_SERVER}" == "apache" ]]; then
  VHOST="/etc/apache2/sites-available/deployease-${APP_SLUG}.conf"
  cat > "${VHOST}" <<EOF
<VirtualHost *:${APP_PORT}>
    DocumentRoot ${DOC_ROOT}
    <Directory ${DOC_ROOT}>
        Options -Indexes +FollowSymLinks
        AllowOverride None
        Require all granted
    </Directory>
    ErrorLog /var/log/deployease/${APP_SLUG}-apache-error.log
    CustomLog /var/log/deployease/${APP_SLUG}-apache-access.log combined
</VirtualHost>
EOF
  a2ensite "deployease-${APP_SLUG}.conf" >/dev/null
  apache2ctl configtest
  systemctl restart apache2
else
  NGINX_CONF="/etc/nginx/sites-available/deployease-${APP_SLUG}"
  cat > "${NGINX_CONF}" <<EOF
server {
    listen ${APP_PORT};
    server_name _;
    root ${DOC_ROOT};
    index index.html index.htm;

    location / {
        try_files \$uri \$uri/ /index.html;
    }
}
EOF
  ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/deployease-${APP_SLUG}"
  nginx -t
  systemctl restart nginx
fi

CHECK_URL="http://127.0.0.1:${APP_PORT}/" bash "${BOOTSTRAP_DIR}/health_check.sh"
echo "[SUCCESS] Static HTML deployment complete for ${APP_SLUG}"
