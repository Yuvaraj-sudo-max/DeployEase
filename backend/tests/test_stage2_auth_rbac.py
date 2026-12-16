"""Stage 2 tests: user registration, login/logout, password reset, and RBAC."""

from __future__ import annotations

from app.models import ActivityLog, User


def test_register_login_logout_flow(client):
    # Register
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Alice Dev",
            "email": "alice@example.com",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert reg.status_code == 201
    assert reg.get_json()["data"]["user"]["role"] == "developer"

    # Duplicate email rejected
    dup = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Alice Two",
            "email": "alice@example.com",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert dup.status_code == 409

    # Invalid login rejected
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "WrongPassword!1"},
    )
    assert bad_login.status_code == 401

    # Valid login succeeds
    good_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "Password@123"},
    )
    assert good_login.status_code == 200

    # Authenticated profile works
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.get_json()["data"]["user"]["email"] == "alice@example.com"

    # Logout clears session
    out = client.post("/api/v1/auth/logout")
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_password_reset_single_use(client, make_user):
    make_user(email="resetme@example.com", password="OldPassword@1")
    req = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "resetme@example.com"},
    )
    assert req.status_code == 200
    token = req.get_json()["data"]["reset_token"]

    confirm = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={
            "token": token,
            "password": "NewPassword@2",
            "confirm_password": "NewPassword@2",
        },
    )
    assert confirm.status_code == 200

    # Reusing token fails
    reuse = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={
            "token": token,
            "password": "AnotherPassword@3",
            "confirm_password": "AnotherPassword@3",
        },
    )
    assert reuse.status_code == 400

    # New password logs in
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "resetme@example.com", "password": "NewPassword@2"},
    )
    assert login.status_code == 200


def test_rbac_admin_vs_developer_enforcement(client, make_user):
    dev = make_user(email="dev1@example.com", role="developer")
    admin = make_user(email="admin1@example.com", role="admin")

    # Developer cannot access admin endpoints
    client.post(
        "/api/v1/auth/login",
        json={"email": dev.email, "password": "StrongPass!123"},
    )
    assert client.get("/api/v1/admin/users").status_code == 403
    assert client.get("/api/v1/admin/audit-logs").status_code == 403
    client.post("/api/v1/auth/logout")

    # Admin can access users, update status, and view audit logs
    client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": "StrongPass!123"},
    )
    users_resp = client.get("/api/v1/admin/users")
    assert users_resp.status_code == 200
    assert len(users_resp.get_json()["data"]["users"]) == 2

    disable_resp = client.patch(
        f"/api/v1/admin/users/{dev.id}",
        json={"is_active": False},
    )
    assert disable_resp.status_code == 200
    assert disable_resp.get_json()["data"]["user"]["is_active"] is False

    audit_resp = client.get("/api/v1/admin/audit-logs")
    assert audit_resp.status_code == 200
    assert audit_resp.get_json()["meta"]["total"] >= 3

    client.post("/api/v1/auth/logout")

    # Disabled developer cannot log in
    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": dev.email, "password": "StrongPass!123"},
    )
    assert blocked.status_code == 403
    assert ActivityLog.query.filter_by(activity_status="DENIED").count() >= 1


def test_local_domain_email_and_validation_error_summary(client, make_user):
    local_user = make_user(email="localtester@deployease.local")
    ok = client.post(
        "/api/v1/auth/login",
        json={"email": local_user.email, "password": "StrongPass!123"},
    )
    assert ok.status_code == 200

    bad = client.post(
        "/api/v1/auth/register",
        json={
            "name": "A",
            "email": "not-an-email",
            "password": "short",
            "confirm_password": "diff",
        },
    )
    assert bad.status_code == 422
    assert "Request validation failed" not in bad.get_json()["error"]["message"]
