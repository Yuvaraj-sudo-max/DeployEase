"""Stage 3 tests: all 24 UI routes, RBAC page guards, and dashboard analytics API."""

from __future__ import annotations

from datetime import timedelta

from app.extensions import db
from app.models import Application, Deployment, DeploymentTemplate
from app.models.base import utcnow


def _login(client, email: str, password: str = "StrongPass!123"):
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200


def test_all_24_pages_render_with_proper_rbac(client, make_user):
    dev = make_user(email="uidev@example.com", role="developer")
    admin = make_user(email="uiadmin@example.com", role="admin")

    # Public auth pages (1-3)
    for path in ("/login", "/register", "/reset-password"):
        assert client.get(path).status_code == 200

    # Protected pages redirect when unauthenticated
    assert client.get("/dashboard").status_code == 302

    # Developer pages (4-21)
    _login(client, dev.email)
    dev_pages = (
        "/dashboard",
        "/applications",
        "/applications/new",
        "/applications/1",
        "/github",
        "/templates",
        "/deploy",
        "/deployments/1",
        "/deployments",
        "/deployments/compare",
        "/rollbacks",
        "/env-vars",
        "/monitoring",
        "/ec2",
        "/resources",
        "/costs",
        "/schedules",
        "/notifications",
    )
    for path in dev_pages:
        resp = client.get(path)
        assert resp.status_code == 200, f"Failed rendering {path}"

    # Developer blocked from admin pages (22-24)
    for admin_path in ("/admin/activity-logs", "/admin/users", "/admin/settings"):
        assert client.get(admin_path).status_code == 403

    client.post("/api/v1/auth/logout")
    _login(client, admin.email)
    for admin_path in ("/admin/activity-logs", "/admin/users", "/admin/settings"):
        assert client.get(admin_path).status_code == 200


def test_dashboard_summary_metrics_and_date_filters(client, make_user):
    dev = make_user(email="dash@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="dash-app",
        repository_url="https://github.com/org/dash-app",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    now = utcnow()
    db.session.add(
        Deployment(
            application_id=app_obj.id,
            template_id=tpl.id,
            region="us-east-1",
            instance_type="t3.micro",
            repository_branch="main",
            deployment_status="RUNNING",
            deployed_by=dev.id,
            deployed_at=now - timedelta(hours=2),
        )
    )
    db.session.add(
        Deployment(
            application_id=app_obj.id,
            template_id=tpl.id,
            region="us-east-1",
            instance_type="t3.micro",
            repository_branch="main",
            deployment_status="FAILED",
            deployed_by=dev.id,
            deployed_at=now - timedelta(days=10),
        )
    )
    db.session.commit()

    _login(client, dev.email)
    r30 = client.get("/api/v1/dashboard/summary?range=30d").get_json()["data"]
    assert r30["overview"]["total_applications"] == 1
    assert r30["overview"]["successful_deployments"] == 1
    assert r30["overview"]["failed_deployments"] == 1
    assert r30["overview"]["deployment_success_rate"] == 50.0

    rtoday = client.get("/api/v1/dashboard/summary?range=today").get_json()["data"]
    assert rtoday["overview"]["successful_deployments"] == 1
    assert rtoday["overview"]["failed_deployments"] == 0
    assert rtoday["overview"]["deployment_success_rate"] == 100.0
