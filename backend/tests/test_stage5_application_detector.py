"""Stage 5 tests: 7-stack automatic application detector and ambiguity handling."""

from __future__ import annotations

import io
import json
import zipfile

from app.services.application_detector import (
    detect_application_from_metadata,
    detect_application_from_zip,
)


def _zip_of(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, text in files.items():
            zf.writestr(path, text)
    return buf.getvalue()


def test_detect_all_seven_supported_stacks():
    # 1. Static HTML
    res_static = detect_application_from_zip(
        _zip_of({"my-site/index.html": "<h1>Hi</h1>", "my-site/css/app.css": "body{}"})
    )
    assert res_static["detected_type"] == "static_html"
    assert res_static["requires_user_selection"] is False

    # 2. PHP
    res_php = detect_application_from_zip(
        _zip_of({"index.php": "<?php echo 'ok'; ?>", "composer.json": "{}"})
    )
    assert res_php["detected_type"] == "php"

    # 3. Python Flask
    res_flask = detect_application_from_zip(
        _zip_of({"requirements.txt": "Flask==3.1.0\ngunicorn", "app.py": "from flask import Flask\napp = Flask(__name__)"})
    )
    assert res_flask["detected_type"] == "flask"
    assert res_flask["suggested_entry_point"] == "app:app"
    assert res_flask["suggested_port"] == 5000

    # 4. Python Django
    res_django = detect_application_from_zip(
        _zip_of({"manage.py": "#!/usr/bin/env python", "requirements.txt": "Django>=5.0", "myproj/wsgi.py": ""})
    )
    assert res_django["detected_type"] == "django"
    assert res_django["suggested_entry_point"] == "myproj.wsgi:application"
    assert res_django["suggested_port"] == 8000

    # 5. Node.js
    res_node = detect_application_from_zip(
        _zip_of(
            {
                "package.json": json.dumps({"name": "api", "main": "server.js", "scripts": {"start": "node server.js"}}),
                "package-lock.json": "{}",
            }
        )
    )
    assert res_node["detected_type"] == "nodejs"
    assert res_node["suggested_entry_point"] == "server.js"
    assert res_node["suggested_start_command"] == "npm start"

    # 6. Laravel
    res_laravel = detect_application_from_zip(
        _zip_of({"artisan": "#!/usr/bin/env php", "composer.json": json.dumps({"require": {"laravel/framework": "^11.0"}})})
    )
    assert res_laravel["detected_type"] == "laravel"

    # 7. WordPress
    res_wp = detect_application_from_zip(
        _zip_of({"wp-config.php": "<?php", "wp-content/themes/default/index.php": "<?php"})
    )
    assert res_wp["detected_type"] == "wordpress"


def test_ambiguous_and_unknown_stacks_require_user_selection():
    amb = detect_application_from_metadata(
        ["package.json", "manage.py", "requirements.txt"],
        {"requirements.txt": "Django==5.0", "package.json": '{"name":"frontend"}'},
    )
    assert amb["ambiguous"] is True
    assert amb["detected_type"] is None
    assert amb["requires_user_selection"] is True

    unk = detect_application_from_metadata(["README.md", "notes.txt"])
    assert unk["confidence"] == "unknown"
    assert unk["detected_type"] is None
    assert unk["requires_user_selection"] is True


def test_upload_endpoint_runs_detector_automatically(client, make_user):
    dev = make_user(email="detectdev@example.com")
    client.post("/api/v1/auth/login", json={"email": dev.email, "password": "StrongPass!123"})

    flask_zip = _zip_of({"requirements.txt": "Flask==3.1.0", "app.py": "from flask import Flask"})
    resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(flask_zip), "demo-flask.zip")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    art = resp.get_json()["data"]["artifact"]
    assert art["detected_app_type"] == "flask"
    assert art["detection_confidence"] == "high"

    det_resp = client.post(f"/api/v1/artifacts/{art['id']}/detect")
    assert det_resp.status_code == 200
    assert det_resp.get_json()["data"]["detection"]["detected_type"] == "flask"
