#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Configure Nginx reverse proxy for DeployEase control plane (Ubuntu 24.04 LTS)
SERVER_NAME="${SERVER_NAME:-_}"
CLIENT_MAX_BODY_SIZE="${CLIENT_MAX_BODY_SIZE:-60M}"
CERTBOT_DOMAIN="${CERTBOT_DOMAIN:-}"
CERTBOT_EMAIL="${CERTBOT_EMAIL:-}"

cat > /etc/nginx/sites-available/deployease <<EOF
server {
    listen 80;
    server_name ${SERVER_NAME};

    client_max_body_size ${CLIENT_MAX_BODY_SIZE};

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_connect_timeout 30s;
        proxy_send_timeout 120s;
        proxy_read_timeout 120s;
    }
}
EOF

rm -f /etc/nginx/sites-enabled/default
ln -sfn /etc/nginx/sites-available/deployease /etc/nginx/sites-enabled/deployease
nginx -t
systemctl restart nginx

if [[ -n "${CERTBOT_DOMAIN}" && -n "${CERTBOT_EMAIL}" ]]; then
  certbot --nginx --non-interactive --agree-tos -m "${CERTBOT_EMAIL}" -d "${CERTBOT_DOMAIN}" --redirect
  nginx -t
  systemctl reload nginx
  echo "HTTPS TLS certificate provisioned via Certbot for ${CERTBOT_DOMAIN}."
fi

echo "Nginx reverse proxy configured (client_max_body_size=${CLIENT_MAX_BODY_SIZE})."
