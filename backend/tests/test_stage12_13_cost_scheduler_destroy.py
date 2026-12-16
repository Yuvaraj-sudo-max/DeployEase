"""Stages 12 & 13 tests: cost estimation, scheduling, resource inventory, and destruction."""

from __future__ import annotations

from datetime import datetime, timedelta

from moto import mock_aws
import boto3

from app.extensions import db
from app.models import (
    Application,
    Deployment,
    DeploymentTemplate,
    InstanceUptimeLog,
    ResourceTracking,
)
from app.models.base import utcnow
from app.services.cost_service import get_cost_overview
from app.services.scheduler_service import process_due_schedules


def _login(client, email: str):
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "StrongPass!123"}).status_code == 200


@mock_aws
def test_cost_scheduler_resources_and_safe_destruction(client, make_user):
    dev = make_user(email="opsdev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="prod-ops-app",
        repository_url="https://github.com/acme/prod-ops",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        environment_type="production",
        monthly_budget_usd=1.00,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    vpc_id = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    sg_id = ec2.create_security_group(GroupName="ops-sg", Description="ops", VpcId=vpc_id)["GroupId"]
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]
    inst_id = ec2.run_instances(ImageId=ami_id, InstanceType="t3.micro", MinCount=1, MaxCount=1, SecurityGroupIds=[sg_id])["Instances"][0]["InstanceId"]

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        instance_id=inst_id,
        security_group_id=sg_id,
        repository_branch="main",
        deployment_status="RUNNING",
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()
    app_obj.active_deployment_id = dep.id

    db.session.add(
        ResourceTracking(
            application_id=app_obj.id,
            deployment_id=dep.id,
            resource_id=inst_id,
            resource_type="ec2_instance",
            region="us-east-1",
            instance_type="t3.micro",
            resource_status="running",
            owner_id=dev.id,
        )
    )
    db.session.add(
        ResourceTracking(
            application_id=app_obj.id,
            deployment_id=dep.id,
            resource_id=sg_id,
            resource_type="security_group",
            region="us-east-1",
            resource_status="active",
            owner_id=dev.id,
        )
    )
    # 200 running hours on t3.micro ($0.0104/hr = $2.08 > $1.00 budget)
    db.session.add(
        InstanceUptimeLog(
            application_id=app_obj.id,
            instance_id=inst_id,
            started_at=utcnow() - timedelta(hours=200),
        )
    )
    db.session.commit()

    # 1. Cost estimation & budget warning
    cost = get_cost_overview(user=dev)
    assert cost["summary"]["total_estimated_cost_usd"] >= 2.0
    assert any(w["type"] == "budget_exceeded" for w in cost["warnings"])

    _login(client, dev.email)

    # 2. Production shutdown schedule rejected without explicit authorization
    bad_sched = client.post(
        "/api/v1/schedules",
        json={
            "application_id": app_obj.id,
            "task_type": "stop",
            "schedule_mode": "weekdays",
            "scheduled_time": "19:00",
            "timezone": "UTC",
            "authorize_production": False,
        },
    )
    assert bad_sched.status_code == 403

    good_sched = client.post(
        "/api/v1/schedules",
        json={
            "application_id": app_obj.id,
            "task_type": "stop",
            "schedule_mode": "weekdays",
            "scheduled_time": "19:00",
            "timezone": "UTC",
            "authorize_production": True,
        },
    )
    assert good_sched.status_code == 201

    # Execute due weekday schedule (Wednesday 2026-12-16 19:00 UTC) and verify duplicate guard
    wed = datetime(2026, 12, 16, 19, 0, 0)
    assert process_due_schedules(now_utc=wed) == 1
    assert process_due_schedules(now_utc=wed) == 0

    # 3. Destruction requires exact app_name for production
    bad_destroy = client.post(
        f"/api/v1/applications/{app_obj.id}/destroy",
        json={"confirm": True, "confirm_app_name": "wrong-name"},
    )
    assert bad_destroy.status_code == 400

    good_destroy = client.post(
        f"/api/v1/applications/{app_obj.id}/destroy",
        json={"confirm": True, "confirm_app_name": "prod-ops-app"},
    )
    assert good_destroy.status_code == 200
    ddata = good_destroy.get_json()["data"]
    assert inst_id in ddata["terminated_instances"]
    assert sg_id in ddata["deleted_security_groups"]
    assert ddata["history_preserved"] is True
    assert db.session.get(Deployment, dep.id) is not None
