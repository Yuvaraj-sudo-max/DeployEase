#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Configure Nginx reverse proxy for DeployEase control plane
SERVER_NAME="${SERVER_NAME:-_}"

cat > /etc/nginx/sites-available/deployease <<EOF
server {
    listen 80;
    server_name ${SERVER_NAME};

    client_max_body_size 10M;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF

rm -f /etc/nginx/sites-enabled/default
ln -sfn /etc/nginx/sites-available/deployease /etc/nginx/sites-enabled/deployease
nginx -t
systemctl restart nginx
echo "Nginx reverse proxy configured."
