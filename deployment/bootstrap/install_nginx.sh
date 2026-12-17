#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Nginx installation
export DEBIAN_FRONTEND=noninteractive

echo "[INFO] Installing Nginx web server..."
apt-get update -y -qq
apt-get install -y -qq nginx

rm -f /etc/nginx/sites-enabled/default
systemctl enable nginx
systemctl start nginx
echo "[SUCCESS] Nginx installed and active."
