"""Additional tests for Admin permissions, template editing, SSH fallback, and Alembic migrations."""

from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

import paramiko

from app.extensions import db
from app.models import Application, DeploymentTemplate
from app.services.remote_exec_service import execute_remote_commands


def test_admin_permission_grant_and_template_edit(client, make_user):
    owner = make_user(email="permowner@example.com")
    coworker = make_user(email="coworker@example.com")
    admin = make_user(email="permadmin@example.com", role="admin")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()

    app_obj = Application(
        app_name="shared-team-app",
        repository_url="https://github.com/acme/shared",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        created_by=owner.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    # Coworker initially denied
    client.post("/api/v1/auth/login", json={"email": coworker.email, "password": "StrongPass!123"})
    assert client.get(f"/api/v1/applications/{app_obj.id}").status_code == 403
    client.post("/api/v1/auth/logout")

    # Admin grants view access and updates template version
    client.post("/api/v1/auth/login", json={"email": admin.email, "password": "StrongPass!123"})
    grant = client.post(
        f"/api/v1/admin/applications/{app_obj.id}/permissions",
        json={"user_id": coworker.id, "access_level": "view"},
    )
    assert grant.status_code == 200

    edit_tpl = client.put(
        f"/api/v1/templates/{tpl.id}",
        json={"version": "1.1.0", "default_port": 5001},
    )
    assert edit_tpl.status_code == 200
    assert edit_tpl.get_json()["data"]["template"]["version"] == "1.1.0"
    client.post("/api/v1/auth/logout")

    # Coworker can now view app but cannot manage (PUT)
    client.post("/api/v1/auth/login", json={"email": coworker.email, "password": "StrongPass!123"})
    assert client.get(f"/api/v1/applications/{app_obj.id}").status_code == 200
    assert client.put(f"/api/v1/applications/{app_obj.id}", json={"description": "hack"}).status_code == 403


def test_ssh_fallback_execution():
    # Generate ephemeral RSA key in memory for Paramiko key parsing test
    key = paramiko.RSAKey.generate(2048)
    buf = io.StringIO()
    key.write_private_key(buf)
    pem = buf.getvalue()

    mock_stdout = MagicMock()
    mock_stdout.channel.recv_exit_status.return_value = 0
    mock_stdout.read.return_value = b"SSH deployed ok"
    mock_stderr = MagicMock()
    mock_stderr.read.return_value = b""

    mock_ssh_instance = MagicMock()
    mock_ssh_instance.exec_command.return_value = (MagicMock(), mock_stdout, mock_stderr)

    with patch("app.services.remote_exec_service.paramiko.SSHClient", return_value=mock_ssh_instance):
        res = execute_remote_commands(
            instance_id="i-sshfallback",
            region="us-east-1",
            commands=["echo hello"],
            ssh_host="203.0.113.10",
            ssh_private_key_pem=pem,
        )

    assert res["transport"] == "ssh"
    assert res["status"] == "Success"
    assert res["exit_code"] == 0
    assert "SSH deployed ok" in res["stdout"]
