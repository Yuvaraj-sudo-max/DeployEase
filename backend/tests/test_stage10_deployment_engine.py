"""Stage 10 tests: Unified 23-step deployment engine, S3 ZIP + GitHub pipelines, stages, health gate, and cancellation."""

from __future__ import annotations

import io
import zipfile
from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import (
    Application,
    ApplicationArtifact,
    CostEstimate,
    Deployment,
    DeploymentEvent,
    DeploymentLog,
    EbsVolume,
    Ec2Instance,
    SecurityGroup,
)
from worker import WorkerRunner


def _make_zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    return buf.getvalue()


@mock_aws
def test_stage10_one_click_zip_deployment_pipeline(client, app, make_user):
    dev = make_user(email="stage10zip@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    # Ensure AMI exists in Moto ap-south-1
    ec2 = boto3.client("ec2", region_name="ap-south-1")
    ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1)

    zip_bytes = _make_zip_bytes(
        {
            "app.py": "from flask import Flask\napp = Flask(__name__)\n",
            "requirements.txt": "flask==3.1.0\n",
        }
    )
    up_resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(zip_bytes), "stage10-flask.zip")},
        content_type="multipart/form-data",
    )
    assert up_resp.status_code == 201
    artifact_id = up_resp.get_json()["data"]["artifact"]["id"]

    # Add an application secret to verify redaction
    wizard_resp = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "stage10-zip-flask",
            "app_version": "1.2.0",
            "description": "Stage 10 automated ZIP deployment test",
            "application_type": "flask",
            "environment_type": "production",
            "source_type": "zip_upload",
            "artifact_id": artifact_id,
            "entry_point": "app:app",
            "application_port": 5000,
            "web_server": "nginx",
            "region": "ap-south-1",
            "resource_profile": "standard",
            "instance_type": "t3.small",
            "ebs_size_gb": 30,
            "confirm_billable": True,
            "idempotency_key": "stage10-zip-idem-1",
        },
    )
    assert wizard_resp.status_code == 202
    dep_id = wizard_resp.get_json()["data"]["deployment_id"]
    app_id = wizard_resp.get_json()["data"]["application_id"]

    # Store an app secret env var before worker execution
    assert (
        client.post(
            f"/api/v1/applications/{app_id}/env",
            json={
                "variable_name": "JWT_SECRET",
                "variable_value": "SuperSecretStage10Value!",
                "is_sensitive": True,
            },
        ).status_code
        == 200
    )

    captured_commands: list[str] = []

    def _mock_ssm(instance_id, region, commands):
        captured_commands.extend(commands)
        return {
            "status": "Success",
            "exit_code": 0,
            "stdout": "Bootstrapped OK with JWT_SECRET=SuperSecretStage10Value!",
            "stderr": "",
        }

    healthy_http = MagicMock(status_code=200)
    with (
        patch("app.services.aws_provisioning_service.resolve_compatible_ami", return_value="ami-0abc123456789def0"),
        patch("app.services.deployment_service.execute_remote_commands", side_effect=_mock_ssm),
        patch("app.services.monitoring_service.requests.get", return_value=healthy_http),
    ):
        runner = WorkerRunner(app=app, worker_id="stage10-worker")
        assert runner.process_one_job() is True

    dep = db.session.get(Deployment, dep_id)
    assert dep.deployment_status == "RUNNING"
    assert dep.progress_pct == 100
    assert dep.instance_id.startswith("i-")
    assert dep.application_url.startswith("http://")
    assert dep.completed_at is not None

    # Verify full derived stage timeline recorded in DeploymentEvent
    stages = [
        e.to_status
        for e in DeploymentEvent.query.filter_by(deployment_id=dep.id)
        .order_by(DeploymentEvent.id.asc())
        .all()
    ]
    assert stages == [
        "PENDING",
        "VALIDATING",
        "AUTHORIZING",
        "UPLOADING",
        "PROVISIONING",
        "INITIALIZING",
        "INSTALLING",
        "TRANSFERRING",
        "CONFIGURING",
        "STARTING",
        "HEALTH_CHECKING",
        "RUNNING",
    ]

    # Verify EC2/EBS/SG/Cost DB inventory
    ec2_rec = Ec2Instance.query.filter_by(deployment_id=dep.id).first()
    assert ec2_rec is not None
    assert ec2_rec.state == "running"
    assert ec2_rec.ssm_status == "Online"
    assert db.session.get(Application, app_id).current_status == "Running"
    assert EbsVolume.query.filter_by(deployment_id=dep.id).first().size_gb == 30
    assert SecurityGroup.query.filter_by(deployment_id=dep.id).first() is not None
    assert CostEstimate.query.filter_by(deployment_id=dep.id).first() is not None

    # Verify bootstrap & ZIP presigned transfer commands were constructed without leaking secrets in logs
    joined_cmds = "\n".join(captured_commands)
    assert "/opt/deployease/runtime/bootstrap/configure_application.sh" in joined_cmds
    assert "/opt/deployease/runtime/templates/flask/deploy.sh" in joined_cmds
    assert "SOURCE_TYPE=zip_upload" in joined_cmds
    assert "ARTIFACT_URL=" in joined_cmds

    all_logs = "\n".join(
        l.log_content for l in DeploymentLog.query.filter_by(deployment_id=dep.id).all()
    )
    assert "SuperSecretStage10Value!" not in all_logs
    assert "X-Amz-Signature" not in all_logs


