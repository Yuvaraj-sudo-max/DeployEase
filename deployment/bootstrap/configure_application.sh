#!/usr/bin/env bash
set -euo pipefail

# Stage 8: Safely transfer & extract ZIP or GitHub source into release directory
# Never executes untrusted uploaded archive files directly as privileged scripts.
APP_SLUG="${APP_SLUG:?APP_SLUG is required}"
DEPLOYMENT_ID="${DEPLOYMENT_ID:?DEPLOYMENT_ID is required}"
SOURCE_TYPE="${SOURCE_TYPE:-github}"

BASE_DIR="/opt/deployease/apps/${APP_SLUG}"
RELEASE_DIR="${BASE_DIR}/releases/${DEPLOYMENT_ID}"
SHARED_DIR="${BASE_DIR}/shared"

mkdir -p "${RELEASE_DIR}" "${SHARED_DIR}"

if [[ "${SOURCE_TYPE}" == "zip_upload" ]]; then
  ARTIFACT_URL="${ARTIFACT_URL:?ARTIFACT_URL is required for zip_upload}"
  TMP_ZIP="/tmp/deployease-${APP_SLUG}-${DEPLOYMENT_ID}.zip"
  echo "[INFO] Downloading verified ZIP artifact..."
  curl -fsSL --max-time 120 "${ARTIFACT_URL}" -o "${TMP_ZIP}"

  # Safe Python extraction guarding against path traversal and symlinks
  python3 - "${TMP_ZIP}" "${RELEASE_DIR}" <<'PYEOF'
import os, posixpath, stat, sys, zipfile

zip_path, dest_dir = sys.argv[1], os.path.abspath(sys.argv[2])
with zipfile.ZipFile(zip_path, "r") as zf:
    entries = [i for i in zf.infolist() if not i.is_dir()]
    top_dirs = {i.filename.split("/", 1)[0] for i in entries if "/" in i.filename}
    root_files = [i.filename for i in entries if "/" not in i.filename]
    strip_prefix = f"{next(iter(top_dirs))}/" if len(top_dirs) == 1 and not root_files else ""

    for info in entries:
        if stat.S_ISLNK(info.external_attr >> 16):
            raise RuntimeError(f"Rejected symlink in archive: {info.filename}")
        rel = info.filename[len(strip_prefix):] if strip_prefix else info.filename
        norm = posixpath.normpath(rel.replace("\\", "/"))
        if norm.startswith("..") or norm.startswith("/") or ":" in norm:
            raise RuntimeError(f"Rejected unsafe path: {info.filename}")
        target = os.path.abspath(os.path.join(dest_dir, norm))
        if not target.startswith(dest_dir + os.sep):
            raise RuntimeError(f"Path escape detected: {info.filename}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            dst.write(src.read())
PYEOF
  rm -f "${TMP_ZIP}"
else
  REPO_URL="${REPO_URL:?REPO_URL is required for github source}"
  BRANCH_NAME="${BRANCH_NAME:-main}"
  rm -rf "${RELEASE_DIR}"
  mkdir -p "${RELEASE_DIR}"
  if [[ -n "${GITHUB_AUTH_HEADER:-}" ]]; then
    git -c http.extraHeader="${GITHUB_AUTH_HEADER}" clone --depth 1 --branch "${BRANCH_NAME}" "${REPO_URL}" "${RELEASE_DIR}"
  else
    git clone --depth 1 --branch "${BRANCH_NAME}" "${REPO_URL}" "${RELEASE_DIR}"
  fi
fi

ln -sfn "${RELEASE_DIR}" "${BASE_DIR}/current"
chown -R deployease:www-data "${BASE_DIR}"
find "${RELEASE_DIR}" -type d -exec chmod 755 {} \;
echo "[SUCCESS] Application files staged at ${BASE_DIR}/current"
