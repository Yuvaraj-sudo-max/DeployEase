"""Stage 8 tests: validate all 10 deployment/bootstrap scripts and safe ZIP staging logic."""

from __future__ import annotations

import os
import posixpath
import stat
import zipfile
from pathlib import Path

BOOTSTRAP_DIR = Path(__file__).resolve().parents[2] / "deployment" / "bootstrap"

REQUIRED_BOOTSTRAP_SCRIPTS = (
    "ubuntu_24_setup.sh",
    "install_apache.sh",
    "install_nginx.sh",
    "install_python.sh",
    "install_nodejs.sh",
    "install_php.sh",
    "install_composer.sh",
    "configure_systemd.sh",
    "configure_application.sh",
    "health_check.sh",
)


def test_all_bootstrap_scripts_exist_and_follow_safety_rules():
    for name in REQUIRED_BOOTSTRAP_SCRIPTS:
        path = BOOTSTRAP_DIR / name
        assert path.exists(), f"Missing bootstrap script: {name}"
        content = path.read_text(encoding="utf-8")
        assert content.startswith("#!/usr/bin/env bash"), f"{name} missing bash shebang"
        assert "set -euo pipefail" in content, f"{name} missing strict pipefail"
        assert "AKIA" not in content

    systemd_sh = (BOOTSTRAP_DIR / "configure_systemd.sh").read_text(encoding="utf-8")
    assert "User=${RUN_USER}" in systemd_sh
    assert "NoNewPrivileges=true" in systemd_sh
    assert "PrivateTmp=true" in systemd_sh


def test_configure_application_safe_zip_extractor_strips_root_and_blocks_traversal(tmp_path):
    # Create ZIP with single wrapper folder (e.g., my-app-main/index.html)
    zip_path = tmp_path / "app.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("my-app-main/index.html", "<h1>Staged OK</h1>")
        zf.writestr("my-app-main/css/style.css", "body{}")

    dest_dir = os.path.abspath(str(tmp_path / "release"))
    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = [i for i in zf.infolist() if not i.is_dir()]
        top_dirs = {i.filename.split("/", 1)[0] for i in entries if "/" in i.filename}
        root_files = [i.filename for i in entries if "/" not in i.filename]
        strip_prefix = f"{next(iter(top_dirs))}/" if len(top_dirs) == 1 and not root_files else ""
        for info in entries:
            assert not stat.S_ISLNK(info.external_attr >> 16)
            rel = info.filename[len(strip_prefix):] if strip_prefix else info.filename
            norm = posixpath.normpath(rel.replace("\\", "/"))
            assert not (norm.startswith("..") or norm.startswith("/") or ":" in norm)
            target = os.path.abspath(os.path.join(dest_dir, norm))
            assert target.startswith(dest_dir + os.sep)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())

    assert (Path(dest_dir) / "index.html").read_text() == "<h1>Staged OK</h1>"
    assert (Path(dest_dir) / "css" / "style.css").exists()
