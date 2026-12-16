"""Authentication, password reset, and user management service (SRS Module 1)."""

from __future__ import annotations

import secrets
from datetime import timedelta

from flask_login import login_user, logout_user

from ..extensions import db
from ..models import PasswordResetToken, User
from ..models.base import utcnow
from ..utils.crypto import hash_token
from .audit_service import log_activity


class AuthError(Exception):
    """Domain exception for authentication failures."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def register_user(name: str, email: str, password: str) -> User:
    """Register a new Developer account with hashed password and audit log."""
    normalized_email = email.strip().lower()
    existing = User.query.filter_by(email=normalized_email).first()
    if existing:
        raise AuthError("EMAIL_EXISTS", "An account with this email already exists.", 409)

    user = User(name=name.strip(), email=normalized_email, role="developer", is_active=True)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()

    log_activity(
        activity=f"User registered: {user.email}",
        activity_type="auth",
        user_id=user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return user


def authenticate_user(email: str, password: str, remember: bool = False) -> User:
    """Validate credentials, verify account status, and establish session."""
    normalized_email = email.strip().lower()
    user = User.query.filter_by(email=normalized_email).first()
    if not user or not user.check_password(password):
        log_activity(
            activity=f"Failed login attempt for {normalized_email}",
            activity_type="auth",
            user_id=user.id if user else None,
            status="FAILED",
        )
        raise AuthError("INVALID_CREDENTIALS", "Invalid email or password.", 401)

    if not user.is_active:
        log_activity(
            activity=f"Disabled account login blocked: {normalized_email}",
            activity_type="auth",
            user_id=user.id,
            status="DENIED",
        )
        raise AuthError("ACCOUNT_DISABLED", "This account has been disabled.", 403)

    user.last_login_at = utcnow()
    login_user(user, remember=remember)
    log_activity(
        activity=f"User logged in: {user.email}",
        activity_type="auth",
        user_id=user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return user


def logout_current_user(user: User) -> None:
    """Log out the current authenticated user and record audit event."""
    if user and user.is_authenticated:
        log_activity(
            activity=f"User logged out: {user.email}",
            activity_type="auth",
            user_id=user.id,
            status="SUCCESS",
        )
    logout_user()


def create_password_reset_token(email: str, ttl_minutes: int = 30) -> str | None:
    """Create a single-use password reset token if email belongs to an active user.

    Returns the raw token (to be delivered out-of-band in production or returned in test/dev)
    or None if no matching active user exists (to avoid user enumeration).
    """
    normalized_email = email.strip().lower()
    user = User.query.filter_by(email=normalized_email, is_active=True).first()
    if not user:
        return None

    # Invalidate prior unused tokens for this user
    PasswordResetToken.query.filter_by(user_id=user.id, used_at=None).update(
        {"used_at": utcnow()}
    )

    raw_token = secrets.token_urlsafe(32)
    token_record = PasswordResetToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        expires_at=utcnow() + timedelta(minutes=ttl_minutes),
    )
    db.session.add(token_record)
    log_activity(
        activity=f"Password reset requested: {user.email}",
        activity_type="auth",
        user_id=user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return raw_token


def confirm_password_reset(raw_token: str, new_password: str) -> User:
    """Verify single-use reset token and update the user's password hash."""
    hashed = hash_token(raw_token)
    record = PasswordResetToken.query.filter_by(token_hash=hashed).first()
    now = utcnow()
    if not record or record.used_at is not None or record.expires_at < now:
        raise AuthError("INVALID_RESET_TOKEN", "Password reset token is invalid or expired.", 400)

    user = db.session.get(User, record.user_id)
    if not user or not user.is_active:
        raise AuthError("ACCOUNT_UNAVAILABLE", "User account is unavailable.", 403)

    user.set_password(new_password)
    record.used_at = now
    log_activity(
        activity=f"Password reset completed: {user.email}",
        activity_type="auth",
        user_id=user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return user
