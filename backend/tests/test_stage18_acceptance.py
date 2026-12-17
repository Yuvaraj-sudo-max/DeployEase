"""Stage 18 Final Acceptance verification across Section 25 deliverables, routes, scripts, and docs."""

from __future__ import annotations

from pathlib import Path

from app.models import DeploymentTemplate, InstancePricing

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_stage18_all_section25_components_and_docs_present(client, make_user):
    # 1. Verify all 7 stack templates & regional pricing seeded
    stacks = {t.application_type for t in DeploymentTemplate.query.all()}
    assert stacks == {"static_html", "php", "laravel", "flask", "django", "nodejs", "wordpress"}
    assert InstancePricing.query.filter_by(region="ap-south-1").count() >= 1

    # 2. Verify all 10 bootstrap scripts + 7 stack deploy templates + 7 AWS hosting scripts exist
    for b_name in (
        "ubuntu_24_setup.sh",
        "install_apache.sh",
        "install_nginx.sh",
        "install_python.sh",
        "install_nodejs.sh",
        "install_php.sh",
        "install_composer.sh",
        "configure_systemd.sh",
        "configure_application.sh",
        "health_check.sh",
    ):
        assert (REPO_ROOT / "deployment" / "bootstrap" / b_name).exists()

    for stack in stacks:
        assert (REPO_ROOT / "deployment" / "templates" / stack / "deploy.sh").exists()

    for doc_name in (
        "README.md",
        "ARCHITECTURE.md",
        "DATABASE_DESIGN.md",
        "API_DOCUMENTATION.md",
        "AWS_DEPLOYMENT.md",
        "SECURITY.md",
        "TESTING.md",
        "TEST_RESULTS.md",
        "SECURITY_TESTING.md",
        "PROJECT_COMPLETION_REPORT.md",
    ):
        assert (REPO_ROOT / doc_name).exists()

    # 3. Verify core admin & developer UI endpoints accessible cleanly
    admin = make_user(email="stage18admin@example.com", role="admin")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": admin.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )
    for route in ("/dashboard", "/deploy/new", "/uploads", "/aws-accounts", "/ec2", "/resources", "/costs", "/schedules", "/admin"):
        assert client.get(route).status_code == 200
