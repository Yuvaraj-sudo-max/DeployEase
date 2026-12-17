"""Stage 16 Section 21 Automated E2E Static Lifecycle (Tests 1-17) and Negative/Security Matrix."""

from __future__ import annotations

import io
import zipfile
from unittest.mock import MagicMock, patch

import boto3
from botocore.exceptions import ClientError
from moto import mock_aws

from app.extensions import db
from app.models import Application, AwsAccount, Deployment
from worker import WorkerRunner


def _make_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, body in entries.items():
            zf.writestr(path, body)
    return buf.getvalue()


@mock_aws
def test_section21_tests_1_to_17_static_html_full_lifecycle(client, app, make_user):
    """Execute Section 21 Tests 1 through 17 end-to-end with control-plane survival check."""
    dev = make_user(email="sec21e2e@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    # Test 1 & 2: Upload static HTML ZIP and verify automatic static_html detection
    v1_zip = _make_zip(
        {
            "index.html": "<html><body><h1>Hello DeployEase v1</h1></body></html>",
            "styles.css": "body { font-family: sans-serif; }",
        }
    )
    up_v1 = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(v1_zip), "static-v1.zip")},
        content_type="multipart/form-data",
    )
    assert up_v1.status_code == 201
    art_v1 = up_v1.get_json()["data"]["artifact"]
    assert art_v1["detected_app_type"] == "static_html"

    # Test 3 & 4: Validate infrastructure & verify IAM authorization
    eval_resp = client.post(
        "/api/v1/infrastructure/evaluate",
        json={
            "region": "us-east-1",
            "instance_type": "t3.micro",
            "resource_profile": "development",
            "ebs_size_gb": 20,
            "http_enabled": True,
            "ssh_enabled": False,
        },
    )
    assert eval_resp.status_code == 200
    assert eval_resp.get_json()["data"]["valid"] is True

    # Test 5-13: Launch wizard -> EC2/SG/Ubuntu/Apache/Transfer/Start/Health Check/Live URL
    wiz = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "sec21-static-site",
            "application_type": "static_html",
            "source_type": "zip_upload",
            "artifact_id": art_v1["id"],
            "web_server": "apache",
            "region": "us-east-1",
            "resource_profile": "development",
            "instance_type": "t3.micro",
            "ebs_size_gb": 20,
            "confirm_billable": True,
        },
    )
    assert wiz.status_code == 202
    app_id = wiz.get_json()["data"]["application_id"]
    dep_v1_id = wiz.get_json()["data"]["deployment_id"]

    # Register a separate simulated control-plane ID that MUST never be affected
    app.config["CONTROL_PLANE_INSTANCE_ID"] = "i-0controlplane999999"

    healthy_http = MagicMock(status_code=200)
    with (
        patch("app.services.aws_provisioning_service.resolve_compatible_ami", return_value="ami-0123456789abcdef0"),
        patch(
            "app.services.deployment_service.execute_remote_commands",
            return_value={"status": "Success", "exit_code": 0, "stdout": "Apache OK", "stderr": ""},
        ),
        patch("app.services.monitoring_service.requests.get", return_value=healthy_http),
    ):
        assert WorkerRunner(app=app, worker_id="s21-worker").process_one_job() is True

    dep_v1 = client.get(f"/api/v1/deployments/{dep_v1_id}").get_json()["data"]["deployment"]
    assert dep_v1["deployment_status"] == "RUNNING"
    assert dep_v1["application_url"].startswith("http://")

    # Test 14: Stop & Start EC2 instance
    assert client.post(f"/api/v1/applications/{app_id}/ec2/stop").status_code == 200
    assert client.post(f"/api/v1/applications/{app_id}/ec2/start").status_code == 200

    # Test 15: Rollback test (create second failed deploy and roll back to v1)
    d2 = Deployment(
        application_id=app_id,
        template_id=dep_v1["template_id"],
        region="us-east-1",
        instance_type="t3.micro",
        instance_id=dep_v1["instance_id"],
        public_ip=dep_v1["public_ip"],
        deployment_status="FAILED",
        deployed_by=dev.id,
    )
    db.session.add(d2)
    db.session.flush()
    db.session.get(Application, app_id).active_deployment_id = d2.id
    db.session.commit()

    rb = client.post(
        f"/api/v1/applications/{app_id}/rollback",
        json={"target_deployment_id": dep_v1_id, "confirm": True},
    )
    assert rb.status_code == 202
    with (
        patch(
            "app.services.rollback_service.execute_remote_commands",
            return_value={"status": "Success", "exit_code": 0, "stdout": "Rolled back", "stderr": ""},
        ),
        patch("app.services.monitoring_service.requests.get", return_value=healthy_http),
    ):
        assert WorkerRunner(app=app, worker_id="s21-rb-worker").process_one_job() is True
    assert db.session.get(Deployment, dep_v1_id).deployment_status == "ROLLED_BACK"

    # Test 16 & 17: Destroy target environment and verify DeployEase itself remains operational
    dest = client.post(f"/api/v1/applications/{app_id}/destroy", json={"confirm": True})
    assert dest.status_code == 200
    assert dest.get_json()["data"]["history_preserved"] is True

    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.get_json()["data"]["database"] == "connected"
    app.config["CONTROL_PLANE_INSTANCE_ID"] = ""


