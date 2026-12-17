#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Ubuntu 24.04 LTS OS initialization
export DEBIAN_FRONTEND=noninteractive

echo "[INFO] Updating Ubuntu 24.04 LTS package index and base dependencies..."
apt-get update -y -qq
apt-get install -y -qq curl unzip git ca-certificates gnupg logrotate ufw python3

if ! id -u deployease >/dev/null 2>&1; then
  useradd --system --create-home --shell /bin/bash deployease
  echo "[INFO] Created restricted system user 'deployease'"
fi

mkdir -p /opt/deployease/apps /opt/deployease/runtime /var/log/deployease
chown -R deployease:deployease /opt/deployease /var/log/deployease
chmod 755 /opt/deployease /opt/deployease/apps

# Configure logrotate for hosted application logs
cat > /etc/logrotate.d/deployease-apps <<'EOF'
/var/log/deployease/*.log {
    daily
    missingok
    rotate 14
    compress
    notifempty
    copytruncate
}
EOF

# Configure UFW safely if active or requested (never block active SSH/SSM)
if command -v ufw >/dev/null 2>&1 && [[ "${CONFIGURE_UFW:-false}" == "true" ]]; then
  ufw allow 80/tcp >/dev/null || true
  ufw allow 443/tcp >/dev/null || true
  if [[ "${SSH_ENABLED:-false}" == "true" && -n "${AUTHORIZED_SSH_CIDR:-}" ]]; then
    ufw allow from "${AUTHORIZED_SSH_CIDR}" to any port 22 proto tcp >/dev/null || true
  fi
  ufw --force enable >/dev/null || true
fi

echo "[SUCCESS] Ubuntu 24.04 LTS base setup complete."
