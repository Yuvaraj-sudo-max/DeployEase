#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Apache2 installation and baseline modules
export DEBIAN_FRONTEND=noninteractive

echo "[INFO] Installing Apache2 web server..."
apt-get update -y -qq
apt-get install -y -qq apache2

a2enmod rewrite headers proxy proxy_http >/dev/null
a2dissite 000-default.conf >/dev/null 2>&1 || true

systemctl enable apache2
systemctl start apache2
echo "[SUCCESS] Apache2 installed and active."
