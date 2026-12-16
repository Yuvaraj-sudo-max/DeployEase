"""Dashboard & analytics aggregation service (SRS Module 2)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ..models import (
    ActivityLog,
    Application,
    ApplicationPermission,
    Deployment,
    HealthMonitoring,
    ResourceTracking,
)
from ..models.base import utcnow
from .cost_service import get_cost_overview


def resolve_date_range(
    range_key: str = "30d", start_str: str | None = None, end_str: str | None = None
) -> tuple[datetime, datetime]:
    """Resolve Today, Last 7 Days, Last 30 Days, or Custom date ranges."""
    now = utcnow()
    if range_key == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, now
    if range_key == "7d":
        return now - timedelta(days=7), now
    if range_key == "custom" and start_str and end_str:
        start = datetime.fromisoformat(start_str)
        end = datetime.fromisoformat(end_str)
        if end.hour == 0 and end.minute == 0 and end.second == 0:
            end = end.replace(hour=23, minute=59, second=59)
        return start, end
    return now - timedelta(days=30), now


def _accessible_app_ids(user) -> list[int] | None:
    """Return None for admins (all apps) or list of permitted app IDs for developers."""
    if user.is_admin:
        return None
    owned = [a.id for a in Application.query.filter_by(created_by=user.id).all()]
    granted = [
        p.application_id
        for p in ApplicationPermission.query.filter_by(user_id=user.id).all()
    ]
    return list(set(owned) | set(granted))


def get_dashboard_summary(
    user,
    range_key: str = "30d",
    start_str: str | None = None,
    end_str: str | None = None,
) -> dict[str, Any]:
    """Compute live dashboard metrics, server overview, health summary, and Chart.js data."""
    start_dt, end_dt = resolve_date_range(range_key, start_str, end_str)
    app_ids = _accessible_app_ids(user)

    app_q = Application.query.filter_by(is_deleted=False)
    dep_q = Deployment.query.filter(
        Deployment.deployed_at >= start_dt, Deployment.deployed_at <= end_dt
    )
    res_q = ResourceTracking.query.filter(
        ResourceTracking.resource_status.notin_(("terminated", "deleted"))
    )
    act_q = ActivityLog.query.filter(
        ActivityLog.created_at >= start_dt, ActivityLog.created_at <= end_dt
    )

    if app_ids is not None:
        if not app_ids:
            app_q = app_q.filter(Application.id == -1)
            dep_q = dep_q.filter(Deployment.id == -1)
            res_q = res_q.filter(ResourceTracking.id == -1)
            act_q = act_q.filter(ActivityLog.user_id == user.id)
        else:
            app_q = app_q.filter(Application.id.in_(app_ids))
            dep_q = dep_q.filter(Deployment.application_id.in_(app_ids))
            res_q = res_q.filter(ResourceTracking.application_id.in_(app_ids))
            act_q = act_q.filter(
                (ActivityLog.application_id.in_(app_ids)) | (ActivityLog.user_id == user.id)
            )

    apps = app_q.all()
    deployments = dep_q.all()
    resources = res_q.all()
    recent_activities = act_q.order_by(ActivityLog.created_at.desc()).limit(10).all()

    successful = sum(1 for d in deployments if d.deployment_status in ("RUNNING", "ROLLED_BACK"))
    failed = sum(1 for d in deployments if d.deployment_status == "FAILED")
    active = sum(
        1
        for d in deployments
        if d.deployment_status
        in ("PENDING", "VALIDATING", "PROVISIONING", "INSTALLING", "DEPLOYING", "HEALTH_CHECKING", "ROLLING_BACK")
    )
    completed = successful + failed
    success_rate = round((successful / completed) * 100.0, 1) if completed > 0 else 0.0

    ec2_running = sum(
        1
        for r in resources
        if r.resource_type == "ec2_instance" and r.resource_status == "running"
    )
    ec2_stopped = sum(
        1
        for r in resources
        if r.resource_type == "ec2_instance" and r.resource_status == "stopped"
    )

    # Latest health status per active app
    healthy_count = 0
    unhealthy_count = 0
    unknown_count = 0
    for app in apps:
        latest_probe = (
            HealthMonitoring.query.filter_by(application_id=app.id)
            .order_by(HealthMonitoring.checked_at.desc())
            .first()
        )
        if not latest_probe or latest_probe.health_status == "Unknown":
            unknown_count += 1
        elif latest_probe.health_status == "Healthy":
            healthy_count += 1
        else:
            unhealthy_count += 1

    cost_data = get_cost_overview(user=user)

    # Chart.js deployment trend by day
    trend_buckets: dict[str, dict[str, int]] = {}
    for d in deployments:
        day_key = d.deployed_at.strftime("%Y-%m-%d")
        bucket = trend_buckets.setdefault(day_key, {"success": 0, "failed": 0})
        if d.deployment_status in ("RUNNING", "ROLLED_BACK"):
            bucket["success"] += 1
        elif d.deployment_status == "FAILED":
            bucket["failed"] += 1
    sorted_days = sorted(trend_buckets.keys())

    # Chart.js resource distribution
    type_counts: dict[str, int] = {}
    for a in apps:
        type_counts[a.deployment_type] = type_counts.get(a.deployment_type, 0) + 1

    return {
        "range": range_key,
        "overview": {
            "total_applications": len(apps),
            "total_deployments": len(deployments),
            "successful_deployments": successful,
            "failed_deployments": failed,
            "active_deployments": active,
            "deployment_success_rate": success_rate,
            "running_ec2_instances": ec2_running,
            "stopped_ec2_instances": ec2_stopped,
            "managed_resources": len(resources),
            "estimated_total_cost_usd": cost_data["summary"]["total_estimated_cost_usd"],
            "estimated_monthly_cost_usd": cost_data["summary"]["projected_monthly_cost_usd"],
        },
        "health_summary": {
            "healthy": healthy_count,
            "unhealthy": unhealthy_count,
            "unknown": unknown_count,
        },
        "charts": {
            "deployment_trend": {
                "labels": sorted_days,
                "success": [trend_buckets[day]["success"] for day in sorted_days],
                "failed": [trend_buckets[day]["failed"] for day in sorted_days],
            },
            "app_distribution": {
                "labels": list(type_counts.keys()),
                "counts": list(type_counts.values()),
            },
        },
        "recent_activities": [
            {
                "id": act.id,
                "activity": act.activity,
                "activity_type": act.activity_type,
                "status": act.activity_status,
                "created_at": act.created_at.isoformat(),
            }
            for act in recent_activities
        ],
    }
