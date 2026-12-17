"""Administrator API endpoints (User/Role management, permissions, audit logs)."""

from __future__ import annotations

from flask import Blueprint, request
from flask_login import current_user

from sqlalchemy import func

from ..extensions import db
from ..middleware.rbac import admin_required
from ..models import (
    ActivityLog,
    Application,
    ApplicationArtifact,
    ApplicationPermission,
    AwsAccount,
    BackgroundJob,
    Deployment,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    PlatformSetting,
    ResourceTracking,
    User,
)
from ..schemas.auth_schema import AdminUserUpdateRequest
from ..services.audit_service import log_activity
from ..services.aws_ec2_service import AWSProvisioningError, verify_aws_connection
from ..services.cost_service import get_cost_overview
from ..utils.responses import api_error, api_success

admin_api_bp = Blueprint("admin_api", __name__, url_prefix="/api/v1/admin")


@admin_api_bp.get("/overview")
@admin_required
def admin_overview():
    """Return Section 20 administrator overview metrics, analytics, AWS connections, and audit summary."""
    total_users = User.query.count()
    active_users = User.query.filter_by(is_active=True).count()
    total_apps = Application.query.filter_by(is_deleted=False).count()
    total_deps = Deployment.query.count()
    successful_deps = Deployment.query.filter(
        Deployment.deployment_status.in_(("RUNNING", "ROLLED_BACK"))
    ).count()
    failed_deps = Deployment.query.filter_by(deployment_status="FAILED").count()

    active_ec2 = ResourceTracking.query.filter_by(
        resource_type="ec2_instance", resource_status="running"
    ).count()
    tracked_resources = ResourceTracking.query.filter(
        ResourceTracking.resource_status.notin_(("terminated", "deleted"))
    ).count()
    active_ebs = EbsVolume.query.filter(EbsVolume.status != "deleted").count()
    s3_artifacts = ApplicationArtifact.query.count()
    total_resources = tracked_resources + active_ebs + s3_artifacts

    cost_data = get_cost_overview(user=None)

    queued_jobs = BackgroundJob.query.filter_by(status="QUEUED").count()
    running_jobs = BackgroundJob.query.filter_by(status="RUNNING").count()
    failed_jobs = BackgroundJob.query.filter_by(status="FAILED").count()
    completed_jobs = BackgroundJob.query.filter_by(status="COMPLETED").count()

    status_rows = (
        db.session.query(Deployment.deployment_status, func.count(Deployment.id))
        .group_by(Deployment.deployment_status)
        .all()
    )
    stack_rows = (
        db.session.query(DeploymentTemplate.application_type, func.count(Deployment.id))
        .join(Deployment, Deployment.template_id == DeploymentTemplate.id)
        .group_by(DeploymentTemplate.application_type)
        .all()
    )

    aws_accounts = AwsAccount.query.order_by(AwsAccount.created_at.desc()).limit(20).all()
    templates = DeploymentTemplate.query.order_by(DeploymentTemplate.id.asc()).all()
    recent_logs = ActivityLog.query.order_by(ActivityLog.created_at.desc()).limit(15).all()

    return api_success(
        {
            "metrics": {
                "total_users": total_users,
                "active_users": active_users,
                "total_applications": total_apps,
                "total_deployments": total_deps,
                "successful_deployments": successful_deps,
                "failed_deployments": failed_deps,
                "success_rate_pct": round((successful_deps / total_deps) * 100.0, 1) if total_deps else 0.0,
                "active_ec2_instances": active_ec2,
                "total_managed_resources": total_resources,
                "estimated_monthly_cost_usd": cost_data["summary"]["projected_monthly_cost_usd"],
                "estimated_accrued_cost_usd": cost_data["summary"]["total_estimated_cost_usd"],
            },
            "system_status": {
                "database": "healthy",
                "queued_jobs": queued_jobs,
                "running_jobs": running_jobs,
                "failed_jobs": failed_jobs,
                "completed_jobs": completed_jobs,
            },
            "analytics": {
                "by_status": {st: cnt for st, cnt in status_rows},
                "by_stack": {stk: cnt for stk, cnt in stack_rows},
            },
            "aws_connections": [
                {
                    "id": a.id,
                    "account_name": a.account_name,
                    "aws_account_id": a.aws_account_id,
                    "connection_type": a.connection_type,
                    "default_region": a.default_region,
                    "status": a.status,
                    "max_instances": a.max_instances,
                    "monthly_spending_limit_usd": float(a.monthly_spending_limit_usd),
                }
                for a in aws_accounts
            ],
            "templates": [
                {
                    "id": t.id,
                    "template_name": t.template_name,
                    "application_type": t.application_type,
                    "version": t.version,
                    "status": t.status,
                }
                for t in templates
            ],
            "recent_activity": [
                {
                    "id": log.id,
                    "user_id": log.user_id,
                    "activity": log.activity,
                    "activity_type": log.activity_type,
                    "activity_status": log.activity_status,
                    "created_at": log.created_at.isoformat(),
                }
                for log in recent_logs
            ],
        }
    )


@admin_api_bp.get("/users")
@admin_required
def list_users():
    """List all registered users for administrator management."""
    users = User.query.order_by(User.created_at.desc()).all()
    return api_success({"users": [u.to_dict() for u in users]})


