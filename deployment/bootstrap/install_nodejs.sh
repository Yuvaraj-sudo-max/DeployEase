#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Idempotent Node.js LTS + npm + PM2 installation
export DEBIAN_FRONTEND=noninteractive
NODE_MAJOR="${NODE_MAJOR:-20}"

if ! command -v node >/dev/null 2>&1; then
  echo "[INFO] Installing Node.js ${NODE_MAJOR}.x LTS..."
  apt-get update -y -qq
  apt-get install -y -qq curl ca-certificates gnupg
  curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash -
  apt-get install -y -qq nodejs
fi

if ! command -v pm2 >/dev/null 2>&1; then
  echo "[INFO] Installing PM2 process manager..."
  npm install -g pm2 --silent
fi

echo "[SUCCESS] Node.js $(node -v) and npm $(npm -v) installed."
