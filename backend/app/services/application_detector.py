"""Automatic 7-stack application type detection service (Section 5B & 22).

Inspects project file structure and manifest files safely (without executing code)
to identify Static HTML, PHP, Python Flask, Python Django, Node.js, Laravel, or
WordPress. Requests explicit user selection whenever detection is ambiguous.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any


SUPPORTED_TYPES_DEFAULTS: dict[str, dict[str, Any]] = {
    "static_html": {"port": 80, "web_server": "nginx", "entry_point": "index.html"},
    "php": {"port": 80, "web_server": "apache", "entry_point": "index.php"},
    "laravel": {"port": 80, "web_server": "apache", "entry_point": "public/index.php"},
    "flask": {"port": 5000, "web_server": "nginx", "entry_point": "app:app"},
    "django": {"port": 8000, "web_server": "nginx", "entry_point": "wsgi:application"},
    "nodejs": {"port": 3000, "web_server": "nginx", "entry_point": "index.js"},
    "wordpress": {"port": 80, "web_server": "apache", "entry_point": "index.php"},
}


def _strip_single_root_folder(paths: list[str]) -> list[str]:
    """If all non-empty entries share a single top-level directory, strip that prefix."""
    cleaned = [p.replace("\\", "/").lstrip("./") for p in paths if p and not p.endswith("/")]
    if not cleaned:
        return []
    first_segments = {p.split("/", 1)[0] for p in cleaned if "/" in p}
    root_files = [p for p in cleaned if "/" not in p]
    if len(first_segments) == 1 and not root_files:
        prefix = next(iter(first_segments)) + "/"
        return [p[len(prefix) :] for p in cleaned]
    return cleaned


def detect_application_from_metadata(
    file_paths: list[str],
    file_contents: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Detect application stack from normalized file paths and safe manifest text."""
    rel_paths = _strip_single_root_folder(file_paths)
    path_set = set(rel_paths)
    lower_map = {p.lower(): p for p in rel_paths}
    contents = {k.lower(): v for k, v in (file_contents or {}).items()}

    candidates: list[dict[str, Any]] = []
    suggested_entry: str | None = None
    suggested_start_cmd: str | None = None

    # 1. Laravel
    has_artisan = "artisan" in lower_map
    has_composer = "composer.json" in lower_map
    composer_text = contents.get("composer.json", "")
    if has_artisan and has_composer:
        candidates.append(
            {
                "type": "laravel",
                "score": 100 if "laravel/framework" in composer_text.lower() else 90,
                "reason": "Found artisan CLI and composer.json",
            }
        )

    # 2. WordPress
    has_wp_config = "wp-config.php" in lower_map or "wp-config-sample.php" in lower_map
    has_wp_content = any(p.startswith("wp-content/") for p in lower_map)
    has_wp_load = "wp-load.php" in lower_map
    if has_wp_config or (has_wp_content and has_wp_load):
        candidates.append(
            {
                "type": "wordpress",
                "score": 95,
                "reason": "Found WordPress core/configuration files (wp-config / wp-content)",
            }
        )

    # 3. Python Django
    reqs_text = contents.get("requirements.txt", "") + "\n" + contents.get("pyproject.toml", "")
    reqs_lower = reqs_text.lower()
    has_manage_py = "manage.py" in lower_map
    if has_manage_py and ("django" in reqs_lower or any("settings.py" in p for p in lower_map)):
        wsgi_matches = [p for p in rel_paths if p.endswith("wsgi.py")]
        if wsgi_matches:
            mod = wsgi_matches[0][:-3].replace("/", ".")
            suggested_entry = f"{mod}:application"
        candidates.append(
            {
                "type": "django",
                "score": 95,
                "reason": "Found manage.py and Django project indicators",
            }
        )

    # 4. Python Flask
    has_flask_dep = "flask" in reqs_lower
    has_app_py = "app.py" in lower_map or "wsgi.py" in lower_map
    app_py_text = contents.get("app.py", "") + "\n" + contents.get("wsgi.py", "")
    if has_flask_dep or ("from flask" in app_py_text.lower() or "import flask" in app_py_text.lower()):
        if "app.py" in lower_map:
            suggested_entry = suggested_entry or "app:app"
        elif "wsgi.py" in lower_map:
            suggested_entry = suggested_entry or "wsgi:app"
        candidates.append(
            {
                "type": "flask",
                "score": 95 if (has_flask_dep and has_app_py) else 85,
                "reason": "Found Flask dependency and Python WSGI entry point",
            }
        )

    # 5. Node.js
    if "package.json" in lower_map:
        pkg_text = contents.get("package.json", "{}")
        try:
            pkg = json.loads(pkg_text)
            if isinstance(pkg, dict):
                if pkg.get("main") and not suggested_entry:
                    suggested_entry = str(pkg["main"])
                scripts = pkg.get("scripts") or {}
                if isinstance(scripts, dict) and scripts.get("start"):
                    suggested_start_cmd = "npm start"
        except json.JSONDecodeError:
            pass
        candidates.append(
            {
                "type": "nodejs",
                "score": 90 if "package-lock.json" in lower_map else 85,
                "reason": "Found package.json Node.js manifest",
            }
        )

    # 6. PHP (non-Laravel, non-WordPress)
    is_wp_or_laravel = any(c["type"] in ("laravel", "wordpress") for c in candidates)
    if "index.php" in lower_map and not is_wp_or_laravel:
        candidates.append(
            {
                "type": "php",
                "score": 85,
                "reason": "Found index.php (with composer.json)" if has_composer else "Found index.php",
            }
        )

    # 7. Static HTML/CSS/JS
    if "index.html" in lower_map and not candidates:
        candidates.append(
            {
                "type": "static_html",
                "score": 90,
                "reason": "Found index.html with static frontend assets and no server framework",
            }
        )

    # Sort highest score first
    candidates.sort(key=lambda c: c["score"], reverse=True)

    if not candidates:
        return {
            "detected_type": None,
            "confidence": "unknown",
            "ambiguous": False,
            "requires_user_selection": True,
            "candidates": [],
            "evidence": rel_paths[:20],
            "suggested_entry_point": None,
            "suggested_port": None,
            "suggested_web_server": None,
            "suggested_start_command": None,
            "message": "Could not identify application type automatically. Please select the stack manually.",
        }

    # Ambiguity check: multiple distinct frameworks detected (e.g. Node.js + Django/Flask)
    distinct_types = [c["type"] for c in candidates]
    if len(distinct_types) > 1:
        return {
            "detected_type": None,
            "confidence": "ambiguous",
            "ambiguous": True,
            "requires_user_selection": True,
            "candidates": candidates,
            "evidence": [c["reason"] for c in candidates],
            "suggested_entry_point": suggested_entry,
            "suggested_port": None,
            "suggested_web_server": None,
            "suggested_start_command": suggested_start_cmd,
            "message": f"Multiple frameworks detected ({', '.join(distinct_types)}). Please confirm the application type.",
        }

    winner = candidates[0]
    chosen_type = winner["type"]
    defaults = SUPPORTED_TYPES_DEFAULTS[chosen_type]
    return {
        "detected_type": chosen_type,
        "confidence": "high" if winner["score"] >= 90 else "medium",
        "ambiguous": False,
        "requires_user_selection": False,
        "candidates": candidates,
        "evidence": [winner["reason"]],
        "suggested_entry_point": suggested_entry or defaults["entry_point"],
        "suggested_port": defaults["port"],
        "suggested_web_server": defaults["web_server"],
        "suggested_start_command": suggested_start_cmd,
        "message": f"Detected {chosen_type} ({winner['reason']}).",
    }


def detect_application_from_zip(raw_bytes: bytes) -> dict[str, Any]:
    """Safely inspect a validated ZIP archive in memory and detect application type."""
    manifest_names = {"requirements.txt", "pyproject.toml", "package.json", "composer.json", "app.py", "wsgi.py"}
    file_paths: list[str] = []
    file_contents: dict[str, str] = {}

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for info in zf.infolist():
            if not info.is_dir():
                file_paths.append(info.filename)

        stripped = _strip_single_root_folder(file_paths)
        path_pairs = list(zip([p for p in file_paths], stripped))
        for orig_path, rel_path in path_pairs:
            if rel_path.lower() in manifest_names:
                info = zf.getinfo(orig_path)
                if info.file_size <= 256 * 1024:
                    file_contents[rel_path.lower()] = zf.read(orig_path).decode(
                        "utf-8", errors="ignore"
                    )

    return detect_application_from_metadata(file_paths, file_contents)
