"""Deployment templates REST API blueprint (SRS Module 5)."""

from __future__ import annotations

from flask import Blueprint, request
from flask_login import current_user, login_required

from ..extensions import db
from ..middleware.rbac import admin_required
from ..models import DeploymentTemplate
from ..schemas.app_schema import TemplateCreateRequest, TemplateUpdateRequest
from ..services.audit_service import log_activity
from ..utils.responses import api_error, api_success

templates_api_bp = Blueprint("templates_api", __name__, url_prefix="/api/v1/templates")


@templates_api_bp.get("")
@login_required
def list_templates():
    """List templates (Administrators see all; Developers see enabled only)."""
    query = DeploymentTemplate.query
    if not current_user.is_admin:
        query = query.filter_by(status="enabled")
    templates = query.order_by(DeploymentTemplate.id.asc()).all()
    return api_success({"templates": [t.to_dict() for t in templates]})


@templates_api_bp.get("/<int:template_id>")
@login_required
def get_template(template_id: int):
    """Retrieve template details and version."""
    tpl = db.session.get(DeploymentTemplate, template_id)
    if not tpl or (tpl.status != "enabled" and not current_user.is_admin):
        return api_error("NOT_FOUND", "Deployment template not found.", 404)
    return api_success({"template": tpl.to_dict()})


@templates_api_bp.post("")
@admin_required
def create_template():
    """Create a custom deployment template configuration (Admin only)."""
    payload = TemplateCreateRequest.model_validate(request.get_json(silent=True) or {})
    if DeploymentTemplate.query.filter_by(template_name=payload.template_name).first():
        return api_error("TEMPLATE_EXISTS", "A template with this name already exists.", 409)
    tpl = DeploymentTemplate(
        template_name=payload.template_name,
        application_type=payload.application_type,
        description=payload.description,
        script_path=payload.script_path,
        default_port=payload.default_port,
        version=payload.version,
        config_schema_json=payload.config_schema_json,
        status="enabled",
        is_custom=True,
    )
    db.session.add(tpl)
    db.session.flush()
    log_activity(
        activity=f"Created template {tpl.template_name} v{tpl.version}",
        activity_type="template",
        user_id=current_user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"template": tpl.to_dict()}, status_code=201)


@templates_api_bp.put("/<int:template_id>")
@admin_required
def update_template(template_id: int):
    """Edit template configuration or version (Admin only)."""
    tpl = db.session.get(DeploymentTemplate, template_id)
    if not tpl:
        return api_error("NOT_FOUND", "Template not found.", 404)
    payload = TemplateUpdateRequest.model_validate(request.get_json(silent=True) or {})
    for field in ("template_name", "description", "default_port", "version", "config_schema_json"):
        val = getattr(payload, field)
        if val is not None:
            setattr(tpl, field, val)
    log_activity(
        activity=f"Updated template {tpl.template_name} (v{tpl.version})",
        activity_type="template",
        user_id=current_user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"template": tpl.to_dict()})


@templates_api_bp.patch("/<int:template_id>/status")
@admin_required
def toggle_template_status(template_id: int):
    """Enable or disable a deployment template (Admin only)."""
    tpl = db.session.get(DeploymentTemplate, template_id)
    if not tpl:
        return api_error("NOT_FOUND", "Template not found.", 404)
    body = request.get_json(silent=True) or {}
    new_status = body.get("status")
    if new_status not in ("enabled", "disabled"):
        return api_error("VALIDATION_ERROR", "status must be 'enabled' or 'disabled'.", 422)
    tpl.status = new_status
    log_activity(
        activity=f"Set template {tpl.template_name} status to {new_status}",
        activity_type="template",
        user_id=current_user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"template": tpl.to_dict()})
