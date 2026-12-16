"""AWS EC2 cost estimation service (SRS Module 15)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..extensions import db
from ..models import (
    Application,
    ApplicationPermission,
    InstancePricing,
    InstanceUptimeLog,
    ResourceTracking,
)
from ..models.base import utcnow

COST_DISCLAIMER = (
    "Estimated costs use configured regional hourly EC2 rates × running hours. "
    "Estimates exclude EBS storage, data transfer, Elastic IPs, taxes, and other AWS charges, "
    "and do not represent actual AWS billing amounts."
)


def calculate_running_hours(instance_id: str, now: datetime | None = None) -> float:
    """Compute cumulative running hours across start/stop intervals for an EC2 instance."""
    ref = now or utcnow()
    intervals = InstanceUptimeLog.query.filter_by(instance_id=instance_id).all()
    total_seconds = 0.0
    for iv in intervals:
        end = iv.stopped_at or ref
        if end > iv.started_at:
            total_seconds += (end - iv.started_at).total_seconds()
    return round(total_seconds / 3600.0, 4)


def get_cost_overview(user=None) -> dict[str, Any]:
    """Compute estimated hourly, daily, monthly, and total EC2 costs across managed instances."""
    query = ResourceTracking.query.filter(
        ResourceTracking.resource_type == "ec2_instance",
        ResourceTracking.resource_status != "terminated",
    )
    if user and not user.is_admin:
        granted_ids = [
            p.application_id
            for p in ApplicationPermission.query.filter_by(user_id=user.id).all()
        ]
        query = query.filter(
            (ResourceTracking.owner_id == user.id)
            | (ResourceTracking.application_id.in_(granted_ids or [-1]))
        )

    instances = query.all()
    now = utcnow()
    items = []
    total_estimated_cost = 0.0
    total_hourly_burn = 0.0
    warnings: list[dict[str, Any]] = []

    for res in instances:
        app = db.session.get(Application, res.application_id)
        if not app:
            continue
        pricing = InstancePricing.query.filter_by(
            region=res.region, instance_type=res.instance_type or "t3.micro"
        ).first()
        hourly_rate = float(pricing.hourly_rate_usd) if pricing else 0.0104
        rate_updated_at = pricing.rate_updated_at.isoformat() if pricing else None

        running_hours = calculate_running_hours(res.resource_id, now=now)
        is_running = res.resource_status == "running"
        estimated_total = round(hourly_rate * running_hours, 4)
        estimated_daily = round(hourly_rate * 24, 4)
        estimated_monthly = round(hourly_rate * 730, 2)

        total_estimated_cost += estimated_total
        if is_running:
            total_hourly_burn += hourly_rate

        if is_running and app.environment_type == "development" and running_hours >= 24.0:
            warnings.append(
                {
                    "type": "long_running_dev",
                    "application_id": app.id,
                    "app_name": app.app_name,
                    "instance_id": res.resource_id,
                    "message": f"Development instance {res.resource_id} has run for {running_hours:.1f} hours.",
                }
            )
        if app.monthly_budget_usd is not None and estimated_total > float(app.monthly_budget_usd):
            warnings.append(
                {
                    "type": "budget_exceeded",
                    "application_id": app.id,
                    "app_name": app.app_name,
                    "instance_id": res.resource_id,
                    "message": (
                        f"Estimated cost (${estimated_total:.2f}) exceeds configured budget "
                        f"(${float(app.monthly_budget_usd):.2f})."
                    ),
                }
            )

        items.append(
            {
                "application_id": app.id,
                "application_name": app.app_name,
                "environment_type": app.environment_type,
                "instance_id": res.resource_id,
                "instance_type": res.instance_type or "t3.micro",
                "region": res.region,
                "resource_status": res.resource_status,
                "running_hours": running_hours,
                "hourly_rate_usd": hourly_rate,
                "rate_updated_at": rate_updated_at,
                "estimated_daily_cost_usd": estimated_daily,
                "estimated_monthly_cost_usd": estimated_monthly,
                "estimated_total_cost_usd": estimated_total,
            }
        )

    return {
        "items": items,
        "summary": {
            "active_instance_count": len(items),
            "current_hourly_burn_usd": round(total_hourly_burn, 4),
            "total_estimated_cost_usd": round(total_estimated_cost, 4),
            "projected_monthly_cost_usd": round(total_hourly_burn * 730, 2),
        },
        "warnings": warnings,
        "disclaimer": COST_DISCLAIMER,
    }
