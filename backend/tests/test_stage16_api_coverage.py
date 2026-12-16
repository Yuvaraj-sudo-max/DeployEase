"""Expanded Stage 16 integration tests covering all remaining API routes and services."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import Application, Deployment, DeploymentTemplate, Notification, ResourceTracking


def _login(client, email: str):
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )


@mock_aws
def test_full_api_routes_applications_deployments_ops_and_admin(client, make_user):
    dev = make_user(email="apidev@example.com")
    admin = make_user(email="apiadmin@example.com", role="admin")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()

    _login(client, dev.email)

    # 1. Create, list, filter, update, delete undeployed app
    c1 = client.post(
        "/api/v1/applications",
        json={
            "app_name": "temp-app",
            "repository_url": "https://github.com/acme/temp",
            "branch_name": "main",
            "deployment_type": "flask",
            "template_id": tpl.id,
        },
    )
    assert c1.status_code == 201
    temp_id = c1.get_json()["data"]["application"]["id"]
    assert client.get("/api/v1/applications?search=temp&type=flask&status=Registered").status_code == 200
    assert client.put(f"/api/v1/applications/{temp_id}", json={"description": "updated"}).status_code == 200
    assert client.delete(f"/api/v1/applications/{temp_id}").status_code == 200

    # 2. Create main app for deployment, monitoring, service/EC2, resources, schedules
    c2 = client.post(
        "/api/v1/applications",
        json={
            "app_name": "cov-flask-app",
            "repository_url": "https://github.com/acme/cov-flask",
            "branch_name": "main",
            "deployment_type": "flask",
            "template_id": tpl.id,
            "application_port": 5000,
        },
    )
    app_id = c2.get_json()["data"]["application"]["id"]

    # Validation API route
    val_resp = client.post(
        f"/api/v1/applications/{app_id}/validate",
        json={"check_aws_live": False, "check_github_live": False},
    )
    assert val_resp.status_code == 200

    # GitHub branches & commits API routes
    mock_branches = MagicMock(status_code=200)
    mock_branches.json.return_value = [{"name": "main", "commit": {"sha": "abc123"}}]
    with patch("app.services.github_service.requests.get", return_value=mock_branches):
        assert client.get(f"/api/v1/applications/{app_id}/github/branches").status_code == 200

    mock_commit = MagicMock(status_code=200)
    mock_commit.json.return_value = {
        "sha": "abc123",
        "commit": {"message": "feat: init", "author": {"name": "Dev", "date": "2026-12-16"}},
    }
    with patch("app.services.github_service.requests.get", return_value=mock_commit):
        assert client.get(f"/api/v1/applications/{app_id}/github/commits?branch=main").status_code == 200

    # Env vars save, apply (fails before deploy), delete
    env_add = client.post(
        f"/api/v1/applications/{app_id}/env",
        json={"variable_name": "API_MODE", "variable_value": "staging", "is_sensitive": False},
    )
    var_id = env_add.get_json()["data"]["variable"]["id"]
    assert client.delete(f"/api/v1/applications/{app_id}/env/{var_id}").status_code == 200

    # Queue deployment and cancel it while PENDING
    q_resp = client.post(f"/api/v1/applications/{app_id}/deploy", json={"region": "us-east-1"})
    dep_id = q_resp.get_json()["data"]["deployment_id"]
    assert client.get("/api/v1/deployments").status_code == 200
    assert client.get(f"/api/v1/deployments/{dep_id}").status_code == 200
    assert client.get(f"/api/v1/deployments/{dep_id}/logs").status_code == 200
    assert client.post(f"/api/v1/deployments/{dep_id}/cancel").status_code == 200

    # Attach Moto EC2 + SG to test server controls, health probe, resources, costs, notifications
    ec2 = boto3.client("ec2", region_name="us-east-1")
    vpc_id = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    sg_id = ec2.create_security_group(GroupName="cov-sg", Description="cov", VpcId=vpc_id)["GroupId"]
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]
    inst_id = ec2.run_instances(
        ImageId=ami_id, InstanceType="t3.micro", MinCount=1, MaxCount=1, SecurityGroupIds=[sg_id]
    )["Instances"][0]["InstanceId"]

    dep = db.session.get(Deployment, dep_id)
    dep.instance_id = inst_id
    dep.security_group_id = sg_id
    dep.public_ip = "54.10.20.30"
    dep.deployment_status = "RUNNING"
    app_obj = db.session.get(Application, app_id)
    app_obj.active_deployment_id = dep_id
    app_obj.current_status = "Running"
    db.session.add(
        ResourceTracking(
            application_id=app_id,
            deployment_id=dep_id,
            resource_id=inst_id,
            resource_type="ec2_instance",
            region="us-east-1",
            instance_type="t3.micro",
            resource_status="stopped",
            owner_id=dev.id,
        )
    )
    db.session.add(
        ResourceTracking(
            application_id=app_id,
            deployment_id=dep_id,
            resource_id=sg_id,
            resource_type="security_group",
            region="us-east-1",
            resource_status="active",
            owner_id=dev.id,
        )
    )
    db.session.commit()

    # Service control + Env apply + Health probe
    with patch(
        "app.routes.applications.execute_remote_commands",
        return_value={"status": "Success", "exit_code": 0, "stdout": "ok", "stderr": ""},
    ):
        assert client.post(f"/api/v1/applications/{app_id}/service/restart").status_code == 200
    with patch(
        "app.routes.env_config.execute_remote_commands",
        return_value={"status": "Success", "exit_code": 0, "stdout": "ok", "stderr": ""},
    ):
        assert client.post(f"/api/v1/applications/{app_id}/env/apply").status_code == 200
    with patch("app.services.monitoring_service.requests.get", return_value=MagicMock(status_code=200)):
        assert client.post(f"/api/v1/applications/{app_id}/health/check").status_code == 200
    assert client.get(f"/api/v1/applications/{app_id}/health").status_code == 200

    # EC2 status & control
    assert client.get(f"/api/v1/applications/{app_id}/ec2/status").status_code == 200
    assert client.post(f"/api/v1/applications/{app_id}/ec2/stop").status_code == 200
    assert client.post(f"/api/v1/applications/{app_id}/ec2/start").status_code == 200
    assert client.post(f"/api/v1/applications/{app_id}/ec2/reboot").status_code == 200

    # Resources, Costs, Schedules, Notifications, Dashboard Charts
    res_resp = client.get("/api/v1/resources")
    assert res_resp.status_code == 200
    assert len(res_resp.get_json()["data"]["resources"]) == 2
    assert client.get("/api/v1/costs/overview").status_code == 200
    assert client.get("/api/v1/dashboard/charts").status_code == 200

    sched = client.post(
        "/api/v1/schedules",
        json={
            "application_id": app_id,
            "task_type": "start",
            "schedule_mode": "daily",
            "scheduled_time": "08:30",
            "timezone": "UTC",
        },
    )
    sched_id = sched.get_json()["data"]["id"]
    assert client.get("/api/v1/schedules").status_code == 200
    assert client.patch(f"/api/v1/schedules/{sched_id}/toggle").status_code == 200
    assert client.delete(f"/api/v1/schedules/{sched_id}").status_code == 200

    notif = Notification.query.filter_by(user_id=dev.id).first()
    assert client.get("/api/v1/notifications?unread_only=true").status_code == 200
    if notif:
        assert client.patch(f"/api/v1/notifications/{notif.id}/read").status_code == 200
    assert client.post("/api/v1/notifications/read-all").status_code == 200
    client.post("/api/v1/auth/logout")

    # Admin templates create, settings, AWS STS check
    _login(client, admin.email)
    tpl_create = client.post(
        "/api/v1/templates",
        json={
            "template_name": "Custom Flask WSGI",
            "application_type": "flask",
            "script_path": "deployment/templates/flask/deploy.sh",
            "default_port": 8000,
            "version": "2.0.0",
        },
    )
    assert tpl_create.status_code == 201
    new_tpl_id = tpl_create.get_json()["data"]["template"]["id"]
    assert client.get(f"/api/v1/templates/{new_tpl_id}").status_code == 200
    assert client.put("/api/v1/admin/settings", json={"default_aws_region": "us-east-1"}).status_code == 200
    assert client.get("/api/v1/admin/settings").status_code == 200
    assert client.get("/api/v1/admin/aws-verify?region=us-east-1").status_code == 200
