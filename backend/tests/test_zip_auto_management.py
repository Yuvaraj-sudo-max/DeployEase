"""Automated ZIP bloat pruning, file-count management, and pipeline stage discovery tests."""

from __future__ import annotations

import io
import json
import zipfile

import boto3
from moto import mock_aws


@mock_aws
def test_zip_upload_auto_prunes_bloat_over_5000_entries_and_finds_stages(client, app, make_user):
    app.config["ARTIFACT_S3_BUCKET"] = "deployease-autopruned-test"
    dev = make_user(email="zipprune@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "my-node-project/package.json",
            json.dumps({"name": "demo-node", "scripts": {"start": "node server.js"}}),
        )
        zf.writestr(
            "my-node-project/server.js",
            "const http = require('http'); http.createServer((req, res) => res.end('ok')).listen(3000);",
        )
        # Add 6,100 bloat files inside node_modules, .git, and __pycache__ (exceeding old 5,000 limit)
        for i in range(6000):
            zf.writestr(f"my-node-project/node_modules/pkg_{i % 50}/f_{i}.js", "module.exports = 1;")
        for i in range(80):
            zf.writestr(f"my-node-project/.git/objects/aa/obj_{i}", "blob")
        for i in range(20):
            zf.writestr(f"my-node-project/__pycache__/mod_{i}.pyc", "pyc")

    resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(buf.getvalue()), "huge-node-app.zip")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    art = resp.get_json()["data"]["artifact"]
    assert art["detected_app_type"] == "nodejs"

    details = art["detection_details"]
    stats = details["file_stats"]
    assert stats["raw_entry_count"] == 6102
    assert stats["pruned_entry_count"] == 6100
    assert stats["source_file_count"] == 2
    assert set(stats["pruned_folders"]) == {".git", "__pycache__", "node_modules"}

    stages = details["pipeline_stages"]
    assert len(stages) >= 6
    assert any(s["stage"] == "INSTALLING" and "Node.js" in s["label"] for s in stages)

    # Verify S3 object actually holds only the 2 clean source files (not the 6,100 pruned files)
    s3 = boto3.client("s3", region_name="us-east-1")
    clean_obj = s3.get_object(Bucket=art["s3_bucket"], Key=art["s3_key"])["Body"].read()
    with zipfile.ZipFile(io.BytesIO(clean_obj), "r") as clean_zf:
        names = clean_zf.namelist()
        assert len(names) == 2
        assert "my-node-project/package.json" in names
        assert "my-node-project/server.js" in names


def test_zip_containing_only_bloat_directories_is_rejected(client, make_user):
    dev = make_user(email="zipempty@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("node_modules/lodash/index.js", "module.exports = {};")
        zf.writestr(".git/HEAD", "ref: refs/heads/main\n")

    resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(buf.getvalue()), "only-deps.zip")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 422
    assert resp.get_json()["error"]["code"] == "EMPTY_SOURCE_ARCHIVE"


def test_local_dev_with_debug_false_uses_local_quarantine_and_prod_requires_s3(client, app, make_user):
    dev = make_user(email="zipdev@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", "<h1>Local Dev Upload</h1>")
    zip_bytes = buf.getvalue()

    # Simulate run_local_dev.py passing debug=False with FLASK_ENV=development and empty ARTIFACT_S3_BUCKET
    prev_env = app.config.get("FLASK_ENV")
    prev_dbg = app.config.get("DEBUG")
    prev_tst = app.config.get("TESTING")
    prev_bkt = app.config.get("ARTIFACT_S3_BUCKET")
    try:
        app.config["FLASK_ENV"] = "development"
        app.config["DEBUG"] = False
        app.config["TESTING"] = False
        app.config["ARTIFACT_S3_BUCKET"] = ""

        ok = client.post(
            "/api/v1/artifacts/upload",
            data={"file": (io.BytesIO(zip_bytes), "local-site.zip")},
            content_type="multipart/form-data",
        )
        assert ok.status_code == 201
        assert ok.get_json()["data"]["artifact"]["s3_bucket"] == "local-dev-quarantine"

        # Production without ARTIFACT_S3_BUCKET must still fail closed with 500
        app.config["FLASK_ENV"] = "production"
        blocked = client.post(
            "/api/v1/artifacts/upload",
            data={"file": (io.BytesIO(zip_bytes), "prod-site.zip")},
            content_type="multipart/form-data",
        )
        assert blocked.status_code == 500
        assert blocked.get_json()["error"]["code"] == "S3_BUCKET_UNCONFIGURED"
    finally:
        app.config["FLASK_ENV"] = prev_env
        app.config["DEBUG"] = prev_dbg
        app.config["TESTING"] = prev_tst
        app.config["ARTIFACT_S3_BUCKET"] = prev_bkt

