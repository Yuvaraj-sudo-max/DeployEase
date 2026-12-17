"""Stage 15 tests: Administrator Dashboard overview metrics, RBAC guard, and HTML rendering."""

from __future__ import annotations

from app.extensions import db
from app.models import (
    Application,
    AwsAccount,
    Deployment,
    DeploymentTemplate,
    ResourceTracking,
)


def test_stage15_admin_dashboard_overview_and_rbac(client, make_user):
    dev = make_user(email="stage15dev@example.com", role="developer")
    admin = make_user(email="stage15admin@example.com", role="admin")

    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="stage15-admin-app",
        source_type="github",
        repository_url="https://github.com/acme/s15",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    db.session.add_all(
        [
            Deployment(
                application_id=app_obj.id,
                template_id=tpl.id,
                region="us-east-1",
                instance_type="t3.micro",
                deployment_status="RUNNING",
                progress_pct=100,
                deployed_by=dev.id,
            ),
            Deployment(
                application_id=app_obj.id,
                template_id=tpl.id,
                region="us-east-1",
                instance_type="t3.micro",
                deployment_status="FAILED",
                progress_pct=40,
                deployed_by=dev.id,
            ),
            ResourceTracking(
                application_id=app_obj.id,
                resource_id="i-0s15admin",
                resource_type="ec2_instance",
                region="us-east-1",
                instance_type="t3.micro",
                resource_status="running",
                owner_id=dev.id,
            ),
            AwsAccount(
                user_id=dev.id,
                account_name="Dev Account",
                aws_account_id="999988887777",
                connection_type="cross_account_role",
                default_region="ap-south-1",
                status="active",
            ),
        ]
    )
    db.session.commit()

    # 1. Developer cannot access Admin Dashboard or API
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/admin/overview").status_code == 403
    assert client.get("/admin").status_code == 403

    # 2. Admin retrieves real aggregated metrics and renders dashboard HTML
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": admin.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )
    ov = client.get("/api/v1/admin/overview")
    assert ov.status_code == 200
    data = ov.get_json()["data"]
    assert data["metrics"]["total_users"] >= 2
    assert data["metrics"]["total_applications"] >= 1
    assert data["metrics"]["total_deployments"] >= 2
    assert data["metrics"]["successful_deployments"] >= 1
    assert data["metrics"]["failed_deployments"] >= 1
    assert data["metrics"]["active_ec2_instances"] >= 1
    assert data["analytics"]["by_stack"]["flask"] >= 2
    assert len(data["aws_connections"]) >= 1
    assert len(data["templates"]) == 7

    page = client.get("/admin")
    assert page.status_code == 200
    assert b"Platform Administration Overview" in page.data
