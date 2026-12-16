#!/usr/bin/env bash
set -euo pipefail

# DeployEase Control Plane EC2 Initial Bootstrap (Ubuntu 22.04/24.04 LTS)
export DEBIAN_FRONTEND=noninteractive

apt-get update -y -qq
apt-get install -y -qq python3 python3-pip python3-venv mysql-server nginx git curl logrotate

mkdir -p /opt/deployease/platform /etc/deployease /var/log/deployease
chmod 750 /etc/deployease
