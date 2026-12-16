"""Environment variable configuration REST API blueprint (SRS Module 9)."""

from __future__ import annotations

import base64
import shlex

from flask import Blueprint, request
from flask_login import current_user

from ..extensions import db
from ..middleware.rbac import app_access_required
from ..models import Application, Deployment
from ..schemas.app_schema import EnvVarItemRequest
from ..services.audit_service import log_activity
from ..services.env_config_service import (
    delete_env_var,
    get_decrypted_env_map,
    list_env_vars,
    upsert_env_var,
)
from ..services.remote_exec_service import RemoteExecutionError, execute_remote_commands
from ..utils.responses import api_error, api_success

env_api_bp = Blueprint("env_api", __name__, url_prefix="/api/v1/applications")


@env_api_bp.get("/<int:app_id>/env")
@app_access_required("view")
def get_app_env_vars(app_id: int, application: Application):
    """List environment variable names with sensitive values masked."""
    return api_success({"variables": list_env_vars(application.id)})


@env_api_bp.post("/<int:app_id>/env")
@app_access_required("manage")
def save_app_env_var(app_id: int, application: Application):
    """Add or update an encrypted environment variable."""
    payload = EnvVarItemRequest.model_validate(request.get_json(silent=True) or {})
    row = upsert_env_var(
        application,
        variable_name=payload.variable_name,
        variable_value=payload.variable_value,
        is_sensitive=payload.is_sensitive,
        user_id=current_user.id,
    )
    return api_success(
        {
            "variable": {
                "id": row.id,
                "variable_name": row.variable_name,
                "is_sensitive": row.is_sensitive,
                "value": "********" if row.is_sensitive else payload.variable_value,
            }
        }
    )


@env_api_bp.delete("/<int:app_id>/env/<int:var_id>")
@app_access_required("manage")
def remove_app_env_var(app_id: int, var_id: int, application: Application):
    """Delete an application environment variable."""
    deleted = delete_env_var(application, var_id, current_user.id)
    if not deleted:
        return api_error("NOT_FOUND", "Environment variable not found.", 404)
    return api_success({"message": "Environment variable deleted."})


@env_api_bp.post("/<int:app_id>/env/apply")
@app_access_required("deploy")
def apply_app_env_vars(app_id: int, application: Application):
    """Push updated environment configuration to running EC2 host and restart service."""
    if not application.active_deployment_id:
        return api_error("NOT_DEPLOYED", "Application is not currently deployed.", 400)
    dep = db.session.get(Deployment, application.active_deployment_id)
    if not dep or not dep.instance_id:
        return api_error("NO_INSTANCE", "No active EC2 instance found.", 404)

    env_map = get_decrypted_env_map(application.id)
    env_lines = [f"{k}={shlex.quote(v)}" for k, v in env_map.items()]
    env_b64 = base64.b64encode(("\n".join(env_lines) + "\n").encode("utf-8")).decode("ascii")
    app_slug = shlex.quote(application.app_name.lower())

    if application.deployment_type == "flask":
        restart_cmd = f"systemctl restart deployease-{app_slug}"
    elif application.deployment_type == "nodejs":
        restart_cmd = f"pm2 restart deployease-{app_slug}"
    else:
        restart_cmd = "systemctl restart apache2"

    commands = [
        "set -euo pipefail",
        f"mkdir -p /opt/deployease/apps/{app_slug}/shared",
        f"echo {shlex.quote(env_b64)} | base64 -d > /opt/deployease/apps/{app_slug}/shared/.env",
        f"chmod 600 /opt/deployease/apps/{app_slug}/shared/.env",
        restart_cmd,
    ]
    try:
        res = execute_remote_commands(dep.instance_id, dep.region, commands)
        if res.get("status") != "Success" or res.get("exit_code") != 0:
            return api_error("APPLY_FAILED", res.get("stderr") or "Failed to apply env config.", 502)
    except RemoteExecutionError as exc:
        return api_error("REMOTE_EXEC_FAILED", str(exc), 502)

    log_activity(
        activity=f"Applied environment config and restarted {application.app_name}",
        activity_type="env_config",
        user_id=current_user.id,
        application_id=application.id,
        status="SUCCESS",
    )
    return api_success({"message": "Environment configuration applied and service restarted."})
