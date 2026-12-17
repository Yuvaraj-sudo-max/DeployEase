"""Application lifecycle, validation, deploy, rollback, server controls, and destruction routes."""

from __future__ import annotations

import base64
import shlex

from flask import Blueprint, request
from flask_login import current_user, login_required

from ..extensions import db
from ..middleware.rbac import app_access_required
from ..models import (
    Application,
    ApplicationPermission,
    Deployment,
    DeploymentTemplate,
    HealthMonitoring,
    RollbackRecord,
)
from ..schemas.app_schema import (
    ApplicationCreateRequest,
    ApplicationUpdateRequest,
    DeployTriggerRequest,
    DestroyEnvironmentRequest,
    RollbackTriggerRequest,
)
from ..services.audit_service import log_activity
from ..services.aws_ec2_service import (
    AWSProvisioningError,
    control_ec2_instance,
    get_instance_live_status,
)
from ..services.deployment_service import (
    ACTIVE_DEPLOYMENT_STATUSES,
    DeploymentEngineError,
    enqueue_deployment,
)
from ..services.destruction_service import destroy_environment, preview_destruction
from ..services.env_config_service import get_decrypted_env_map
from ..services.monitoring_service import run_single_health_check
from ..services.remote_exec_service import RemoteExecutionError, execute_remote_commands
from ..services.rollback_service import enqueue_rollback
from ..services.validation_service import run_pre_deployment_validation
from ..utils.responses import api_error, api_success

apps_api_bp = Blueprint("apps_api", __name__, url_prefix="/api/v1/applications")


def _serialize_app(app: Application) -> dict:
    from ..models import Ec2Instance

    active_dep = (
        db.session.get(Deployment, app.active_deployment_id)
        if app.active_deployment_id
        else None
    )
    ec2_rec = (
        Ec2Instance.query.filter_by(deployment_id=active_dep.id).first()
        if active_dep
        else None
    )
    latest_health = (
        HealthMonitoring.query.filter_by(application_id=app.id)
        .order_by(HealthMonitoring.checked_at.desc())
        .first()
    )
    return {
        "id": app.id,
        "app_name": app.app_name,
        "app_version": app.app_version,
        "description": app.description,
        "source_type": app.source_type,
        "repository_url": app.repository_url,
        "branch_name": app.branch_name,
        "deployment_type": app.deployment_type,
        "template_id": app.template_id,
        "template_name": app.template.template_name if app.template else None,
        "web_server": app.web_server,
        "environment_type": app.environment_type,
        "application_port": app.application_port,
        "entry_point": app.entry_point,
        "health_check_path": app.health_check_path,
        "health_check_interval_sec": app.health_check_interval_sec,
        "monthly_budget_usd": float(app.monthly_budget_usd) if app.monthly_budget_usd is not None else None,
        "current_status": app.current_status,
        "app_service_status": app.current_status,
        "active_deployment_id": app.active_deployment_id,
        "instance_id": active_dep.instance_id if active_dep else None,
        "ec2_state": ec2_rec.state if ec2_rec else ("running" if active_dep and active_dep.instance_id and app.current_status == "Running" else "none"),
        "public_ip": ec2_rec.public_ip if ec2_rec and ec2_rec.public_ip else (active_dep.public_ip if active_dep else None),
        "private_ip": ec2_rec.private_ip if ec2_rec else None,
        "application_url": active_dep.application_url if active_dep else None,
        "region": active_dep.region if active_dep else None,
        "instance_type": active_dep.instance_type if active_dep else None,
        "health_status": latest_health.health_status if latest_health else "Unknown",
        "created_by": app.created_by,
        "created_at": app.created_at.isoformat() if app.created_at else None,
    }


