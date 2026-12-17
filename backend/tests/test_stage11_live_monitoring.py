"""Stage 11 tests: Live progress API, stage checklist, Application Success Page, Degraded health & CloudWatch."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import (
    Application,
    Deployment,
    DeploymentConfiguration,
    DeploymentEvent,
    DeploymentTemplate,
    Ec2Instance,
)
from app.services.monitoring_service import run_single_health_check


def test_stage11_deployment_progress_checklist_and_success_page(client, make_user):
    dev = make_user(email="stage11dev@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="stage11-live-app",
        source_type="github",
        repository_url="https://github.com/acme/stage11-app",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        application_port=5000,
        web_server="nginx",
        current_status="Deploying",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="ap-south-1",
        instance_type="t3.small",
        storage_gb=30,
        instance_id="i-0stage11abc",
        public_ip="13.232.10.25",
        application_url="http://13.232.10.25/",
        deployment_status="HEALTH_CHECKING",
        progress_pct=95,
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()

    db.session.add(
        DeploymentConfiguration(
            application_id=app_obj.id,
            deployment_id=dep.id,
            region="ap-south-1",
            os_name="Ubuntu 24.04 LTS",
            resource_profile="standard",
            instance_type="t3.small",
            vcpu=2,
            ram_gib=2.0,
            ebs_size_gb=30,
            ebs_volume_type="gp3",
            web_server="nginx",
        )
    )
    db.session.add(
        Ec2Instance(
            application_id=app_obj.id,
            deployment_id=dep.id,
            instance_id="i-0stage11abc",
            region="ap-south-1",
            instance_type="t3.small",
            vcpu=2,
            ram_gib=2.0,
            public_ip="13.232.10.25",
            private_ip="10.0.1.44",
            state="running",
            ssm_status="Online",
        )
    )
    for st in ("PENDING", "VALIDATING", "PROVISIONING", "HEALTH_CHECKING"):
        db.session.add(
            DeploymentEvent(
                deployment_id=dep.id,
                from_status=None,
                to_status=st,
                message=f"Entered {st}",
            )
        )
    db.session.commit()

    # While HEALTH_CHECKING, application_url MUST NOT be exposed as live
    detail_pending = client.get(f"/api/v1/deployments/{dep.id}").get_json()["data"]["deployment"]
    assert detail_pending["progress_pct"] == 95
    assert detail_pending["application_url"] is None
    assert detail_pending["ec2_instance"]["private_ip"] == "10.0.1.44"
    assert detail_pending["infrastructure"]["os_name"] == "Ubuntu 24.04 LTS"
    assert any(s["stage"] == "HEALTH_CHECKING" and s["status"] == "IN_PROGRESS" for s in detail_pending["stage_checklist"])

    # Transition to RUNNING exposes live URL and marks all checklist steps COMPLETE
    dep.deployment_status = "RUNNING"
    dep.progress_pct = 100
    app_obj.current_status = "Running"
    app_obj.active_deployment_id = dep.id
    db.session.add(
        DeploymentEvent(
            deployment_id=dep.id,
            from_status="HEALTH_CHECKING",
            to_status="RUNNING",
            message="Live at http://13.232.10.25/",
        )
    )
    db.session.commit()

    detail_live = client.get(f"/api/v1/deployments/{dep.id}").get_json()["data"]["deployment"]
    assert detail_live["application_url"] == "http://13.232.10.25/"
    assert all(s["status"] == "COMPLETE" for s in detail_live["stage_checklist"])

    assert client.get(f"/deployments/{dep.id}").status_code == 200
    assert client.get(f"/deployments/{dep.id}/progress").status_code == 200
    succ_page = client.get(f"/deployments/{dep.id}/success")
    assert succ_page.status_code == 200
    assert b"Application Deployment Summary" in succ_page.data


@mock_aws
def test_stage11_monitoring_degraded_and_cloudwatch_metrics(client, make_user):
    dev = make_user(email="stage11mon@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    tpl = DeploymentTemplate.query.filter_by(application_type="static_html").first()
    app_obj = Application(
        app_name="stage11-mon-app",
        source_type="github",
        repository_url="https://github.com/acme/stage11-mon",
        branch_name="main",
        deployment_type="static_html",
        template_id=tpl.id,
        application_port=80,
        current_status="Running",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    iid = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        instance_id=iid,
        public_ip="54.88.1.2",
        deployment_status="RUNNING",
        progress_pct=100,
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()
    app_obj.active_deployment_id = dep.id
    db.session.add(
        Ec2Instance(
            application_id=app_obj.id,
            deployment_id=dep.id,
            instance_id=iid,
            region="us-east-1",
            instance_type="t3.micro",
            state="running",
            ssm_status="Online",
        )
    )
    db.session.commit()

    # Probe with degraded latency threshold
    slow_http = MagicMock(status_code=200)
    with patch("app.services.monitoring_service.requests.get", return_value=slow_http):
        rec = run_single_health_check(app_obj, dep, degraded_threshold_ms=-1.0)
        assert rec.health_status == "Degraded"

    mon_resp = client.get(f"/api/v1/applications/{app_obj.id}/health")
    assert mon_resp.status_code == 200
    data = mon_resp.get_json()["data"]
    assert data["health_status"] == "Degraded"
    assert data["app_service_status"] == "Running"
    assert data["instance_status"] == "running"
    assert data["cloudwatch"]["available"] is True
    assert "CPUUtilization" in data["cloudwatch"]["metrics"]
