"""Scheduled EC2 start/stop management service (SRS Module 16)."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timezone

import pytz

from ..extensions import db
from ..models import Application, Deployment, ScheduledTask
from ..models.base import utcnow
from .audit_service import log_activity
from .aws_ec2_service import control_ec2_instance
from .notification_service import create_notification


class SchedulerError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def create_scheduled_task(
    application: Application,
    user_id: int,
    task_type: str,
    schedule_mode: str,
    scheduled_time_str: str,
    timezone_name: str = "UTC",
    scheduled_date_str: str | None = None,
    authorize_production: bool = False,
) -> ScheduledTask:
    """Validate and persist a scheduled EC2 start/stop task."""
    if timezone_name not in pytz.all_timezones_set:
        raise SchedulerError("INVALID_TIMEZONE", f"Unknown timezone '{timezone_name}'.", 422)

    if (
        application.environment_type == "production"
        and task_type == "stop"
        and not authorize_production
    ):
        raise SchedulerError(
            "PRODUCTION_AUTH_REQUIRED",
            "Production environments require explicit authorization before scheduling automatic shutdown.",
            403,
        )

    active_dep = (
        db.session.get(Deployment, application.active_deployment_id)
        if application.active_deployment_id
        else None
    )
    if not active_dep or not active_dep.instance_id:
        raise SchedulerError(
            "NO_EC2_INSTANCE",
            "Application has no active EC2 instance to schedule.",
            400,
        )

    parsed_time = dt_time.fromisoformat(
        scheduled_time_str if len(scheduled_time_str) == 8 else f"{scheduled_time_str}:00"
    )
    parsed_date = None
    if schedule_mode == "once":
        if not scheduled_date_str:
            raise SchedulerError(
                "MISSING_DATE", "scheduled_date is required for one-time schedules.", 422
            )
        parsed_date = date.fromisoformat(scheduled_date_str)

    task = ScheduledTask(
        application_id=application.id,
        instance_id=active_dep.instance_id,
        task_type=task_type,
        schedule_mode=schedule_mode,
        scheduled_date=parsed_date,
        scheduled_time=parsed_time,
        timezone=timezone_name,
        is_enabled=True,
        status="pending",
        created_by=user_id,
    )
    db.session.add(task)
    log_activity(
        activity=f"Scheduled EC2 {task_type} ({schedule_mode}) for {application.app_name}",
        activity_type="schedule",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return task


def update_scheduled_task(
    task: ScheduledTask,
    application: Application,
    user_id: int,
    task_type: str | None = None,
    schedule_mode: str | None = None,
    scheduled_time_str: str | None = None,
    timezone_name: str | None = None,
    scheduled_date_str: str | None = None,
    authorize_production: bool = False,
) -> ScheduledTask:
    """Update an existing scheduled EC2 start/stop task safely."""
    next_type = task_type or task.task_type
    next_mode = schedule_mode or task.schedule_mode
    next_tz = timezone_name or task.timezone

    if next_tz not in pytz.all_timezones_set:
        raise SchedulerError("INVALID_TIMEZONE", f"Unknown timezone '{next_tz}'.", 422)
    if (
        application.environment_type == "production"
        and next_type == "stop"
        and not authorize_production
    ):
        raise SchedulerError(
            "PRODUCTION_AUTH_REQUIRED",
            "Production environments require explicit authorization for shutdown schedules.",
            403,
        )

    if scheduled_time_str:
        task.scheduled_time = dt_time.fromisoformat(
            scheduled_time_str if len(scheduled_time_str) == 8 else f"{scheduled_time_str}:00"
        )
    if next_mode == "once":
        if scheduled_date_str:
            task.scheduled_date = date.fromisoformat(scheduled_date_str)
        elif not task.scheduled_date:
            raise SchedulerError("MISSING_DATE", "scheduled_date is required for one-time schedules.", 422)
    else:
        task.scheduled_date = None

    task.task_type = next_type
    task.schedule_mode = next_mode
    task.timezone = next_tz
    task.status = "pending" if task.is_enabled else "disabled"
    log_activity(
        activity=f"Updated scheduled EC2 {next_type} ({next_mode}) for {application.app_name}",
        activity_type="schedule",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return task


def _due_slot_key(task: ScheduledTask, now_utc: datetime) -> str | None:
    """Return unique YYYY-MM-DDTHH:MM slot key if task is due right now, else None."""
    if not task.is_enabled or task.status == "disabled":
        return None
    tz = pytz.timezone(task.timezone)
    aware_utc = now_utc.replace(tzinfo=timezone.utc)
    local_now = aware_utc.astimezone(tz)

    if local_now.hour != task.scheduled_time.hour or local_now.minute != task.scheduled_time.minute:
        return None

    weekday = local_now.weekday()  # Mon=0 .. Sun=6
    if task.schedule_mode == "once":
        if task.scheduled_date != local_now.date():
            return None
    elif task.schedule_mode == "weekdays":
        if weekday >= 5:
            return None
    elif task.schedule_mode == "weekly":
        if task.scheduled_date and task.scheduled_date.weekday() != weekday:
            return None

    slot = local_now.strftime("%Y-%m-%dT%H:%M")
    if task.last_executed_slot == slot:
        return None
    return slot


def process_due_schedules(now_utc: datetime | None = None) -> int:
    """Evaluate and execute all due scheduled EC2 tasks with duplicate protection."""
    ref = now_utc or utcnow()
    tasks = ScheduledTask.query.filter_by(is_enabled=True).all()
    executed = 0

    for task in tasks:
        slot = _due_slot_key(task, ref)
        if not slot:
            continue

        app = db.session.get(Application, task.application_id)
        dep = (
            db.session.get(Deployment, app.active_deployment_id)
            if app and app.active_deployment_id
            else None
        )
        if not app or not dep:
            continue

        task.status = "running"
        task.last_executed_slot = slot
        task.last_executed_at = ref
        db.session.commit()

        try:
            control_ec2_instance(app, task.instance_id, dep.region, task.task_type)
            app.current_status = "Running" if task.task_type == "start" else "Stopped"
            task.status = "completed" if task.schedule_mode == "once" else "pending"
            if task.schedule_mode == "once":
                task.is_enabled = False
            create_notification(
                user_id=task.created_by,
                title=f"Scheduled EC2 {task.task_type.title()}: {app.app_name}",
                message=f"Executed scheduled '{task.task_type}' on {task.instance_id}.",
                notification_type="info",
                application_id=app.id,
            )
            executed += 1
        except Exception as exc:
            task.status = "failed"
            create_notification(
                user_id=task.created_by,
                title=f"Scheduled Task Failed: {app.app_name}",
                message=f"Scheduled '{task.task_type}' failed: {exc}",
                notification_type="error",
                application_id=app.id,
            )
        db.session.commit()

    return executed
