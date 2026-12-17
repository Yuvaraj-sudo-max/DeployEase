#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Python 3 runtime + venv + pip installation
export DEBIAN_FRONTEND=noninteractive

echo "[INFO] Installing Python 3, pip, and venv..."
apt-get update -y -qq
apt-get install -y -qq python3 python3-pip python3-venv python3-dev build-essential
echo "[SUCCESS] Python runtime installed: $(python3 --version)"
