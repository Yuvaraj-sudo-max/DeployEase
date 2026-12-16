"""AWS resource inventory and unused resource detection (SRS Module 17)."""

from __future__ import annotations

from typing import Any

from ..extensions import db
from ..models import Application, ApplicationPermission, ResourceTracking, User


def list_managed_resources(
    user=None,
    application_id: int | None = None,
    resource_type: str | None = None,
) -> list[dict[str, Any]]:
    """Return DeployEase-managed AWS resources with application mapping and unused flags."""
    query = ResourceTracking.query
    if user and not user.is_admin:
        granted_ids = [
            p.application_id
            for p in ApplicationPermission.query.filter_by(user_id=user.id).all()
        ]
        query = query.filter(
            (ResourceTracking.owner_id == user.id)
            | (ResourceTracking.application_id.in_(granted_ids or [-1]))
        )
    if application_id:
        query = query.filter(ResourceTracking.application_id == application_id)
    if resource_type:
        query = query.filter(ResourceTracking.resource_type == resource_type)

    rows = query.order_by(ResourceTracking.created_at.desc()).all()
    results = []
    for row in rows:
        app = db.session.get(Application, row.application_id)
        owner = db.session.get(User, row.owner_id)
        is_unused = False
        if row.resource_type == "ec2_instance" and row.resource_status == "stopped":
            is_unused = True
        elif row.resource_type == "security_group" and row.resource_status == "active":
            attached_ec2 = ResourceTracking.query.filter(
                ResourceTracking.application_id == row.application_id,
                ResourceTracking.deployment_id == row.deployment_id,
                ResourceTracking.resource_type == "ec2_instance",
                ResourceTracking.resource_status.notin_(("terminated", "deleted")),
            ).count()
            is_unused = attached_ec2 == 0

        results.append(
            {
                "id": row.id,
                "resource_id": row.resource_id,
                "resource_type": row.resource_type,
                "application_id": row.application_id,
                "application_name": app.app_name if app else "Unknown",
                "region": row.region,
                "instance_type": row.instance_type,
                "resource_status": row.resource_status,
                "tags": row.tags_json or {},
                "owner_id": row.owner_id,
                "owner_name": owner.name if owner else str(row.owner_id),
                "is_shared": row.is_shared,
                "is_unused": is_unused,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return results