@apps_api_bp.get("")
@login_required
def list_applications():
    """List applications accessible to current user with search, filters, and pagination."""
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 20, type=int)))
    search = (request.args.get("search") or "").strip()
    status = request.args.get("status")
    deploy_type = request.args.get("type")

    query = Application.query.filter_by(is_deleted=False)
    if not current_user.is_admin:
        granted_ids = [
            p.application_id
            for p in ApplicationPermission.query.filter_by(user_id=current_user.id).all()
        ]
        query = query.filter(
            (Application.created_by == current_user.id) | (Application.id.in_(granted_ids or [-1]))
        )
    if search:
        query = query.filter(Application.app_name.ilike(f"%{search}%"))
    if status:
        query = query.filter(Application.current_status == status)
    if deploy_type:
        query = query.filter(Application.deployment_type == deploy_type)

    pagination = query.order_by(Application.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return api_success(
        {"applications": [_serialize_app(a) for a in pagination.items]},
        meta={
            "page": page,
            "per_page": per_page,
            "total": pagination.total,
            "pages": pagination.pages,
        },
    )


@apps_api_bp.post("")
@login_required
def create_application():
    """Register a new application (SRS Module 3)."""
    payload = ApplicationCreateRequest.model_validate(request.get_json(silent=True) or {})
    if Application.query.filter_by(app_name=payload.app_name).first():
        return api_error("APP_EXISTS", f"Application '{payload.app_name}' already exists.", 409)

    template = db.session.get(DeploymentTemplate, payload.template_id)
    if not template or template.status != "enabled":
        return api_error("INVALID_TEMPLATE", "Selected deployment template is unavailable.", 400)
    if template.application_type != payload.deployment_type:
        return api_error(
            "TEMPLATE_MISMATCH",
            "deployment_type must match the selected template's application_type.",
            422,
        )

    if payload.source_type == "github" and not (payload.repository_url or "").strip():
        return api_error(
            "VALIDATION_ERROR",
            "repository_url is required when source_type is 'github'.",
            422,
        )

    app_obj = Application(
        app_name=payload.app_name,
        app_version=payload.app_version,
        description=payload.description,
        source_type=payload.source_type,
        repository_url=(payload.repository_url or "").strip() or None,
        branch_name=payload.branch_name,
        deployment_type=payload.deployment_type,
        template_id=template.id,
        web_server=payload.web_server,
        environment_type=payload.environment_type,
        application_port=payload.application_port or template.default_port,
        entry_point=payload.entry_point,
        health_check_path=payload.health_check_path,
        health_check_interval_sec=payload.health_check_interval_sec,
        monthly_budget_usd=payload.monthly_budget_usd,
        current_status="Registered",
        created_by=current_user.id,
    )
    db.session.add(app_obj)
    db.session.flush()
    log_activity(
        activity=f"Registered application {app_obj.app_name}",
        activity_type="app",
        user_id=current_user.id,
        application_id=app_obj.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"application": _serialize_app(app_obj)}, status_code=201)


@apps_api_bp.get("/<int:app_id>")
@app_access_required("view")
def get_application(app_id: int, application: Application):
    """Get single application details and history count."""
    deployments = (
        Deployment.query.filter_by(application_id=application.id)
        .order_by(Deployment.deployed_at.desc())
        .limit(10)
        .all()
    )
    data = _serialize_app(application)
    data["recent_deployments"] = [
        {
            "id": d.id,
            "branch": d.repository_branch,
            "commit_id": d.commit_id,
            "status": d.deployment_status,
            "instance_id": d.instance_id,
            "deployed_at": d.deployed_at.isoformat() if d.deployed_at else None,
            "duration": d.deployment_duration,
        }
        for d in deployments
    ]
    return api_success({"application": data})


@apps_api_bp.put("/<int:app_id>")
@app_access_required("manage")
def update_application(app_id: int, application: Application):
    """Update registered application metadata."""
    payload = ApplicationUpdateRequest.model_validate(request.get_json(silent=True) or {})
    for field in (
        "description",
        "repository_url",
        "branch_name",
        "environment_type",
        "application_port",
        "entry_point",
        "health_check_path",
        "health_check_interval_sec",
        "monthly_budget_usd",
    ):
        val = getattr(payload, field)
        if val is not None:
            setattr(application, field, val)
    if payload.template_id is not None:
        tpl = db.session.get(DeploymentTemplate, payload.template_id)
        if not tpl or tpl.status != "enabled":
            return api_error("INVALID_TEMPLATE", "Selected template is unavailable.", 400)
        application.template_id = tpl.id

    log_activity(
        activity=f"Updated application {application.app_name}",
        activity_type="app",
        user_id=current_user.id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"application": _serialize_app(application)})


