#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Install control-plane dependencies on Ubuntu 22.04/24.04 LTS EC2
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-pip python3-venv mysql-server nginx git curl logrotate

systemctl enable mysql nginx
systemctl start mysql nginx
echo "Control-plane system dependencies installed."
