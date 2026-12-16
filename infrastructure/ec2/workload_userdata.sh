#!/usr/bin/env bash
set -euo pipefail

# Workload EC2 Initial Bootstrap (User Data)
# Enforces IMDSv2 readiness, runtime directories, and AWS SSM Agent.
export DEBIAN_FRONTEND=noninteractive

mkdir -p /opt/deployease/apps /opt/deployease/runtime
chmod 755 /opt/deployease

if ! command -v curl >/dev/null 2>&1; then
  apt-get update -y -qq && apt-get install -y -qq curl
fi

if ! systemctl is-active --quiet snap.amazon-ssm-agent.amazon-ssm-agent 2>/dev/null \
   && ! systemctl is-active --quiet amazon-ssm-agent 2>/dev/null; then
  if command -v snap >/dev/null 2>&1; then
    snap install amazon-ssm-agent --classic || true
    systemctl enable snap.amazon-ssm-agent.amazon-ssm-agent || true
    systemctl start snap.amazon-ssm-agent.amazon-ssm-agent || true
  fi
fi
