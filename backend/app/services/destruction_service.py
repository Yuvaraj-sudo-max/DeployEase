"""Safe application environment destruction service (SRS Module 19)."""

from __future__ import annotations

from typing import Any

from ..extensions import db
from ..models import Application, BackgroundJob, Deployment, ResourceTracking
from .audit_service import log_activity
from .aws_ec2_service import (
    AWSProvisioningError,
    control_ec2_instance,
    delete_security_group_if_unused,
    validate_deployease_ownership,
)
from .notification_service import create_notification


def preview_destruction(application: Application) -> dict[str, Any]:
    """Return resources attached to this application environment prior to confirmation."""
    resources = ResourceTracking.query.filter(
        ResourceTracking.application_id == application.id,
        ResourceTracking.resource_status.notin_(("terminated", "deleted")),
    ).all()
    return {
        "application_id": application.id,
        "app_name": application.app_name,
        "environment_type": application.environment_type,
        "requires_typed_name": application.environment_type == "production",
        "resources": [
            {
                "resource_id": r.resource_id,
                "resource_type": r.resource_type,
                "region": r.region,
                "status": r.resource_status,
                "is_shared": r.is_shared,
            }
            for r in resources
        ],
    }


def destroy_environment(
    application: Application,
    user_id: int,
    confirm: bool = False,
    confirm_app_name: str | None = None,
) -> dict[str, Any]:
    """Terminate owned EC2 instances and delete unused SGs while preserving deployment history."""
    if not confirm:
        raise AWSProvisioningError(
            "CONFIRMATION_REQUIRED",
            "Explicit confirmation is required before destroying an environment.",
            400,
        )
    if application.environment_type == "production" and confirm_app_name != application.app_name:
        raise AWSProvisioningError(
            "PRODUCTION_CONFIRMATION_FAILED",
            f"Type the exact application name '{application.app_name}' to confirm production destruction.",
            400,
        )

    resources = ResourceTracking.query.filter(
        ResourceTracking.application_id == application.id,
        ResourceTracking.resource_status.notin_(("terminated", "deleted")),
    ).all()

    terminated_instances: list[str] = []
    deleted_sgs: list[str] = []
    skipped_sgs: list[str] = []

    # 1. Validate & terminate EC2 instances first
    for res in resources:
        if res.resource_type == "ec2_instance":
            validate_deployease_ownership(res.resource_id, application.id)
            control_ec2_instance(application, res.resource_id, res.region, "terminate")
            terminated_instances.append(res.resource_id)

    # 2. Delete unused platform-created Security Groups
    for res in resources:
        if res.resource_type == "security_group":
            deleted = delete_security_group_if_unused(application, res.resource_id, res.region)
            if deleted:
                deleted_sgs.append(res.resource_id)
            else:
                skipped_sgs.append(res.resource_id)

    # 3. Preserve deployment history; update application state & audit trail
    application.current_status = "Destroyed"
    application.active_deployment_id = None
    application.is_deleted = True

    log_activity(
        activity=(
            f"Destroyed environment for {application.app_name} "
            f"(EC2={terminated_instances}, SGs deleted={deleted_sgs}, SGs skipped={skipped_sgs})"
        ),
        activity_type="destroy",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    create_notification(
        user_id=user_id,
        title=f"Environment Destroyed: {application.app_name}",
        message=(
            f"Terminated {len(terminated_instances)} EC2 instance(s) and "
            f"deleted {len(deleted_sgs)} unused Security Group(s). Historical records preserved."
        ),
        notification_type="warning",
        application_id=application.id,
        commit=False,
    )
    db.session.commit()

    return {
        "application_id": application.id,
        "app_name": application.app_name,
        "terminated_instances": terminated_instances,
        "deleted_security_groups": deleted_sgs,
        "skipped_security_groups": skipped_sgs,
        "history_preserved": True,
    }


def execute_destruction_job(job: BackgroundJob) -> None:
    """Execute async destruction job if queued via worker."""
    app = db.session.get(Application, job.application_id)
    if not app:
        raise ValueError("Application not found for destruction job.")
    payload = job.payload_json or {}
    destroy_environment(
        app,
        user_id=payload.get("user_id", app.created_by),
        confirm=True,
        confirm_app_name=payload.get("confirm_app_name"),
    )