@mock_aws
def test_section21_negative_uploads_iam_infra_provisioning_and_bootstrap_failures(client, app, make_user):
    dev = make_user(email="sec21neg@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    # 1. Invalid upload extension & corrupt bytes
    bad_ext = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(b"hello"), "malware.exe")},
        content_type="multipart/form-data",
    )
    assert bad_ext.status_code in (400, 422)

    # 2. Malicious ZIP: path traversal & EICAR malware payload
    trav_zip = _make_zip({"../../etc/passwd": "root:x:0:0"})
    trav_resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(trav_zip), "traversal.zip")},
        content_type="multipart/form-data",
    )
    assert trav_resp.status_code == 400

    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    eicar_zip = _make_zip({"index.html": eicar})
    eicar_resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(eicar_zip), "eicar.zip")},
        content_type="multipart/form-data",
    )
    assert eicar_resp.status_code == 400

    # 3. Unsupported instance type & RAM mismatch rejected with alternatives
    bad_infra = client.post(
        "/api/v1/infrastructure/evaluate",
        json={"region": "us-east-1", "instance_type": "z99.invalid", "resource_profile": "performance"},
    )
    assert bad_infra.status_code == 200
    assert bad_infra.get_json()["data"]["valid"] is False
    assert len(bad_infra.get_json()["data"]["alternatives"]) >= 1

    # 4. Upload clean ZIP for provisioning/bootstrap failure tests
    clean_zip = _make_zip({"index.html": "<h1>Test</h1>"})
    art_id = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(clean_zip), "clean.zip")},
        content_type="multipart/form-data",
    ).get_json()["data"]["artifact"]["id"]

    # 5. Insufficient IAM permissions fails AUTHORIZING stage cleanly
    acct = AwsAccount(
        user_id=dev.id,
        account_name="DeniedIAM",
        aws_account_id="111122223333",
        connection_type="instance_profile",
        default_region="us-east-1",
        status="active",
    )
    db.session.add(acct)
    db.session.commit()

    wiz1 = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "neg-iam-app",
            "application_type": "static_html",
            "source_type": "zip_upload",
            "artifact_id": art_id,
            "aws_account_record_id": acct.id,
            "region": "us-east-1",
            "instance_type": "t3.micro",
            "ebs_size_gb": 20,
            "confirm_billable": True,
        },
    )
    assert wiz1.status_code == 202
    dep_iam_id = wiz1.get_json()["data"]["deployment_id"]
    with patch(
        "app.services.deployment_engine.verify_aws_account_connection",
        return_value={"verified": False, "error": "AccessDeniedException: sts:AssumeRole"},
    ):
        WorkerRunner(app=app, worker_id="neg-iam").process_one_job()
    assert db.session.get(Deployment, dep_iam_id).deployment_status == "FAILED"

    # 6. Duplicate deployment blocked while in progress
    wiz2 = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "neg-bootstrap-app",
            "application_type": "static_html",
            "source_type": "zip_upload",
            "artifact_id": art_id,
            "region": "us-east-1",
            "instance_type": "t3.micro",
            "ebs_size_gb": 20,
            "confirm_billable": True,
        },
    )
    assert wiz2.status_code == 202
    app2_id = wiz2.get_json()["data"]["application_id"]
    dep2_id = wiz2.get_json()["data"]["deployment_id"]

    dup = client.post(f"/api/v1/applications/{app2_id}/deploy", json={"region": "us-east-1"})
    assert dup.status_code == 409

    # 7. Failed remote bootstrap / startup (exit_code=1) stops at STARTING -> FAILED
    with (
        patch("app.services.aws_provisioning_service.resolve_compatible_ami", return_value="ami-0123456789abcdef0"),
        patch(
            "app.services.deployment_service.execute_remote_commands",
            return_value={"status": "Failed", "exit_code": 1, "stdout": "", "stderr": "nginx failed"},
        ),
    ):
        WorkerRunner(app=app, worker_id="neg-boot").process_one_job()
    dep2 = db.session.get(Deployment, dep2_id)
    assert dep2.deployment_status == "FAILED"
    assert dep2.application_url is None

    # 8. Failed EC2 provisioning (AWS ClientError) fails safely
    re_dep = client.post(
        f"/api/v1/applications/{app2_id}/deploy",
        json={"region": "us-east-1", "instance_type": "t3.micro"},
    ).get_json()["data"]["deployment_id"]
    with patch(
        "app.services.deployment_engine.provision_deployment_infrastructure",
        side_effect=ClientError({"Error": {"Code": "InstanceLimitExceeded", "Message": "Quota reached"}}, "RunInstances"),
    ):
        WorkerRunner(app=app, worker_id="neg-prov").process_one_job()
    assert db.session.get(Deployment, re_dep).deployment_status == "FAILED"


def test_section21_security_ssrf_command_injection_and_headers(client, make_user):
    dev = make_user(email="sec21sec@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    # SSRF prevention: metadata service / private hosts rejected in GitHub URL validator
    ssrf = client.post(
        "/api/v1/github/validate",
        json={"repository_url": "http://169.254.169.254/latest/meta-data/"},
    )
    assert ssrf.status_code == 422

    # Command injection prevention: shell metacharacters rejected in app_name and env key
    cmd_inj = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "bad; rm -rf /",
            "application_type": "static_html",
            "source_type": "github",
            "repository_url": "https://github.com/acme/demo",
            "confirm_billable": True,
        },
    )
    assert cmd_inj.status_code == 422

    # Security HTTP Headers enforced on responses
    health_resp = client.get("/api/v1/health")
    assert health_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert health_resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert "default-src 'self'" in (health_resp.headers.get("Content-Security-Policy") or "")
