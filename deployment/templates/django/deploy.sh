#!/usr/bin/env bash
set -euo pipefail

# DeployEase Template: Python Django (Gunicorn + systemd + Nginx)
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
ENTRY_POINT="${ENTRY_POINT:?ENTRY_POINT WSGI module must be configured explicitly (e.g. project.wsgi:application)}"
APP_PORT="${APP_PORT:?APP_PORT must be configured explicitly (e.g. 8000)}"
GUNICORN_WORKERS="${GUNICORN_WORKERS:-2}"

BOOTSTRAP_DIR="${BOOTSTRAP_DIR:-/opt/deployease/runtime/bootstrap}"
bash "${BOOTSTRAP_DIR}/ubuntu_24_setup.sh"
bash "${BOOTSTRAP_DIR}/install_python.sh"
bash "${BOOTSTRAP_DIR}/install_nginx.sh"
bash "${BOOTSTRAP_DIR}/configure_application.sh"

RELEASE_DIR="/opt/deployease/apps/${APP_SLUG}/releases/${DEPLOYMENT_ID}"
ENV_FILE="/opt/deployease/apps/${APP_SLUG}/shared/.env"
VENV_DIR="${RELEASE_DIR}/.venv"

if [[ ! -d "${VENV_DIR}" ]]; then
  sudo -u deployease python3 -m venv "${VENV_DIR}"
fi
sudo -u deployease "${VENV_DIR}/bin/pip" install --upgrade pip -q
if [[ -f "${RELEASE_DIR}/requirements.txt" ]]; then
  sudo -u deployease "${VENV_DIR}/bin/pip" install -r "${RELEASE_DIR}/requirements.txt" -q
fi
sudo -u deployease "${VENV_DIR}/bin/pip" install gunicorn -q

set -a
# shellcheck disable=SC1090
[[ -f "${ENV_FILE}" ]] && source "${ENV_FILE}"
set +a

if [[ "${RUN_MIGRATIONS:-false}" == "true" ]]; then
  if [[ -z "${DATABASE_URL:-}" && -z "${DB_HOST:-}" ]]; then
    echo "[ERROR] RUN_MIGRATIONS=true requires explicit DATABASE_URL or DB_HOST configuration." >&2
    exit 1
  fi
  sudo -u deployease "${VENV_DIR}/bin/python" "${RELEASE_DIR}/manage.py" migrate --noinput
fi

sudo -u deployease "${VENV_DIR}/bin/python" "${RELEASE_DIR}/manage.py" collectstatic --noinput || true

APP_SLUG="${APP_SLUG}" \
EXEC_START="/opt/deployease/apps/${APP_SLUG}/current/.venv/bin/gunicorn --workers ${GUNICORN_WORKERS} --bind 127.0.0.1:${APP_PORT} ${ENTRY_POINT}" \
bash "${BOOTSTRAP_DIR}/configure_systemd.sh"

NGINX_CONF="/etc/nginx/sites-available/deployease-${APP_SLUG}"
cat > "${NGINX_CONF}" <<EOF
server {
    listen 80;
    server_name _;

    location /static/ {
        alias ${RELEASE_DIR}/staticfiles/;
    }

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF
ln -sfn "${NGINX_CONF}" "/etc/nginx/sites-enabled/deployease-${APP_SLUG}"
nginx -t
systemctl restart nginx

CHECK_URL="http://127.0.0.1/" bash "${BOOTSTRAP_DIR}/health_check.sh"
echo "[SUCCESS] Python Django deployment complete for ${APP_SLUG}"