@mock_aws
def test_stage10_health_check_gate_blocks_running_on_failure(client, app, make_user):
    dev = make_user(email="stage10fail@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    zip_bytes = _make_zip_bytes({"index.html": "<h1>Static Site</h1>"})
    up_resp = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(zip_bytes), "broken-static.zip")},
        content_type="multipart/form-data",
    )
    artifact_id = up_resp.get_json()["data"]["artifact"]["id"]

    wizard_resp = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "stage10-health-fail",
            "application_type": "static_html",
            "source_type": "zip_upload",
            "artifact_id": artifact_id,
            "region": "us-east-1",
            "resource_profile": "development",
            "instance_type": "t3.micro",
            "ebs_size_gb": 20,
            "confirm_billable": True,
        },
    )
    assert wizard_resp.status_code == 202
    dep_id = wizard_resp.get_json()["data"]["deployment_id"]
    app_id = wizard_resp.get_json()["data"]["application_id"]

    unhealthy_http = MagicMock(status_code=503)
    with (
        patch("app.services.aws_provisioning_service.resolve_compatible_ami", return_value="ami-0abc123456789def0"),
        patch(
            "app.services.deployment_service.execute_remote_commands",
            return_value={"status": "Success", "exit_code": 0, "stdout": "OK", "stderr": ""},
        ),
        patch("app.services.monitoring_service.requests.get", return_value=unhealthy_http),
    ):
        runner = WorkerRunner(app=app, worker_id="stage10-fail-worker")
        runner.process_one_job()

    dep = db.session.get(Deployment, dep_id)
    app_obj = db.session.get(Application, app_id)
    assert dep.deployment_status == "FAILED"
    assert dep.progress_pct == 95
    assert "HEALTH_CHECK_FAILED" in (dep.error_summary or "") or "503" in (dep.error_summary or "")
    assert app_obj.current_status == "Failed"


def test_stage10_cancel_pending_deployment_sets_cancelled(client, app, make_user):
    dev = make_user(email="stage10cancel@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    from app.models import DeploymentTemplate

    tpl = DeploymentTemplate.query.filter_by(application_type="static_html").first()
    app_obj = Application(
        app_name="stage10-cancel-app",
        source_type="github",
        repository_url="https://github.com/acme/static-site",
        branch_name="main",
        deployment_type="static_html",
        template_id=tpl.id,
        application_port=80,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    resp = client.post(
        f"/api/v1/applications/{app_obj.id}/deploy",
        json={"region": "us-east-1", "instance_type": "t3.micro", "storage_gb": 20},
    )
    assert resp.status_code == 202
    dep_id = resp.get_json()["data"]["deployment_id"]

    cancel_resp = client.post(f"/api/v1/deployments/{dep_id}/cancel")
    assert cancel_resp.status_code == 200

    dep_detail = client.get(f"/api/v1/deployments/{dep_id}").get_json()["data"]["deployment"]
    assert dep_detail["deployment_status"] == "CANCELLED"
    assert dep_detail["progress_pct"] == 0
