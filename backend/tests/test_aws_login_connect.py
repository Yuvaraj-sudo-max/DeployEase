"""Tests for direct AWS Sign-In / IAM credential connect, Fernet encryption, live fetch, and S3 upload."""

from __future__ import annotations

import io
import zipfile

from moto import mock_aws

from app.models import ActivityLog, AwsAccount, AwsCredentialSession


def _login(client, email: str) -> None:
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )


def _sample_static_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<!doctype html><html><body><h1>DeployEase AWS Login</h1></body></html>")
        zf.writestr("styles.css", "body { font-family: sans-serif; }")
    buf.seek(0)
    return buf.getvalue()


def test_aws_login_page_requires_auth_and_validates_format(client, make_user):
    assert client.get("/aws-login").status_code == 302
    user = make_user(email="awsformat@example.com")
    _login(client, user.email)

    page = client.get("/aws-login")
    assert page.status_code == 200
    assert b"Sign In to AWS" in page.data

    bad_key = client.post(
        "/api/v1/aws-accounts/login",
        json={
            "access_key_id": "INVALIDKEY1234567890",
            "secret_access_key": "fake-secret-key-for-format-check-only",
            "default_region": "ap-south-1",
        },
    )
    assert bad_key.status_code == 422


@mock_aws
def test_aws_login_fetch_encrypt_upload_and_signout(app, client, make_user):
    dev1 = make_user(email="awsuser1@example.com")
    dev2 = make_user(email="awsuser2@example.com")
    _login(client, dev1.email)

    test_ak = "AKIAIOSFODNN7EXAMPLE"
    test_sk = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

    res = client.post(
        "/api/v1/aws-accounts/login",
        json={
            "access_key_id": test_ak,
            "secret_access_key": test_sk,
            "default_region": "ap-south-1",
            "account_name": "Sandbox AWS",
            "auto_create_s3_bucket": True,
        },
    )
    assert res.status_code == 201, res.get_json()
    payload = res.get_json()["data"]
    acct = payload["account"]
    snap = payload["snapshot"]

    assert acct["auth_method"] == "iam_credentials"
    assert acct["status"] == "active"
    assert snap["account_id"] == "123456789012"
    assert snap["verified_permissions"]["sts"] is True
    assert snap["verified_permissions"]["ec2_describe"] is True
    assert snap["verified_permissions"]["s3_list"] is True
    assert snap["resolved_artifact_bucket"] == "deployease-artifacts-123456789012-ap-south-1"
    assert test_sk not in res.get_data(as_text=True)
    assert test_ak not in res.get_data(as_text=True)
    assert acct["credential_session"]["access_key_id_masked"].startswith("AKIA")

    # Verify DB persistence uses Fernet ciphertext and ActivityLog never exposes raw secret
    with app.app_context():
        db_acct = AwsAccount.query.filter_by(id=acct["id"]).first()
        assert db_acct is not None
        cred_sess = AwsCredentialSession.query.filter_by(aws_account_record_id=db_acct.id).first()
        assert cred_sess is not None
        assert cred_sess.encrypted_secret_access_key != test_sk
        assert test_sk not in cred_sess.encrypted_secret_access_key
        logs_text = " ".join(log.activity for log in ActivityLog.query.all())
        assert test_sk not in logs_text
        assert test_ak not in logs_text

    # Re-fetch & verify STS endpoints work cleanly
    fetch_res = client.post(f"/api/v1/aws-accounts/{acct['id']}/fetch")
    assert fetch_res.status_code == 200
    assert fetch_res.get_json()["data"]["snapshot"]["account_id"] == "123456789012"

    verify_res = client.post(f"/api/v1/aws-accounts/{acct['id']}/verify")
    assert verify_res.status_code == 200
    assert verify_res.get_json()["data"]["verification"]["verified"] is True

    # Upload ZIP artifact scoped to this connected AWS account -> lands in S3 bucket
    upload_res = client.post(
        "/api/v1/artifacts/upload",
        data={
            "aws_account_record_id": str(acct["id"]),
            "file": (io.BytesIO(_sample_static_zip()), "demo-site.zip"),
        },
        content_type="multipart/form-data",
    )
    assert upload_res.status_code == 201, upload_res.get_json()
    artifact = upload_res.get_json()["data"]["artifact"]
    assert artifact["s3_bucket"] == "deployease-artifacts-123456789012-ap-south-1"

    # RBAC check: dev2 must NOT access, fetch, or log out dev1's AWS connection
    _login(client, dev2.email)
    assert client.post(f"/api/v1/aws-accounts/{acct['id']}/fetch").status_code == 403
    assert client.post(f"/api/v1/aws-accounts/{acct['id']}/logout").status_code == 403

    # Sign out as dev1 -> clears encrypted credentials
    _login(client, dev1.email)
    logout_res = client.post(f"/api/v1/aws-accounts/{acct['id']}/logout")
    assert logout_res.status_code == 200
    assert logout_res.get_json()["data"]["account"]["status"] == "disabled"
    assert logout_res.get_json()["data"]["account"]["credential_session"] is None


def test_upload_s3_access_denied_falls_back_in_dev_and_blocks_in_prod(app, client, make_user):
    from unittest.mock import patch
    from app.services.aws_s3_service import AwsS3Error

    user = make_user(email="s3fallback@example.com")
    _login(client, user.email)

    prev_env = app.config.get("FLASK_ENV")
    prev_dbg = app.config.get("DEBUG")
    prev_tst = app.config.get("TESTING")
    prev_bkt = app.config.get("ARTIFACT_S3_BUCKET")
    try:
        app.config["FLASK_ENV"] = "development"
        app.config["DEBUG"] = False
        app.config["TESTING"] = False
        app.config["ARTIFACT_S3_BUCKET"] = "denied-bucket-name"

        with patch(
            "app.services.upload_service.upload_artifact_bytes",
            side_effect=AwsS3Error("S3_BUCKET_ERROR", "S3 bucket setup failed: AccessDenied", 502),
        ):
            dev_res = client.post(
                "/api/v1/artifacts/upload",
                data={"file": (io.BytesIO(_sample_static_zip()), "denied-dev.zip")},
                content_type="multipart/form-data",
            )
        assert dev_res.status_code == 201
        art = dev_res.get_json()["data"]["artifact"]
        assert art["s3_bucket"] == "local-dev-quarantine"
        assert "AccessDenied" in art["detection_details"]["s3_warning"]

        app.config["FLASK_ENV"] = "production"
        with patch(
            "app.services.upload_service.upload_artifact_bytes",
            side_effect=AwsS3Error("S3_BUCKET_ERROR", "S3 bucket setup failed: AccessDenied", 502),
        ):
            prod_res = client.post(
                "/api/v1/artifacts/upload",
                data={"file": (io.BytesIO(_sample_static_zip()), "denied-prod.zip")},
                content_type="multipart/form-data",
            )
        assert prod_res.status_code == 502
        assert prod_res.get_json()["error"]["code"] == "S3_BUCKET_ERROR"
    finally:
        app.config["FLASK_ENV"] = prev_env
        app.config["DEBUG"] = prev_dbg
        app.config["TESTING"] = prev_tst
        app.config["ARTIFACT_S3_BUCKET"] = prev_bkt