@apps_api_bp.delete("/<int:app_id>")
@app_access_required("manage")
def delete_application(app_id: int, application: Application):
    """Delete an undeployed application record (deployed apps require /destroy)."""
    if application.active_deployment_id is not None:
        return api_error(
            "ENVIRONMENT_ACTIVE",
            "Use Environment Destruction (/destroy) to safely tear down deployed AWS resources.",
            400,
        )
    application.is_deleted = True
    log_activity(
        activity=f"Deleted unregistered/undeployed application {application.app_name}",
        activity_type="app",
        user_id=current_user.id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"message": "Application deleted."})


@apps_api_bp.post("/<int:app_id>/validate")
@app_access_required("deploy")
def validate_application(app_id: int, application: Application):
    """Execute 15-point pre-deployment validation (SRS Module 6)."""
    body = request.get_json(silent=True) or {}
    result = run_pre_deployment_validation(
        application,
        region=body.get("region", "us-east-1"),
        instance_type=body.get("instance_type", "t3.micro"),
        storage_gb=int(body.get("storage_gb", 20)),
        branch_override=body.get("branch"),
        check_aws_live=bool(body.get("check_aws_live", True)),
        check_github_live=bool(body.get("check_github_live", True)),
    )
    return api_success(result)


@apps_api_bp.post("/<int:app_id>/deploy")
@app_access_required("deploy")
def deploy_application(app_id: int, application: Application):
    """Enqueue an asynchronous application deployment (SRS Module 8)."""
    payload = DeployTriggerRequest.model_validate(request.get_json(silent=True) or {})
    try:
        deployment = enqueue_deployment(
            application=application,
            user_id=current_user.id,
            region=payload.region,
            instance_type=payload.instance_type,
            storage_gb=payload.storage_gb,
            branch=payload.branch,
            ami_id=payload.ami_id,
            ssh_fallback=payload.ssh_fallback,
            idempotency_key=payload.idempotency_key,
        )
    except DeploymentEngineError as exc:
        return api_error(exc.code, exc.message, exc.status_code)

    return api_success(
        {
            "message": "Deployment queued successfully.",
            "deployment_id": deployment.id,
            "deployment_status": deployment.deployment_status,
        },
        status_code=202,
    )


@apps_api_bp.post("/<int:app_id>/rollback")
@app_access_required("deploy")
def rollback_application(app_id: int, application: Application):
    """Trigger one-click rollback to a previous successful deployment (SRS Module 11)."""
    payload = RollbackTriggerRequest.model_validate(request.get_json(silent=True) or {})
    if not payload.confirm:
        return api_error(
            "CONFIRMATION_REQUIRED",
            "Explicit confirmation is required before performing a rollback.",
            400,
        )
    try:
        record = enqueue_rollback(application, payload.target_deployment_id, current_user.id)
    except DeploymentEngineError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
    return api_success(
        {
            "message": "Rollback queued.",
            "rollback_id": record.id,
            "rollback_status": record.rollback_status,
        },
        status_code=202,
    )


