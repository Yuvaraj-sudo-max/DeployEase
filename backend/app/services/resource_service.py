"""AWS resource inventory, live state sync, and unused resource detection (Section 14 & 16)."""

from __future__ import annotations

from typing import Any

from ..extensions import db
from ..models import (
    Application,
    ApplicationArtifact,
    ApplicationPermission,
    Deployment,
    EbsVolume,
    Ec2Instance,
    ResourceTracking,
    User,
)
from .aws_ec2_service import AWSProvisioningError, get_instance_live_status


def _allowed_app_ids_for_user(user) -> list[int] | None:
    """Return accessible application IDs for non-admin users, or None for full admin scope."""
    if not user or user.is_admin:
        return None
    owned = [a.id for a in Application.query.filter_by(created_by=user.id).all()]
    granted = [
        p.application_id
        for p in ApplicationPermission.query.filter_by(user_id=user.id).all()
    ]
    return list(set(owned) | set(granted)) or [-1]


def list_managed_resources(
    user=None,
    application_id: int | None = None,
    resource_type: str | None = None,
) -> list[dict[str, Any]]:
    """Return DeployEase-managed EC2, SG, EBS, and S3 artifact inventory with IP/ownership metadata."""
    results: list[dict[str, Any]] = []
    allowed_ids = _allowed_app_ids_for_user(user)

    # 1. Tracked EC2 instances & Security Groups
    if not resource_type or resource_type in ("ec2_instance", "security_group"):
        query = ResourceTracking.query
        if user and not user.is_admin:
            query = query.filter(
                (ResourceTracking.owner_id == user.id)
                | (ResourceTracking.application_id.in_(allowed_ids or [-1]))
            )
        if application_id:
            query = query.filter(ResourceTracking.application_id == application_id)
        if resource_type:
            query = query.filter(ResourceTracking.resource_type == resource_type)

        for row in query.order_by(ResourceTracking.created_at.desc()).all():
            app = db.session.get(Application, row.application_id)
            owner = db.session.get(User, row.owner_id)
            ec2_rec = (
                Ec2Instance.query.filter_by(instance_id=row.resource_id).first()
                if row.resource_type == "ec2_instance"
                else None
            )
            dep = db.session.get(Deployment, row.deployment_id) if row.deployment_id else None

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
                    "public_ip": ec2_rec.public_ip if ec2_rec else (dep.public_ip if dep else None),
                    "private_ip": ec2_rec.private_ip if ec2_rec else None,
                    "resource_status": row.resource_status,
                    "tags": row.tags_json or {},
                    "owner_id": row.owner_id,
                    "owner_name": owner.name if owner else str(row.owner_id),
                    "is_shared": row.is_shared,
                    "is_unused": is_unused,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
            )

    # 2. EBS Volumes
    if not resource_type or resource_type == "ebs_volume":
        ebs_q = EbsVolume.query
        if allowed_ids is not None:
            ebs_q = ebs_q.filter(EbsVolume.application_id.in_(allowed_ids))
        if application_id:
            ebs_q = ebs_q.filter(EbsVolume.application_id == application_id)
        for vol in ebs_q.order_by(EbsVolume.created_at.desc()).all():
            app = db.session.get(Application, vol.application_id)
            owner = db.session.get(User, app.created_by) if app else None
            ec2_rec = db.session.get(Ec2Instance, vol.ec2_instance_record_id) if vol.ec2_instance_record_id else None
            results.append(
                {
                    "id": f"ebs-{vol.id}",
                    "resource_id": vol.volume_id or f"ebs-{vol.id}",
                    "resource_type": "ebs_volume",
                    "application_id": vol.application_id,
                    "application_name": app.app_name if app else "Unknown",
                    "region": ec2_rec.region if ec2_rec else "—",
                    "instance_type": f"{vol.size_gb} GiB {vol.volume_type}" + (" (enc)" if vol.encrypted else ""),
                    "public_ip": None,
                    "private_ip": None,
                    "resource_status": vol.status,
                    "tags": {"Retention": vol.retention_policy},
                    "owner_id": app.created_by if app else None,
                    "owner_name": owner.name if owner else "—",
                    "is_shared": False,
                    "is_unused": vol.status in ("available", "retained"),
                    "created_at": vol.created_at.isoformat() if vol.created_at else None,
                }
            )

    # 3. Private S3 Artifacts
    if not resource_type or resource_type == "s3_artifact":
        art_q = ApplicationArtifact.query
        if user and not user.is_admin:
            art_q = art_q.filter(
                (ApplicationArtifact.uploaded_by == user.id)
                | (ApplicationArtifact.application_id.in_(allowed_ids or [-1]))
            )
        if application_id:
            art_q = art_q.filter(ApplicationArtifact.application_id == application_id)
        for art in art_q.order_by(ApplicationArtifact.created_at.desc()).all():
            app = db.session.get(Application, art.application_id) if art.application_id else None
            owner = db.session.get(User, art.uploaded_by)
            results.append(
                {
                    "id": f"s3-{art.id}",
                    "resource_id": f"s3://{art.s3_bucket}/{art.s3_key}",
                    "resource_type": "s3_artifact",
                    "application_id": art.application_id,
                    "application_name": app.app_name if app else art.original_filename,
                    "region": "s3",
                    "instance_type": f"{round(art.file_size_bytes / 1024, 1)} KB ZIP",
                    "public_ip": None,
                    "private_ip": None,
                    "resource_status": art.validation_status,
                    "tags": {"Scan": art.scan_status},
                    "owner_id": art.uploaded_by,
                    "owner_name": owner.name if owner else str(art.uploaded_by),
                    "is_shared": False,
                    "is_unused": art.application_id is None,
                    "created_at": art.created_at.isoformat() if art.created_at else None,
                }
            )

    return results


def sync_live_ec2_inventory(user=None) -> dict[str, Any]:
    """Query AWS DescribeInstances for active managed EC2 instances and refresh DB state."""
    allowed_ids = _allowed_app_ids_for_user(user)
    query = Ec2Instance.query.filter(Ec2Instance.state != "terminated")
    if allowed_ids is not None:
        query = query.filter(Ec2Instance.application_id.in_(allowed_ids))

    synced = 0
    errors: list[dict[str, str]] = []
    for rec in query.all():
        app = db.session.get(Application, rec.application_id)
        try:
            live = get_instance_live_status(rec.instance_id, rec.region, application=app)
            state = live.get("state") or rec.state
            rec.state = state
            rec.public_ip = live.get("public_ip") or rec.public_ip
            rec.private_ip = live.get("private_ip") or rec.private_ip

            rt = ResourceTracking.query.filter_by(resource_id=rec.instance_id).first()
            if rt:
                rt.resource_status = state
            dep = db.session.get(Deployment, rec.deployment_id)
            if dep and live.get("public_ip"):
                dep.public_ip = live["public_ip"]
            synced += 1
        except AWSProvisioningError as exc:
            errors.append({"instance_id": rec.instance_id, "error": exc.message})

    db.session.commit()
    return {"synced_count": synced, "errors": errors}
