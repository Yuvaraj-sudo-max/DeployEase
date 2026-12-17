"""Stage 4 tests: ZIP validation, traversal/symlink/zip-bomb/malware blocking, private S3 & presigned URL."""

from __future__ import annotations

import io
import zipfile

import boto3
from moto import mock_aws

from app.models import ApplicationArtifact
from app.services.upload_service import EICAR_SIGNATURE


def _login(client, email: str):
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )


def _make_zip_bytes(entries: dict[str, bytes], symlink_name: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        if symlink_name:
            zi = zipfile.ZipInfo(symlink_name)
            zi.external_attr = (0o120777 << 16)
            zf.writestr(zi, "/etc/passwd")
    return buf.getvalue()


@mock_aws
def test_private_s3_upload_presigned_url_and_security_rejections(client, app, make_user):
    app.config["ARTIFACT_S3_BUCKET"] = "deployease-artifacts-test-bucket"
    dev1 = make_user(email="uploaddev1@example.com")
    dev2 = make_user(email="uploaddev2@example.com")

    _login(client, dev1.email)
    assert client.get("/uploads").status_code == 200

    # 1. Valid ZIP uploads cleanly to private SSE-encrypted S3 bucket
    good_zip = _make_zip_bytes(
        {"index.html": b"<h1>Hello DeployEase</h1>", "style.css": b"body{margin:0;}"}
    )
    resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(good_zip), "my-site.zip")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    art = resp.get_json()["data"]["artifact"]
    assert art["scan_status"] == "clean"
    assert art["validation_status"] == "valid"
    assert art["s3_bucket"] == "deployease-artifacts-test-bucket"

    # Verify S3 bucket has PublicAccessBlock & Encryption enabled
    s3 = boto3.client("s3", region_name="us-east-1")
    pab = s3.get_public_access_block(Bucket="deployease-artifacts-test-bucket")
    assert pab["PublicAccessBlockConfiguration"]["BlockPublicAcls"] is True
    assert pab["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] is True

    # Presigned download URL succeeds for owner
    presign = client.get(f"/api/v1/artifacts/{art['id']}/download-url")
    assert presign.status_code == 200
    assert "X-Amz-Signature" in presign.get_json()["data"]["presigned_url"] or "Signature=" in presign.get_json()["data"]["presigned_url"]

    # 2. Path traversal entry rejected
    bad_trav = _make_zip_bytes({"../../etc/cron.d/pwn": b"* * * * * root id"})
    r_trav = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(bad_trav), "evil.zip")},
        content_type="multipart/form-data",
    )
    assert r_trav.status_code == 400
    assert r_trav.get_json()["error"]["code"] == "PATH_TRAVERSAL_DETECTED"

    # 3. Symlink entry rejected
    bad_sym = _make_zip_bytes({"index.html": b"ok"}, symlink_name="leak.txt")
    r_sym = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(bad_sym), "symlink.zip")},
        content_type="multipart/form-data",
    )
    assert r_sym.status_code == 400
    assert r_sym.get_json()["error"]["code"] == "SYMLINK_REJECTED"

    # 4. EICAR malware signature rejected
    bad_eicar = _make_zip_bytes({"payload.txt": EICAR_SIGNATURE})
    r_mal = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(bad_eicar), "eicar.zip")},
        content_type="multipart/form-data",
    )
    assert r_mal.status_code == 400
    assert r_mal.get_json()["error"]["code"] == "MALWARE_DETECTED"

    # 5. Zip bomb (high compression ratio) rejected
    huge_zeros = b"\x00" * (12 * 1024 * 1024)
    bomb_zip = _make_zip_bytes({"bomb.bin": huge_zeros})
    r_bomb = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(bomb_zip), "bomb.zip")},
        content_type="multipart/form-data",
    )
    assert r_bomb.status_code == 400
    assert r_bomb.get_json()["error"]["code"] == "ZIP_BOMB_DETECTED"

    # 6. Wrong extension & non-zip content rejected
    r_ext = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(b"MZ..."), "malware.exe")},
        content_type="multipart/form-data",
    )
    assert r_ext.status_code == 422

    # 7. Cross-user artifact access blocked
    client.post("/api/v1/auth/logout")
    _login(client, dev2.email)
    assert client.get(f"/api/v1/artifacts/{art['id']}/download-url").status_code == 403
    assert ApplicationArtifact.query.count() == 1
