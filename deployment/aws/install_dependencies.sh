#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Install control-plane dependencies on Ubuntu 24.04 LTS EC2
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-pip python3-venv mysql-server nginx git curl unzip logrotate certbot python3-certbot-nginx

if ! id -u deployease >/dev/null 2>&1; then
  useradd --system --create-home --shell /bin/bash deployease
fi

systemctl enable mysql nginx
systemctl start mysql nginx
echo "Control-plane system dependencies installed for Ubuntu 24.04 LTS."
