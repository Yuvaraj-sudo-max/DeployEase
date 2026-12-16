#!/usr/bin/env bash
set -euo pipefail

# DeployEase Common Target-Host Helper Functions
# Designed to be idempotent and safe across re-runs and rollbacks.

log_info() {
  echo "[INFO] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

log_warn() {
  echo "[WARNING] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

log_error() {
  echo "[ERROR] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >&2
}

log_success() {
  echo "[SUCCESS] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

ensure_apt_packages() {
  export DEBIAN_FRONTEND=noninteractive
  log_info "Updating apt cache and ensuring packages: $*"
  apt-get update -y -qq
  apt-get install -y -qq "$@"
}

prepare_release_dirs() {
  local app_slug="$1"
  local deployment_id="$2"
  local base_dir="/opt/deployease/apps/${app_slug}"
  local release_dir="${base_dir}/releases/${deployment_id}"
  local shared_dir="${base_dir}/shared"

  mkdir -p "${release_dir}" "${shared_dir}"
  echo "${release_dir}"
}

clone_branch_to_release() {
  local repo_url="$1"
  local branch="$2"
  local release_dir="$3"
  local auth_header="${4:-}"

  if [[ -d "${release_dir}/.git" ]]; then
    log_info "Release directory already contains git repo; refreshing branch ${branch}"
    git -C "${release_dir}" fetch --depth 1 origin "${branch}"
    git -C "${release_dir}" checkout -B "${branch}" "origin/${branch}"
  else
    rm -rf "${release_dir}"
    mkdir -p "${release_dir}"
    if [[ -n "${auth_header}" ]]; then
      git -c http.extraHeader="${auth_header}" clone --depth 1 --branch "${branch}" "${repo_url}" "${release_dir}"
    else
      git clone --depth 1 --branch "${branch}" "${repo_url}" "${release_dir}"
    fi
  fi
}

activate_release_symlink() {
  local app_slug="$1"
  local deployment_id="$2"
  local base_dir="/opt/deployease/apps/${app_slug}"
  ln -sfn "${base_dir}/releases/${deployment_id}" "${base_dir}/current"
  log_info "Updated current symlink -> ${base_dir}/releases/${deployment_id}"
}

verify_local_http() {
  local url="$1"
  local retries="${2:-10}"
  local delay="${3:-3}"
  local code="000"
  for ((i=1; i<=retries; i++)); do
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "${url}" || echo "000")
    if [[ "${code}" =~ ^[23][0-9][0-9]$ ]]; then
      log_success "Local HTTP check passed (${code}) on ${url}"
      return 0
    fi
    log_info "Waiting for app HTTP readiness (attempt ${i}/${retries}, status=${code})..."
    sleep "${delay}"
  done
  log_error "Local HTTP check failed after ${retries} attempts (last status=${code}) on ${url}"
  return 1
}