@apps_api_bp.get("/<int:app_id>/rollbacks")
@app_access_required("view")
def list_rollbacks(app_id: int, application: Application):
    """List rollback history for an application."""
    records = (
        RollbackRecord.query.filter_by(application_id=application.id)
        .order_by(RollbackRecord.created_at.desc())
        .all()
    )
    return api_success(
        {
            "rollbacks": [
                {
                    "id": r.id,
                    "previous_deployment_id": r.previous_deployment_id,
                    "target_deployment_id": r.target_deployment_id,
                    "rollback_status": r.rollback_status,
                    "error_message": r.error_message,
                    "created_at": r.created_at.isoformat(),
                    "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                }
                for r in records
            ]
        }
    )


@apps_api_bp.get("/<int:app_id>/health")
@app_access_required("view")
def get_application_health(app_id: int, application: Application):
    """Retrieve health monitoring status, EC2 CloudWatch metrics, and recent history."""
    from ..models import Ec2Instance
    from ..services.monitoring_service import get_ec2_cloudwatch_metrics

    probes = (
        HealthMonitoring.query.filter_by(application_id=application.id)
        .order_by(HealthMonitoring.checked_at.desc())
        .limit(20)
        .all()
    )
    latest = probes[0] if probes else None
    active_dep = (
        db.session.get(Deployment, application.active_deployment_id)
        if application.active_deployment_id
        else None
    )
    ec2_rec = (
        Ec2Instance.query.filter_by(deployment_id=active_dep.id).first()
        if active_dep
        else None
    )
    cw_metrics = get_ec2_cloudwatch_metrics(application, active_dep)

    return api_success(
        {
            "application_name": application.app_name,
            "app_service_status": application.current_status,
            "instance_status": ec2_rec.state if ec2_rec else ("running" if active_dep and active_dep.instance_id else "none"),
            "instance_id": active_dep.instance_id if active_dep else None,
            "health_status": latest.health_status if latest else "Unknown",
            "last_checked_at": latest.checked_at.isoformat() if latest else None,
            "response_status": latest.response_status if latest else None,
            "response_time_ms": latest.response_time if latest else None,
            "interval_seconds": application.health_check_interval_sec,
            "cloudwatch": cw_metrics,
            "history": [
                {
                    "id": p.id,
                    "health_status": p.health_status,
                    "response_status": p.response_status,
                    "response_time_ms": p.response_time,
                    "error_detail": p.error_detail,
                    "checked_at": p.checked_at.isoformat(),
                }
                for p in probes
            ],
        }
    )


@apps_api_bp.post("/<int:app_id>/health/check")
@app_access_required("view")
def trigger_health_check(app_id: int, application: Application):
    """Execute an on-demand HTTP health probe."""
    if not application.active_deployment_id:
        return api_error("NOT_DEPLOYED", "Application has no active deployment.", 400)
    dep = db.session.get(Deployment, application.active_deployment_id)
    if not dep:
        return api_error("NOT_FOUND", "Active deployment not found.", 404)
    probe = run_single_health_check(application, dep)
    return api_success(
        {
            "health_status": probe.health_status,
            "response_status": probe.response_status,
            "response_time_ms": probe.response_time,
            "error_detail": probe.error_detail,
            "checked_at": probe.checked_at.isoformat(),
        }
    )


@apps_api_bp.post("/<int:app_id>/service/<action>")
@app_access_required("deploy")
def control_application_service(app_id: int, action: str, application: Application):
    """Start, stop, restart, or redeploy the application process independently of EC2 (SRS Module 14)."""
    if action not in ("start", "stop", "restart", "redeploy"):
        return api_error("INVALID_ACTION", "Action must be start, stop, restart, or redeploy.", 400)

    if not application.active_deployment_id:
        return api_error("NOT_DEPLOYED", "Application is not currently deployed.", 400)
    dep = db.session.get(Deployment, application.active_deployment_id)
    if not dep or not dep.instance_id:
        return api_error("NO_INSTANCE", "No managed EC2 instance found.", 404)

    if action == "redeploy":
        try:
            new_dep = enqueue_deployment(
                application=application,
                user_id=current_user.id,
                region=dep.region,
                instance_type=dep.instance_type,
                storage_gb=dep.storage_gb,
                branch=application.branch_name,
                redeploy=True,
            )
            return api_success(
                {"message": "Redeployment queued.", "deployment_id": new_dep.id},
                status_code=202,
            )
        except DeploymentEngineError as exc:
            return api_error(exc.code, exc.message, exc.status_code)

    app_slug = shlex.quote(application.app_name.lower())
    app_type = application.deployment_type
    web_srv = application.web_server or ("apache2" if app_type in ("php", "laravel", "wordpress") else "nginx")
    web_unit = "apache2" if web_srv == "apache" else web_srv
    if app_type in ("flask", "django"):
        cmd = f"systemctl {action} deployease-{app_slug}"
    elif app_type == "nodejs":
        cmd = f"pm2 {action} deployease-{app_slug}"
    else:
        cmd = f"systemctl {action} {shlex.quote(web_unit)}"

    from ..models import AwsAccount
    from ..services.aws_iam_service import get_boto3_session_for_account
    from ..services.aws_ssm_service import AwsSsmError, run_shell_commands
    from ..services.remote_exec_service import execute_remote_commands as _orig_exec

    acct_id = dep.aws_account_record_id or application.aws_account_record_id
    try:
        if acct_id and execute_remote_commands is _orig_exec:
            aws_acct = db.session.get(AwsAccount, acct_id)
            session = get_boto3_session_for_account(aws_acct, region=dep.region)
            res = run_shell_commands(session, dep.instance_id, dep.region, ["set -euo pipefail", cmd])
        else:
            res = execute_remote_commands(dep.instance_id, dep.region, ["set -euo pipefail", cmd])
    except (RemoteExecutionError, AwsSsmError) as exc:
        return api_error("REMOTE_EXEC_FAILED", str(exc), 502)

    if res.get("status") != "Success" or res.get("exit_code") != 0:
        application.current_status = "Failed"
        db.session.commit()
        return api_error("SERVICE_CONTROL_FAILED", res.get("stderr") or "Service action failed.", 502)

    application.current_status = "Stopped" if action == "stop" else "Running"
    log_activity(
        activity=f"Application service {action} on {application.app_name}",
        activity_type="service",
        user_id=current_user.id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"message": f"Application service {action} executed.", "status": application.current_status})


