"""Stage 6 tests: infra catalog, RAM/EBS/SSH checks, alternatives, cost summary, and deploy wizard."""

from __future__ import annotations

import io
import zipfile

from app.extensions import db
from app.models import (
    Application,
    ApplicationArtifact,
    CostEstimate,
    Deployment,
    DeploymentConfiguration,
)


def _login(client, email: str):
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )


def test_infra_catalog_evaluation_ram_alternatives_and_ssh_guard(client, make_user):
    dev = make_user(email="infradev@example.com")
    _login(client, dev.email)

    assert client.get("/deploy/new").status_code == 200

    cat = client.get("/api/v1/infrastructure/catalog?region=ap-south-1")
    assert cat.status_code == 200
    data = cat.get_json()["data"]
    assert any(r["code"] == "ap-south-2" for r in data["regions"])
    assert any(o["id"] == "ubuntu-24.04" for o in data["os_options"])
    assert any(i["instance_type"] == "t3.medium" and i["ram_gib"] == 4.0 for i in data["instances"])

    # Selecting t3.micro (1 GiB) for Performance profile (4 GiB min) fails with compatible alternatives
    eval_bad = client.post(
        "/api/v1/infrastructure/evaluate",
        json={
            "region": "ap-south-1",
            "instance_type": "t3.micro",
            "resource_profile": "performance",
            "ebs_size_gb": 50,
            "ssh_enabled": True,
            "authorized_ssh_cidr": "0.0.0.0/0",
        },
    )
    assert eval_bad.status_code == 200
    res_bad = eval_bad.get_json()["data"]
    assert res_bad["valid"] is False
    assert any("1.0 GiB RAM" in e for e in res_bad["errors"])
    assert any("0.0.0.0/0" in e for e in res_bad["errors"])
    assert any(alt["instance_type"] == "t3.medium" for alt in res_bad["alternatives"])

    # Valid selection returns EC2 + EBS cost estimate and SG rules
    eval_ok = client.post(
        "/api/v1/infrastructure/evaluate",
        json={
            "region": "ap-south-1",
            "instance_type": "t3.medium",
            "resource_profile": "performance",
            "ebs_size_gb": 50,
            "ebs_volume_type": "gp3",
            "http_enabled": True,
            "https_enabled": True,
            "ssh_enabled": False,
        },
    )
    res_ok = eval_ok.get_json()["data"]
    assert res_ok["valid"] is True
    assert res_ok["cost_estimate"]["ec2_hourly_usd"] == 0.0448
    assert res_ok["cost_estimate"]["ebs_hourly_usd"] > 0
    assert len(res_ok["security_group_rules"]) == 2


def test_one_click_deploy_wizard_creates_app_config_cost_and_job(client, make_user):
    dev = make_user(email="wizdev@example.com")
    _login(client, dev.email)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<h1>Wizard Live</h1>")

    up = client.post(
        "/api/v1/artifacts/upload",
        data={"file": (io.BytesIO(buf.getvalue()), "landing.zip")},
        content_type="multipart/form-data",
    )
    art_id = up.get_json()["data"]["artifact"]["id"]

    # Missing billable confirmation rejected
    no_confirm = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "wizard-site",
            "application_type": "static_html",
            "source_type": "zip_upload",
            "artifact_id": art_id,
            "confirm_billable": False,
        },
    )
    assert no_confirm.status_code == 400

    # Confirmed wizard submission queues deployment
    ok = client.post(
        "/api/v1/infrastructure/deploy-wizard",
        json={
            "app_name": "wizard-site",
            "app_version": "2.0.0",
            "application_type": "static_html",
            "environment_type": "development",
            "source_type": "zip_upload",
            "artifact_id": art_id,
            "web_server": "nginx",
            "region": "ap-south-1",
            "os_id": "ubuntu-24.04",
            "resource_profile": "development",
            "instance_type": "t3.micro",
            "ebs_size_gb": 20,
            "ebs_volume_type": "gp3",
            "ebs_encrypted": True,
            "ebs_delete_on_termination": True,
            "http_enabled": True,
            "ssh_enabled": False,
            "confirm_billable": True,
            "idempotency_key": "wiz-key-1",
        },
    )
    assert ok.status_code == 202
    body = ok.get_json()["data"]
    assert body["deployment_status"] == "PENDING"

    app_obj = Application.query.filter_by(app_name="wizard-site").first()
    assert app_obj is not None
    assert app_obj.source_type == "zip_upload"
    assert db.session.get(ApplicationArtifact, art_id).deployment_id == body["deployment_id"]
    assert DeploymentConfiguration.query.filter_by(deployment_id=body["deployment_id"]).count() == 1
    assert CostEstimate.query.filter_by(deployment_id=body["deployment_id"]).count() == 1
    assert db.session.get(Deployment, body["deployment_id"]) is not None