@admin_api_bp.patch("/users/<int:user_id>")
@admin_required
def update_user(user_id: int):
    """Update user role or active status."""
    payload = AdminUserUpdateRequest.model_validate(request.get_json(silent=True) or {})
    user = db.session.get(User, user_id)
    if not user:
        return api_error("NOT_FOUND", "User not found.", 404)

    if user.id == current_user.id and payload.is_active is False:
        return api_error("INVALID_OPERATION", "Administrators cannot disable their own account.", 400)
    if user.id == current_user.id and payload.role == "developer":
        return api_error("INVALID_OPERATION", "Administrators cannot demote themselves.", 400)

    changes = []
    if payload.role is not None and payload.role != user.role:
        changes.append(f"role={payload.role}")
        user.role = payload.role
    if payload.is_active is not None and payload.is_active != user.is_active:
        changes.append(f"is_active={payload.is_active}")
        user.is_active = payload.is_active

    if changes:
        log_activity(
            activity=f"Admin updated user {user.email}: {', '.join(changes)}",
            activity_type="admin",
            user_id=current_user.id,
            status="SUCCESS",
            commit=False,
        )
        db.session.commit()

    return api_success({"user": user.to_dict()})


@admin_api_bp.post("/applications/<int:app_id>/permissions")
@admin_required
def grant_application_permission(app_id: int):
    """Grant or update developer access on an application."""
    application = Application.query.filter_by(id=app_id, is_deleted=False).first()
    if not application:
        return api_error("NOT_FOUND", "Application not found.", 404)

    body = request.get_json(silent=True) or {}
    target_user_id = body.get("user_id")
    access_level = body.get("access_level", "deploy")
    if access_level not in ("view", "deploy", "manage"):
        return api_error("VALIDATION_ERROR", "Invalid access_level.", 422)

    target_user = db.session.get(User, target_user_id) if target_user_id else None
    if not target_user:
        return api_error("NOT_FOUND", "Target user not found.", 404)

    perm = ApplicationPermission.query.filter_by(
        application_id=application.id, user_id=target_user.id
    ).first()
    if perm:
        perm.access_level = access_level
        perm.granted_by = current_user.id
    else:
        perm = ApplicationPermission(
            application_id=application.id,
            user_id=target_user.id,
            access_level=access_level,
            granted_by=current_user.id,
        )
        db.session.add(perm)

    log_activity(
        activity=f"Granted {access_level} access on {application.app_name} to {target_user.email}",
        activity_type="admin",
        user_id=current_user.id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"message": "Permission updated.", "access_level": access_level})


@admin_api_bp.get("/audit-logs")
@admin_required
def list_audit_logs():
    """Search and filter activity logs (admin only)."""
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 25, type=int)))
    activity_type = request.args.get("activity_type")
    user_id = request.args.get("user_id", type=int)
    status = request.args.get("status")

    query = ActivityLog.query
    if activity_type:
        query = query.filter_by(activity_type=activity_type)
    if user_id:
        query = query.filter_by(user_id=user_id)
    if status:
        query = query.filter_by(activity_status=status)

    pagination = query.order_by(ActivityLog.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return api_success(
        {
            "logs": [
                {
                    "id": item.id,
                    "user_id": item.user_id,
                    "activity": item.activity,
                    "activity_type": item.activity_type,
                    "application_id": item.application_id,
                    "activity_status": item.activity_status,
                    "ip_address": item.ip_address,
                    "created_at": item.created_at.isoformat(),
                }
                for item in pagination.items
            ]
        },
        meta={
            "page": page,
            "per_page": per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        },
    )


@admin_api_bp.get("/settings")
@admin_required
def get_platform_settings():
    """Retrieve administrator-configured platform settings."""
    rows = PlatformSetting.query.order_by(PlatformSetting.setting_key.asc()).all()
    return api_success(
        {
            "settings": {
                r.setting_key: ("********" if r.is_encrypted else r.setting_value)
                for r in rows
            }
        }
    )


@admin_api_bp.put("/settings")
@admin_required
def update_platform_settings():
    """Create or update non-secret platform settings (never stores static AWS keys)."""
    body = request.get_json(silent=True) or {}
    forbidden_keys = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}
    for key, val in body.items():
        if key.upper() in forbidden_keys:
            return api_error(
                "FORBIDDEN_SETTING",
                "Static AWS access keys must never be stored in the database. Use IAM Roles.",
                400,
            )
        row = PlatformSetting.query.filter_by(setting_key=key).first()
        if row:
            row.setting_value = str(val)
            row.updated_by = current_user.id
        else:
            db.session.add(
                PlatformSetting(
                    setting_key=key,
                    setting_value=str(val),
                    is_encrypted=False,
                    updated_by=current_user.id,
                )
            )
    log_activity(
        activity=f"Updated platform settings: {', '.join(body.keys())}",
        activity_type="admin",
        user_id=current_user.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"message": "Platform settings updated."})


@admin_api_bp.get("/aws-verify")
@admin_required
def verify_aws_iam():
    """Verify active AWS IAM Role connectivity via STS."""
    region = request.args.get("region", "us-east-1")
    try:
        identity = verify_aws_connection(region=region)
        return api_success({"aws": identity})
    except AWSProvisioningError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
