"""Notifications, Cost Estimation, Scheduled Tasks, and AWS Resource Inventory routes."""

from __future__ import annotations

from flask import Blueprint, request
from flask_login import current_user, login_required

from ..extensions import db
from ..middleware.rbac import user_has_app_access
from ..models import Application, Notification, ScheduledTask
from ..schemas.app_schema import ScheduleCreateRequest
from ..services.audit_service import log_activity
from ..services.cost_service import get_cost_overview
from ..services.resource_service import list_managed_resources, sync_live_ec2_inventory
from ..services.scheduler_service import SchedulerError, create_scheduled_task, update_scheduled_task
from ..utils.responses import api_error, api_success

ops_api_bp = Blueprint("ops_api", __name__, url_prefix="/api/v1")


# --- Notifications (Module 12) ---

@ops_api_bp.get("/notifications")
@login_required
def list_notifications():
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 20, type=int)))
    unread_only = request.args.get("unread_only", "false").lower() == "true"

    query = Notification.query.filter_by(user_id=current_user.id)
    if unread_only:
        query = query.filter_by(is_read=False)
    pagination = query.order_by(Notification.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    unread_count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return api_success(
        {
            "notifications": [
                {
                    "id": n.id,
                    "title": n.title,
                    "message": n.message,
                    "notification_type": n.notification_type,
                    "is_read": n.is_read,
                    "application_id": n.application_id,
                    "deployment_id": n.deployment_id,
                    "created_at": n.created_at.isoformat(),
                }
                for n in pagination.items
            ],
            "unread_count": unread_count,
        },
        meta={"page": page, "per_page": per_page, "total": pagination.total},
    )


@ops_api_bp.patch("/notifications/<int:notif_id>/read")
@login_required
def mark_notification_read(notif_id: int):
    notif = Notification.query.filter_by(id=notif_id, user_id=current_user.id).first()
    if not notif:
        return api_error("NOT_FOUND", "Notification not found.", 404)
    notif.is_read = True
    db.session.commit()
    return api_success({"id": notif.id, "is_read": True})


@ops_api_bp.post("/notifications/read-all")
@login_required
def mark_all_notifications_read():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True}
    )
    db.session.commit()
    return api_success({"message": "All notifications marked as read."})


# --- AWS Cost Estimation (Module 15) ---

@ops_api_bp.get("/costs/overview")
@login_required
def cost_overview():
    return api_success(get_cost_overview(user=current_user))


# --- Scheduled Server Management (Module 16) ---

@ops_api_bp.get("/schedules")
@login_required
def list_schedules():
    query = ScheduledTask.query
    if not current_user.is_admin:
        query = query.filter_by(created_by=current_user.id)
    tasks = query.order_by(ScheduledTask.created_at.desc()).all()
    results = []
    for t in tasks:
        app = db.session.get(Application, t.application_id)
        results.append(
            {
                "id": t.id,
                "application_id": t.application_id,
                "application_name": app.app_name if app else None,
                "instance_id": t.instance_id,
                "task_type": t.task_type,
                "schedule_mode": t.schedule_mode,
                "scheduled_date": t.scheduled_date.isoformat() if t.scheduled_date else None,
                "scheduled_time": t.scheduled_time.strftime("%H:%M:%S"),
                "timezone": t.timezone,
                "is_enabled": t.is_enabled,
                "status": t.status,
                "last_executed_at": t.last_executed_at.isoformat() if t.last_executed_at else None,
            }
        )
    return api_success({"schedules": results})


@ops_api_bp.post("/schedules")
@login_required
def create_schedule():
    payload = ScheduleCreateRequest.model_validate(request.get_json(silent=True) or {})
    app = Application.query.filter_by(id=payload.application_id, is_deleted=False).first()
    if not app:
        return api_error("NOT_FOUND", "Application not found.", 404)
    if not user_has_app_access(current_user, app, "manage"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    try:
        task = create_scheduled_task(
            application=app,
            user_id=current_user.id,
            task_type=payload.task_type,
            schedule_mode=payload.schedule_mode,
            scheduled_time_str=payload.scheduled_time,
            timezone_name=payload.timezone,
            scheduled_date_str=payload.scheduled_date,
            authorize_production=payload.authorize_production,
        )
        return api_success(
            {"id": task.id, "status": task.status, "instance_id": task.instance_id},
            status_code=201,
        )
    except SchedulerError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@ops_api_bp.put("/schedules/<int:task_id>")
@login_required
def edit_schedule(task_id: int):
    task = db.session.get(ScheduledTask, task_id)
    if not task:
        return api_error("NOT_FOUND", "Scheduled task not found.", 404)
    app = db.session.get(Application, task.application_id)
    if not app or not user_has_app_access(current_user, app, "manage"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    body = request.get_json(silent=True) or {}
    try:
        updated = update_scheduled_task(
            task=task,
            application=app,
            user_id=current_user.id,
            task_type=body.get("task_type"),
            schedule_mode=body.get("schedule_mode"),
            scheduled_time_str=body.get("scheduled_time"),
            timezone_name=body.get("timezone"),
            scheduled_date_str=body.get("scheduled_date"),
            authorize_production=bool(body.get("authorize_production", False)),
        )
        return api_success(
            {
                "id": updated.id,
                "task_type": updated.task_type,
                "schedule_mode": updated.schedule_mode,
                "scheduled_date": updated.scheduled_date.isoformat() if updated.scheduled_date else None,
                "scheduled_time": updated.scheduled_time.strftime("%H:%M:%S"),
                "timezone": updated.timezone,
                "status": updated.status,
            }
        )
    except SchedulerError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@ops_api_bp.patch("/schedules/<int:task_id>/toggle")
@login_required
def toggle_schedule(task_id: int):
    task = db.session.get(ScheduledTask, task_id)
    if not task:
        return api_error("NOT_FOUND", "Scheduled task not found.", 404)
    app = db.session.get(Application, task.application_id)
    if not app or not user_has_app_access(current_user, app, "manage"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    task.is_enabled = not task.is_enabled
    task.status = "pending" if task.is_enabled else "disabled"
    db.session.commit()
    return api_success({"id": task.id, "is_enabled": task.is_enabled, "status": task.status})


@ops_api_bp.delete("/schedules/<int:task_id>")
@login_required
def delete_schedule(task_id: int):
    task = db.session.get(ScheduledTask, task_id)
    if not task:
        return api_error("NOT_FOUND", "Scheduled task not found.", 404)
    app = db.session.get(Application, task.application_id)
    if not app or not user_has_app_access(current_user, app, "manage"):
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    db.session.delete(task)
    log_activity(
        activity=f"Deleted scheduled task #{task_id} for {app.app_name}",
        activity_type="schedule",
        user_id=current_user.id,
        application_id=app.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return api_success({"message": "Schedule deleted."})


# --- AWS Resource Management (Module 17) ---

@ops_api_bp.get("/resources")
@login_required
def list_resources():
    app_id = request.args.get("application_id", type=int)
    resource_type = request.args.get("resource_type")
    items = list_managed_resources(
        user=current_user, application_id=app_id, resource_type=resource_type
    )
    return api_success({"resources": items})


@ops_api_bp.post("/resources/sync")
@login_required
def sync_resources():
    """Refresh live EC2 states and IP addresses from AWS."""
    result = sync_live_ec2_inventory(user=current_user)
    return api_success(result)
