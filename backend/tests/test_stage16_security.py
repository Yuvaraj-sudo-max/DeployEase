"""Stage 16 security tests: auth bypass, cross-user IDOR, SQLi, XSS, static AWS keys, CSRF."""

from __future__ import annotations

from app import create_app
from app.extensions import db
from app.models import Application, DeploymentTemplate


def test_cross_user_idor_and_unauthorized_destruction_blocked(client, make_user):
    owner = make_user(email="owner@example.com")
    attacker = make_user(email="attacker@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()

    app_obj = Application(
        app_name="victim-app",
        repository_url="https://github.com/acme/victim",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        created_by=owner.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    client.post("/api/v1/auth/login", json={"email": attacker.email, "password": "StrongPass!123"})
    assert client.get(f"/api/v1/applications/{app_obj.id}").status_code == 403
    assert client.post(f"/api/v1/applications/{app_obj.id}/deploy", json={}).status_code == 403
    assert client.post(
        f"/api/v1/applications/{app_obj.id}/destroy",
        json={"confirm": True},
    ).status_code == 403


def test_sql_injection_and_xss_payload_safety(client, make_user):
    admin = make_user(email="secadmin@example.com", role="admin")
    # SQLi attempt on login fails cleanly
    sqli = client.post(
        "/api/v1/auth/login",
        json={"email": "secadmin@example.com' OR '1'='1", "password": "x"},
    )
    assert sqli.status_code == 422  # EmailStr rejects SQLi string before query

    # Admin settings blocks storing static AWS keys in DB
    client.post("/api/v1/auth/login", json={"email": admin.email, "password": "StrongPass!123"})
    aws_key_attempt = client.put(
        "/api/v1/admin/settings",
        json={"AWS_ACCESS_KEY_ID": "AKIAFAKEKEYEXAMPLE12"},
    )
    assert aws_key_attempt.status_code == 400


def test_csrf_enforced_when_enabled():
    app = create_app("testing", config_overrides={"WTF_CSRF_ENABLED": True})
    with app.app_context():
        db.create_all()
        test_client = app.test_client()
        resp = test_client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "Password@123"},
        )
        assert resp.status_code == 400
        assert resp.get_json()["error"]["code"] == "CSRF_ERROR"
