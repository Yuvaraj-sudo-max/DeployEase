"""Deployments history, comparison, logs, and cancellation routes (SRS Modules 8, 10, 12)."""

from __future__ import annotations

from datetime import datetime

from flask import Blueprint, Response, request
from flask_login import current_user, login_required

from ..extensions import db
from ..middleware.rbac import user_has_app_access
from ..models import (
    Application,
    ApplicationPermission,
    BackgroundJob,
    Deployment,
    DeploymentConfiguration,
    DeploymentEvent,
    DeploymentLog,
    Ec2Instance,
    HealthMonitoring,
)
from ..models.base import utcnow
from ..services.deployment_service import DeploymentEngineError, compare_deployments
from ..utils.responses import api_error, api_success

deployments_api_bp = Blueprint("deployments_api", __name__, url_prefix="/api/v1/deployments")


def _serialize_deployment(d: Deployment) -> dict:
    app = d.application
    return {
        "id": d.id,
        "application_id": d.application_id,
        "application_name": app.app_name if app else None,
        "application_type": app.deployment_type if app else None,
        "source_type": app.source_type if app else None,
        "repository_url": app.repository_url if app else None,
        "branch": d.repository_branch,
        "commit_id": d.commit_id,
        "commit_message": d.commit_message,
        "template_id": d.template_id,
        "template_version": d.template_version,
        "region": d.region,
        "instance_id": d.instance_id,
        "instance_type": d.instance_type,
        "storage_gb": d.storage_gb,
        "public_ip": d.public_ip,
        "application_url": d.application_url if d.deployment_status == "RUNNING" else None,
        "deployment_status": d.deployment_status,
        "progress_pct": d.progress_pct,
        "error_summary": d.error_summary,
        "deployed_by": d.deployed_by,
        "deployed_by_name": d.deployer.name if d.deployer else str(d.deployed_by),
        "deployed_at": d.deployed_at.isoformat() if d.deployed_at else None,
        "completed_at": d.completed_at.isoformat() if d.completed_at else None,
        "deployment_duration": d.deployment_duration,
    }


def _build_stage_checklist(dep: Deployment, events: list[DeploymentEvent]) -> list[dict]:
    """Derive human-readable Section 12 milestone status strictly from recorded events."""
    seen_statuses = {e.to_status for e in events}
    milestones = [
        ("VALIDATING", "Application validation"),
        ("AUTHORIZING", "AWS authorization"),
        ("UPLOADING", "Source preparation & transfer"),
        ("PROVISIONING", "Security Group & EC2 provisioning"),
        ("INITIALIZING", "OS & SSM initialization"),
        ("INSTALLING", "Dependency installation"),
        ("TRANSFERRING", "Application transfer"),
        ("CONFIGURING", "Web server configuration"),
        ("STARTING", "Application startup"),
        ("HEALTH_CHECKING", "Health verification"),
    ]
    current = dep.deployment_status
    reached_running = current == "RUNNING" or "RUNNING" in seen_statuses
    result = []
    for idx, (code, label) in enumerate(milestones):
        if reached_running:
            state = "COMPLETE"
        elif current == "FAILED":
            if code in seen_statuses:
                # If failure occurred immediately after this step started and never reached next, mark FAILED on the last seen step
                next_codes = [m[0] for m in milestones[idx + 1 :]]
                has_later = any(c in seen_statuses for c in next_codes)
                state = "COMPLETE" if has_later else "FAILED"
            else:
                state = "PENDING"
        elif current == "CANCELLED":
            state = "COMPLETE" if code in seen_statuses else "CANCELLED"
        elif code == current:
            state = "IN_PROGRESS"
        elif code in seen_statuses:
            state = "COMPLETE"
        else:
            state = "PENDING"
        result.append({"stage": code, "label": label, "status": state})
    return result


