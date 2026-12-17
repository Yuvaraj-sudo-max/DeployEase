"""Stage 13 tests: Combined EC2 + EBS cost estimation, account spending/instance limits, and schedule editing."""

from __future__ import annotations

from datetime import timedelta

from app.extensions import db
from app.models import (
    Application,
    AwsAccount,
    Deployment,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    InstanceUptimeLog,
    ResourceTracking,
)
from app.models.base import utcnow


def test_stage13_cost_ebs_limits_and_schedule_edit(client, make_user):
    dev = make_user(email="stage13dev@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    acct = AwsAccount(
        user_id=dev.id,
        account_name="Stage 13 Budget Account",
        aws_account_id="123456789012",
        connection_type="instance_profile",
        default_region="us-east-1",
        status="active",
        max_instances=1,
        monthly_spending_limit_usd=5.0,
    )
    db.session.add(acct)
    db.session.flush()

    tpl = DeploymentTemplate.query.filter_by(application_type="nodejs").first()
    app_obj = Application(
        app_name="stage13-cost-node",
        source_type="github",
        repository_url="https://github.com/acme/stage13",
        branch_name="main",
        deployment_type="nodejs",
        template_id=tpl.id,
        environment_type="testing",
        aws_account_record_id=acct.id,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        aws_account_record_id=acct.id,
        region="us-east-1",
        instance_type="t3.micro",
        storage_gb=50,
        instance_id="i-0stage13cost",
        deployment_status="RUNNING",
        progress_pct=100,
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()
    app_obj.active_deployment_id = dep.id

    ec2_rec = Ec2Instance(
        application_id=app_obj.id,
        deployment_id=dep.id,
        aws_account_record_id=acct.id,
        instance_id="i-0stage13cost",
        region="us-east-1",
        instance_type="t3.micro",
        state="running",
    )
    db.session.add(ec2_rec)
    db.session.flush()

    db.session.add(
        EbsVolume(
            application_id=app_obj.id,
            deployment_id=dep.id,
            ec2_instance_record_id=ec2_rec.id,
            volume_id="vol-s13",
            size_gb=50,
            volume_type="gp3",
            encrypted=True,
            status="in-use",
        )
    )
    db.session.add(
        ResourceTracking(
            application_id=app_obj.id,
            deployment_id=dep.id,
            resource_id="i-0stage13cost",
            resource_type="ec2_instance",
            region="us-east-1",
            instance_type="t3.micro",
            resource_status="running",
            owner_id=dev.id,
        )
    )
    db.session.add(
        InstanceUptimeLog(
            application_id=app_obj.id,
            instance_id="i-0stage13cost",
            started_at=utcnow() - timedelta(hours=10),
        )
    )
    db.session.commit()

    # 1. Cost overview includes EBS (50 GiB * $0.08 = $4.00/mo) + EC2 ($0.0104 * 730 = $7.59/mo) = $11.59 > $5 limit
    cost_resp = client.get("/api/v1/costs/overview")
    assert cost_resp.status_code == 200
    cost_data = cost_resp.get_json()["data"]
    assert cost_data["summary"]["ebs_monthly_usd"] == 4.0
    assert cost_data["summary"]["projected_monthly_cost_usd"] > 11.0
    warning_types = {w["type"] for w in cost_data["warnings"]}
    assert "instance_limit_reached" in warning_types
    assert "spending_limit_exceeded" in warning_types

    # 2. Update AWS account limits via PATCH /limits
    lim_resp = client.patch(
        f"/api/v1/aws-accounts/{acct.id}/limits",
        json={"max_instances": 5, "monthly_spending_limit_usd": 100.0},
    )
    assert lim_resp.status_code == 200
    assert lim_resp.get_json()["data"]["account"]["max_instances"] == 5

    # 3. Create & edit a scheduled task via PUT /api/v1/schedules/<id>
    create_sched = client.post(
        "/api/v1/schedules",
        json={
            "application_id": app_obj.id,
            "task_type": "stop",
            "schedule_mode": "daily",
            "scheduled_time": "22:00",
            "timezone": "UTC",
        },
    )
    assert create_sched.status_code == 201
    sched_id = create_sched.get_json()["data"]["id"]

    edit_sched = client.put(
        f"/api/v1/schedules/{sched_id}",
        json={
            "task_type": "start",
            "schedule_mode": "weekdays",
            "scheduled_time": "08:30",
            "timezone": "Asia/Kolkata",
        },
    )
    assert edit_sched.status_code == 200
    edited = edit_sched.get_json()["data"]
    assert edited["task_type"] == "start"
    assert edited["schedule_mode"] == "weekdays"
    assert edited["timezone"] == "Asia/Kolkata"
