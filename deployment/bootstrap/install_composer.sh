#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Composer installation with verified installer
if command -v composer >/dev/null 2>&1; then
  echo "[INFO] Composer already installed: $(composer --version)"
  exit 0
fi

echo "[INFO] Installing Composer globally..."
EXPECTED_CHECKSUM="$(curl -fsSL https://composer.github.io/installer.sig)"
php -r "copy('https://getcomposer.org/installer', '/tmp/composer-setup.php');"
ACTUAL_CHECKSUM="$(php -r "echo hash_file('sha384', '/tmp/composer-setup.php');")"

if [[ "${EXPECTED_CHECKSUM}" != "${ACTUAL_CHECKSUM}" ]]; then
  rm -f /tmp/composer-setup.php
  echo "[ERROR] Invalid Composer installer checksum" >&2
  exit 1
fi

php /tmp/composer-setup.php --install-dir=/usr/local/bin --filename=composer --quiet
rm -f /tmp/composer-setup.php
echo "[SUCCESS] Composer installed: $(composer --version)"
