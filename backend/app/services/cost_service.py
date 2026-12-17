"""AWS EC2 + EBS cost estimation and guardrail tracking service (Section 16)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from flask import current_app

from ..extensions import db
from ..models import (
    Application,
    ApplicationPermission,
    AwsAccount,
    Deployment,
    EbsVolume,
    InstancePricing,
    InstanceUptimeLog,
    ResourceTracking,
)
from ..models.base import utcnow
from .infra_catalog_service import EBS_MONTHLY_RATE_PER_GB

COST_DISCLAIMER = (
    "Estimated charges use configured regional hourly EC2 rates × running hours plus EBS volume rates. "
    "Estimates exclude data transfer, Elastic IPs, NAT gateways, snapshots, taxes, and other AWS charges, "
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
    """Compute EC2 compute + EBS storage hourly/daily/monthly/total estimates and limit warnings."""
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
    items: list[dict[str, Any]] = []
    total_estimated_cost = 0.0
    total_hourly_burn = 0.0
    total_ec2_monthly = 0.0
    total_ebs_monthly = 0.0
    warnings: list[dict[str, Any]] = []

    for res in instances:
        app = db.session.get(Application, res.application_id)
        if not app:
            continue
        pricing = InstancePricing.query.filter_by(
            region=res.region, instance_type=res.instance_type or "t3.micro"
        ).first()
        ec2_hourly = float(pricing.hourly_rate_usd) if pricing else 0.0104
        rate_updated_at = pricing.rate_updated_at.isoformat() if pricing else None

        dep = db.session.get(Deployment, res.deployment_id) if res.deployment_id else None
        vols = EbsVolume.query.filter_by(deployment_id=res.deployment_id).all() if res.deployment_id else []
        if vols:
            ebs_size_gb = sum(v.size_gb for v in vols)
            ebs_type = vols[0].volume_type
            ebs_monthly = round(
                sum(v.size_gb * EBS_MONTHLY_RATE_PER_GB.get(v.volume_type, 0.08) for v in vols),
                4,
            )
        else:
            ebs_size_gb = dep.storage_gb if dep and dep.storage_gb else 20
            ebs_type = "gp3"
            ebs_monthly = round(ebs_size_gb * EBS_MONTHLY_RATE_PER_GB["gp3"], 4)

        ebs_hourly = round(ebs_monthly / 730.0, 5)
        combined_hourly = round(ec2_hourly + ebs_hourly, 5)

        running_hours = calculate_running_hours(res.resource_id, now=now)
        is_running = res.resource_status == "running"
        estimated_total = round((ec2_hourly * running_hours) + (ebs_hourly * running_hours), 4)
        estimated_daily = round(combined_hourly * 24, 4)
        ec2_monthly = round(ec2_hourly * 730, 2)
        estimated_monthly = round(ec2_monthly + ebs_monthly, 2)

        total_estimated_cost += estimated_total
        if is_running:
            total_hourly_burn += combined_hourly
            total_ec2_monthly += ec2_monthly
        # EBS volumes incur storage cost while provisioned even if EC2 is stopped
        total_ebs_monthly += ebs_monthly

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
                "ec2_hourly_usd": ec2_hourly,
                "ebs_size_gb": ebs_size_gb,
                "ebs_volume_type": ebs_type,
                "ebs_hourly_usd": ebs_hourly,
                "ebs_monthly_usd": round(ebs_monthly, 2),
                "hourly_rate_usd": combined_hourly,
                "rate_updated_at": rate_updated_at,
                "estimated_daily_cost_usd": estimated_daily,
                "estimated_monthly_cost_usd": estimated_monthly,
                "estimated_total_cost_usd": estimated_total,
            }
        )

    max_instances_limit = int(current_app.config.get("MAX_ACTIVE_INSTANCES_PER_USER", 10))
    spending_limit_usd = float(current_app.config.get("MAX_MONTHLY_SPEND_LIMIT_USD", 250.0))
    if user:
        accts = AwsAccount.query.filter_by(user_id=user.id).all()
        if accts:
            max_instances_limit = max(a.max_instances for a in accts)
            spending_limit_usd = max(float(a.monthly_spending_limit_usd) for a in accts)

    projected_monthly = round(total_ec2_monthly + total_ebs_monthly, 2)
    if len(items) >= max_instances_limit and max_instances_limit > 0:
        warnings.append(
            {
                "type": "instance_limit_reached",
                "message": f"Active EC2 instances ({len(items)}) reached configured account limit ({max_instances_limit}).",
            }
        )
    if projected_monthly > spending_limit_usd:
        warnings.append(
            {
                "type": "spending_limit_exceeded",
                "message": f"Projected monthly cost (${projected_monthly:.2f}) exceeds spending limit (${spending_limit_usd:.2f}).",
            }
        )

    return {
        "items": items,
        "summary": {
            "active_instance_count": len(items),
            "max_instances_limit": max_instances_limit,
            "monthly_spending_limit_usd": spending_limit_usd,
            "current_hourly_burn_usd": round(total_hourly_burn, 4),
            "total_estimated_cost_usd": round(total_estimated_cost, 4),
            "ec2_monthly_usd": round(total_ec2_monthly, 2),
            "ebs_monthly_usd": round(total_ebs_monthly, 2),
            "projected_monthly_cost_usd": projected_monthly,
        },
        "warnings": warnings,
        "disclaimer": COST_DISCLAIMER,
    }
