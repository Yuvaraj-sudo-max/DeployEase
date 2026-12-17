#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent PHP 8.x runtime, extensions, and MySQL client
export DEBIAN_FRONTEND=noninteractive

echo "[INFO] Installing PHP and required extensions..."
apt-get update -y -qq
apt-get install -y -qq \
  php libapache2-mod-php php-fpm php-mysql php-curl \
  php-mbstring php-xml php-zip php-gd php-bcmath php-intl \
  mysql-client unzip

echo "[SUCCESS] PHP installed: $(php -v | head -n 1)"