@apps_api_bp.post("/<int:app_id>/ec2/<action>")
@app_access_required("manage")
def control_ec2(app_id: int, action: str, application: Application):
    """Start, stop, or reboot the managed EC2 instance (SRS Module 14)."""
    if action not in ("start", "stop", "reboot"):
        return api_error("INVALID_ACTION", "EC2 action must be start, stop, or reboot.", 400)
    if not application.active_deployment_id:
        return api_error("NOT_DEPLOYED", "Application has no deployed EC2 instance.", 400)
    dep = db.session.get(Deployment, application.active_deployment_id)
    if not dep or not dep.instance_id:
        return api_error("NO_INSTANCE", "No EC2 instance ID recorded.", 404)

    try:
        result = control_ec2_instance(application, dep.instance_id, dep.region, action)
        if action == "stop":
            application.current_status = "Stopped"
        elif action == "start":
            application.current_status = "Running"
        log_activity(
            activity=f"EC2 {action} executed on {dep.instance_id} ({application.app_name})",
            activity_type="ec2",
            user_id=current_user.id,
            application_id=application.id,
            status="SUCCESS",
            commit=False,
        )
        db.session.commit()
        return api_success({"ec2": result})
    except AWSProvisioningError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@apps_api_bp.get("/<int:app_id>/ec2/status")
@app_access_required("view")
def ec2_status(app_id: int, application: Application):
    """Fetch live EC2 instance details."""
    if not application.active_deployment_id:
        return api_error("NOT_DEPLOYED", "Application has no deployed EC2 instance.", 400)
    dep = db.session.get(Deployment, application.active_deployment_id)
    if not dep or not dep.instance_id:
        return api_error("NO_INSTANCE", "No EC2 instance ID recorded.", 404)
    try:
        return api_success({"ec2": get_instance_live_status(dep.instance_id, dep.region, application=application)})
    except AWSProvisioningError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@apps_api_bp.get("/<int:app_id>/destroy/preview")
@app_access_required("manage")
def destroy_preview(app_id: int, application: Application):
    """Preview AWS resources that will be deleted before destruction confirmation."""
    return api_success(preview_destruction(application))


@apps_api_bp.post("/<int:app_id>/destroy")
@app_access_required("manage")
def destroy_app_environment(app_id: int, application: Application):
    """Safely terminate owned EC2 instances and unused SGs (SRS Module 19)."""
    payload = DestroyEnvironmentRequest.model_validate(request.get_json(silent=True) or {})
    try:
        result = destroy_environment(
            application,
            user_id=current_user.id,
            confirm=payload.confirm,
            confirm_app_name=payload.confirm_app_name,
        )
        return api_success(result)
    except AWSProvisioningError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
