"""Role-Based Access Control (RBAC) and resource ownership decorators."""

from __future__ import annotations

from functools import wraps
from typing import Callable

from flask import request
from flask_login import current_user, login_required

from ..models import Application, ApplicationPermission
from ..utils.responses import api_error


_ACCESS_RANK = {"view": 1, "deploy": 2, "manage": 3}


def admin_required(fn: Callable) -> Callable:
    """Restrict endpoint strictly to authenticated Administrators."""

    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_active:
            return api_error("ACCOUNT_DISABLED", "User account is disabled.", 403)
        if not current_user.is_admin:
            return api_error(
                "FORBIDDEN",
                "Administrator privileges are required for this action.",
                403,
            )
        return fn(*args, **kwargs)

    return wrapper


def user_has_app_access(user, application: Application, min_level: str = "view") -> bool:
    """Check whether user owns, administers, or holds explicit permission for app."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_admin or application.created_by == user.id:
        return True
    perm = ApplicationPermission.query.filter_by(
        application_id=application.id, user_id=user.id
    ).first()
    if not perm:
        return False
    return _ACCESS_RANK.get(perm.access_level, 0) >= _ACCESS_RANK.get(min_level, 1)


def app_access_required(min_level: str = "view") -> Callable:
    """Restrict application-scoped endpoints to authorized owners, grantees, or admins."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            app_id = kwargs.get("app_id") or kwargs.get("application_id")
            if app_id is None and request.view_args:
                app_id = request.view_args.get("app_id") or request.view_args.get("id")
            application = Application.query.filter_by(id=app_id, is_deleted=False).first()
            if not application:
                return api_error("NOT_FOUND", "Application not found.", 404)
            if not user_has_app_access(current_user, application, min_level=min_level):
                return api_error(
                    "ACCESS_DENIED",
                    "You do not have permission to perform this action on this application.",
                    403,
                )
            kwargs["application"] = application
            return fn(*args, **kwargs)

        return wrapper

    return decorator