@deployments_api_bp.get("")
@login_required
def list_deployments():
    """Search and filter deployment history."""
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 20, type=int)))
    app_id = request.args.get("application_id", type=int)
    status = request.args.get("status")
    from_date = request.args.get("from")
    to_date = request.args.get("to")

    query = Deployment.query
    if not current_user.is_admin:
        owned = [a.id for a in Application.query.filter_by(created_by=current_user.id).all()]
        granted = [
            p.application_id
            for p in ApplicationPermission.query.filter_by(user_id=current_user.id).all()
        ]
        allowed_ids = list(set(owned) | set(granted)) or [-1]
        query = query.filter(Deployment.application_id.in_(allowed_ids))

    if app_id:
        query = query.filter(Deployment.application_id == app_id)
    if status:
        query = query.filter(Deployment.deployment_status == status)
    if from_date:
        query = query.filter(Deployment.deployed_at >= datetime.fromisoformat(from_date))
    if to_date:
        query = query.filter(Deployment.deployed_at <= datetime.fromisoformat(to_date))

    pagination = query.order_by(Deployment.deployed_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return api_success(
        {"deployments": [_serialize_deployment(d) for d in pagination.items]},
        meta={
            "page": page,
            "per_page": per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        },
    )


@deployments_api_bp.get("/<int:deployment_id>")
@login_required
def get_deployment(deployment_id: int):
    """Get deployment details and timeline events."""
    dep = db.session.get(Deployment, deployment_id)
    if not dep:
        return api_error("NOT_FOUND", "Deployment not found.", 404)
    app = db.session.get(Application, dep.application_id)
    if not app or not user_has_app_access(current_user, app, "view"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    events = (
        DeploymentEvent.query.filter_by(deployment_id=dep.id)
        .order_by(DeploymentEvent.id.asc())
        .all()
    )
    ec2_rec = Ec2Instance.query.filter_by(deployment_id=dep.id).first()
    cfg_rec = DeploymentConfiguration.query.filter_by(deployment_id=dep.id).first()
    latest_health = (
        HealthMonitoring.query.filter_by(deployment_id=dep.id)
        .order_by(HealthMonitoring.checked_at.desc())
        .first()
    )

    est_remaining = None
    if 0 < (dep.progress_pct or 0) < 100 and dep.deployed_at and dep.deployment_status not in ("FAILED", "CANCELLED"):
        elapsed = max(1.0, (utcnow() - dep.deployed_at).total_seconds())
        est_remaining = max(1, int(elapsed * (100 - dep.progress_pct) / dep.progress_pct))

    data = _serialize_deployment(dep)
    data["estimated_remaining_seconds"] = est_remaining
    data["stage_checklist"] = _build_stage_checklist(dep, events)
    data["ec2_instance"] = (
        {
            "instance_id": ec2_rec.instance_id,
            "state": ec2_rec.state,
            "ssm_status": ec2_rec.ssm_status,
            "public_ip": ec2_rec.public_ip,
            "private_ip": ec2_rec.private_ip,
            "vcpu": ec2_rec.vcpu,
            "ram_gib": ec2_rec.ram_gib,
            "ami_id": ec2_rec.ami_id,
        }
        if ec2_rec
        else None
    )
    data["infrastructure"] = (
        {
            "os_name": cfg_rec.os_name,
            "web_server": cfg_rec.web_server,
            "ebs_size_gb": cfg_rec.ebs_size_gb,
            "ebs_volume_type": cfg_rec.ebs_volume_type,
            "resource_profile": cfg_rec.resource_profile,
        }
        if cfg_rec
        else {
            "os_name": "Ubuntu 24.04 LTS",
            "web_server": app.web_server or "nginx",
            "ebs_size_gb": dep.storage_gb,
            "ebs_volume_type": "gp3",
            "resource_profile": "development",
        }
    )
    data["health"] = (
        {
            "health_status": latest_health.health_status,
            "response_status": latest_health.response_status,
            "response_time_ms": latest_health.response_time,
            "checked_at": latest_health.checked_at.isoformat(),
        }
        if latest_health
        else {"health_status": "Unknown"}
    )
    data["events"] = [
        {
            "id": e.id,
            "from_status": e.from_status,
            "to_status": e.to_status,
            "message": e.message,
            "created_at": e.created_at.isoformat(),
        }
        for e in events
    ]
    return api_success({"deployment": data})


@deployments_api_bp.post("/<int:deployment_id>/cancel")
@login_required
def cancel_deployment(deployment_id: int):
    """Safely cancel a queued deployment before AWS provisioning begins."""
    dep = db.session.get(Deployment, deployment_id)
    if not dep:
        return api_error("NOT_FOUND", "Deployment not found.", 404)
    app = db.session.get(Application, dep.application_id)
    if not app or not user_has_app_access(current_user, app, "deploy"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    if dep.deployment_status not in ("PENDING", "VALIDATING", "AUTHORIZING", "UPLOADING"):
        return api_error(
            "CANNOT_CANCEL",
            f"Cannot cancel deployment in '{dep.deployment_status}' state.",
            400,
        )

    prev_status = dep.deployment_status
    BackgroundJob.query.filter_by(deployment_id=dep.id, status="QUEUED").update(
        {"status": "CANCELLED"}
    )
    dep.deployment_status = "CANCELLED"
    dep.error_summary = "Cancelled by user prior to provisioning."
    app.current_status = "Stopped"
    db.session.add(
        DeploymentEvent(
            deployment_id=dep.id,
            from_status=prev_status,
            to_status="CANCELLED",
            message="Deployment cancelled safely prior to provisioning.",
        )
    )
    db.session.commit()
    return api_success({"message": "Deployment cancelled."})


@deployments_api_bp.get("/compare")
@login_required
def compare():
    """Compare two deployments of the same application (SRS Module 10)."""
    left_id = request.args.get("left_id", type=int)
    right_id = request.args.get("right_id", type=int)
    if not left_id or not right_id:
        return api_error("VALIDATION_ERROR", "left_id and right_id are required.", 422)

    left = db.session.get(Deployment, left_id)
    right = db.session.get(Deployment, right_id)
    if not left or not right:
        return api_error("NOT_FOUND", "One or both deployments not found.", 404)

    app = db.session.get(Application, left.application_id)
    if not app or not user_has_app_access(current_user, app, "view"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    try:
        return api_success(compare_deployments(left, right))
    except DeploymentEngineError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@deployments_api_bp.get("/<int:deployment_id>/logs")
@login_required
def get_deployment_logs(deployment_id: int):
    """Search, filter, and paginate deployment logs (SRS Module 12)."""
    dep = db.session.get(Deployment, deployment_id)
    if not dep:
        return api_error("NOT_FOUND", "Deployment not found.", 404)
    app = db.session.get(Application, dep.application_id)
    if not app or not user_has_app_access(current_user, app, "view"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(200, max(1, request.args.get("per_page", 50, type=int)))
    level = request.args.get("level")
    search = (request.args.get("q") or "").strip()

    query = DeploymentLog.query.filter_by(deployment_id=dep.id)
    if level:
        query = query.filter_by(log_level=level)
    if search:
        query = query.filter(DeploymentLog.log_content.ilike(f"%{search}%"))

    pagination = query.order_by(DeploymentLog.id.asc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return api_success(
        {
            "logs": [
                {
                    "id": log.id,
                    "stage": log.stage,
                    "log_level": log.log_level,
                    "log_content": log.log_content,
                    "created_at": log.created_at.isoformat(),
                }
                for log in pagination.items
            ]
        },
        meta={
            "page": page,
            "per_page": per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        },
    )


@deployments_api_bp.get("/<int:deployment_id>/logs/download")
@login_required
def download_deployment_logs(deployment_id: int):
    """Download secret-redacted deployment logs as a plain-text file."""
    dep = db.session.get(Deployment, deployment_id)
    if not dep:
        return api_error("NOT_FOUND", "Deployment not found.", 404)
    app = db.session.get(Application, dep.application_id)
    if not app or not user_has_app_access(current_user, app, "view"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    logs = (
        DeploymentLog.query.filter_by(deployment_id=dep.id)
        .order_by(DeploymentLog.id.asc())
        .all()
    )
    lines = [
        f"[{item.created_at.isoformat()}] [{item.log_level}] [{item.stage}] {item.log_content}"
        for item in logs
    ]
    content = "\n".join(lines) + "\n"
    return Response(
        content,
        mimetype="text/plain",
        headers={
            "Content-Disposition": f"attachment; filename=deployment-{dep.id}-logs.txt"
        },
    )
