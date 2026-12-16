"""Authentication REST API blueprint."""

from __future__ import annotations

from flask import Blueprint, current_app, request
from flask_login import current_user, login_required

from ..extensions import limiter
from ..schemas.auth_schema import (
    LoginRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    RegisterRequest,
)
from ..services.auth_service import (
    AuthError,
    authenticate_user,
    confirm_password_reset,
    create_password_reset_token,
    logout_current_user,
    register_user,
)
from ..utils.responses import api_error, api_success

auth_api_bp = Blueprint("auth_api", __name__, url_prefix="/api/v1/auth")


@auth_api_bp.post("/register")
@limiter.limit("10 per minute")
def register():
    """Register a new Developer user."""
    payload = RegisterRequest.model_validate(request.get_json(silent=True) or {})
    try:
        user = register_user(payload.name, payload.email, payload.password)
    except AuthError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
    return api_success(
        {"message": "Registration successful.", "user": user.to_dict()},
        status_code=201,
    )


@auth_api_bp.post("/login")
@limiter.limit("10 per minute")
def login():
    """Authenticate credentials and start user session."""
    payload = LoginRequest.model_validate(request.get_json(silent=True) or {})
    try:
        user = authenticate_user(payload.email, payload.password, remember=payload.remember)
    except AuthError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
    return api_success({"message": "Login successful.", "user": user.to_dict()})


@auth_api_bp.post("/logout")
@login_required
def logout():
    """Terminate active user session."""
    logout_current_user(current_user)
    return api_success({"message": "Logged out successfully."})


@auth_api_bp.post("/password-reset/request")
@limiter.limit("5 per minute")
def request_password_reset():
    """Initiate password reset without leaking account existence."""
    payload = PasswordResetRequest.model_validate(request.get_json(silent=True) or {})
    raw_token = create_password_reset_token(payload.email)
    data = {
        "message": "If an active account matches that email, password reset instructions have been generated."
    }
    # Never expose reset tokens in production; only expose in explicit testing/debug harnesses
    if raw_token and (current_app.config.get("TESTING") or current_app.config.get("DEBUG")):
        data["reset_token"] = raw_token
    return api_success(data)


@auth_api_bp.post("/password-reset/confirm")
@limiter.limit("5 per minute")
def confirm_reset():
    """Confirm password reset token and update password."""
    payload = PasswordResetConfirm.model_validate(request.get_json(silent=True) or {})
    try:
        confirm_password_reset(payload.token, payload.password)
    except AuthError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
    return api_success({"message": "Password reset confirmation: password updated successfully."})


@auth_api_bp.get("/me")
@login_required
def me():
    """Return authenticated user profile."""
    return api_success({"user": current_user.to_dict()})
