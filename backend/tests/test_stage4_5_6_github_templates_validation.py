"""Stages 4, 5, 6 tests: GitHub integration, templates, and pre-deployment validation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.extensions import db
from app.models import Application, DeploymentTemplate, GitHubConnection
from app.services.validation_service import run_pre_deployment_validation


def _login(client, email: str):
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "StrongPass!123"}).status_code == 200


def test_github_url_validation_and_encrypted_pat(client, make_user):
    dev = make_user(email="ghdev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    _login(client, dev.email)

    # SSRF / invalid URLs rejected
    for bad_url in (
        "http://github.com/org/repo",
        "file:///etc/passwd",
        "https://169.254.169.254/latest/meta-data",
        "https://evil.com/org/repo",
    ):
        resp = client.post("/api/v1/github/validate", json={"repository_url": bad_url})
        assert resp.status_code == 422

    # Register app
    app_resp = client.post(
        "/api/v1/applications",
        json={
            "app_name": "gh-flask-app",
            "repository_url": "https://github.com/acme/flask-service",
            "branch_name": "main",
            "deployment_type": "flask",
            "template_id": tpl.id,
        },
    )
    assert app_resp.status_code == 201
    app_id = app_resp.get_json()["data"]["application"]["id"]

    mock_repo_resp = MagicMock(status_code=200)
    mock_repo_resp.json.return_value = {
        "full_name": "acme/flask-service",
        "default_branch": "main",
        "private": True,
        "html_url": "https://github.com/acme/flask-service",
    }

    with patch("app.services.github_service.requests.get", return_value=mock_repo_resp):
        conn_resp = client.post(
            f"/api/v1/applications/{app_id}/github/connect",
            json={
                "repository_url": "https://github.com/acme/flask-service",
                "is_private": True,
                "access_token": "ghp_superSecretTokenValue12345",
            },
        )
    assert conn_resp.status_code == 200
    body = conn_resp.get_json()["data"]
    assert body["connection_status"] == "connected"
    assert body["has_token"] is True
    assert "ghp_superSecretTokenValue12345" not in str(body)

    conn = GitHubConnection.query.filter_by(application_id=app_id).first()
    assert conn.encrypted_token != "ghp_superSecretTokenValue12345"


def test_template_admin_management_and_validation_gate(client, make_user):
    dev = make_user(email="tpldev@example.com", role="developer")
    admin = make_user(email="tpladmin@example.com", role="admin")
    flask_tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()

    # Developer cannot disable template
    _login(client, dev.email)
    assert (
        client.patch(
            f"/api/v1/templates/{flask_tpl.id}/status", json={"status": "disabled"}
        ).status_code
        == 403
    )

    # Create Flask app and validate missing files fails validation
    app_obj = Application(
        app_name="val-app",
        repository_url="https://github.com/acme/val-app",
        branch_name="main",
        deployment_type="flask",
        template_id=flask_tpl.id,
        application_port=5000,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    with (
        patch("app.services.validation_service.validate_repository_access", return_value={"private": False}),
        patch("app.services.validation_service.get_branch_commit", return_value={"sha": "abc12345"}),
        patch("app.services.validation_service.list_repo_root_files", return_value={"README.md"}),
    ):
        res = run_pre_deployment_validation(
            app_obj, region="us-east-1", check_aws_live=False, check_github_live=True
        )
    assert res["overall_status"] == "FAILED"
    assert res["can_deploy"] is False

    # Passing repo files & skipped/valid checks produces PASSED/WARNING and allows deploy
    with (
        patch("app.services.validation_service.validate_repository_access", return_value={"private": False}),
        patch("app.services.validation_service.get_branch_commit", return_value={"sha": "abc12345"}),
        patch(
            "app.services.validation_service.list_repo_root_files",
            return_value={"app.py", "requirements.txt"},
        ),
    ):
        res_ok = run_pre_deployment_validation(
            app_obj, region="us-east-1", check_aws_live=False, check_github_live=True
        )
    assert res_ok["can_deploy"] is True

    # Admin disables template
    client.post("/api/v1/auth/logout")
    _login(client, admin.email)
    dis = client.patch(f"/api/v1/templates/{flask_tpl.id}/status", json={"status": "disabled"})
    assert dis.status_code == 200
    assert dis.get_json()["data"]["template"]["status"] == "disabled"
