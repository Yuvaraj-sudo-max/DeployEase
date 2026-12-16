"""GitHub repository integration API routes (SRS Module 4)."""

from __future__ import annotations

from flask import Blueprint, request
from flask_login import current_user, login_required

from ..middleware.rbac import app_access_required
from ..models import Application
from ..schemas.app_schema import GitHubConnectRequest
from ..services.audit_service import log_activity
from ..services.github_service import (
    GitHubIntegrationError,
    get_branch_commit,
    get_decrypted_repo_token,
    list_repository_branches,
    upsert_github_connection,
    validate_repository_access,
)
from ..utils.responses import api_error, api_success

github_api_bp = Blueprint("github_api", __name__, url_prefix="/api/v1")


@github_api_bp.post("/github/validate")
@login_required
def validate_github_repo():
    """Validate a public or private GitHub repository URL."""
    body = request.get_json(silent=True) or {}
    repo_url = body.get("repository_url", "")
    token = body.get("access_token")
    try:
        info = validate_repository_access(repo_url, token)
        return api_success({"repository": info})
    except GitHubIntegrationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@github_api_bp.post("/applications/<int:app_id>/github/connect")
@app_access_required("manage")
def connect_app_github(app_id: int, application: Application):
    """Store encrypted GitHub access configuration and verify connection."""
    payload = GitHubConnectRequest.model_validate(request.get_json(silent=True) or {})
    try:
        conn = upsert_github_connection(
            application,
            repository_url=payload.repository_url,
            access_token=payload.access_token,
            is_private=payload.is_private,
        )
        log_activity(
            activity=f"Connected GitHub repo {conn.repo_owner}/{conn.repo_name} for {application.app_name}",
            activity_type="github",
            user_id=current_user.id,
            application_id=application.id,
            status="SUCCESS",
        )
        return api_success(
            {
                "connection_status": conn.connection_status,
                "repo_owner": conn.repo_owner,
                "repo_name": conn.repo_name,
                "is_private": conn.is_private,
                "has_token": bool(conn.encrypted_token),
                "last_verified_at": conn.last_verified_at.isoformat() if conn.last_verified_at else None,
            }
        )
    except GitHubIntegrationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@github_api_bp.get("/applications/<int:app_id>/github/branches")
@app_access_required("view")
def get_app_branches(app_id: int, application: Application):
    """Fetch branches for an application's configured GitHub repository."""
    token = get_decrypted_repo_token(application)
    try:
        branches = list_repository_branches(application.repository_url, token)
        return api_success({"branches": branches})
    except GitHubIntegrationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@github_api_bp.get("/applications/<int:app_id>/github/commits")
@app_access_required("view")
def get_app_commit(app_id: int, application: Application):
    """Fetch latest commit info for a branch."""
    branch = request.args.get("branch") or application.branch_name
    token = get_decrypted_repo_token(application)
    try:
        commit = get_branch_commit(application.repository_url, branch, token)
        return api_success({"branch": branch, "commit": commit})
    except GitHubIntegrationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
