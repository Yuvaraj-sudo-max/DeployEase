"""Safe application environment destruction service (Section 17 & SRS Module 19)."""

from __future__ import annotations

import logging
import shlex
from typing import Any

from ..extensions import db
from ..models import Application, AwsAccount, BackgroundJob, EbsVolume, ResourceTracking
from ..models.base import utcnow
from .audit_service import log_activity
from .aws_ec2_service import (
    AWSProvisioningError,
    control_ec2_instance,
    delete_security_group_if_unused,
    validate_deployease_ownership,
)
from .aws_iam_service import get_boto3_session_for_account
from .aws_ssm_service import run_shell_commands
from .notification_service import create_notification

logger = logging.getLogger(__name__)


def _stop_service_best_effort(application: Application, instance_id: str, region: str) -> None:
    """Attempt to stop the application service cleanly via SSM prior to terminating EC2."""
    app_slug = shlex.quote(application.app_name.lower())
    app_type = application.deployment_type
    if app_type in ("flask", "django"):
        cmd = f"systemctl stop deployease-{app_slug} || true"
    elif app_type == "nodejs":
        cmd = f"pm2 stop deployease-{app_slug} || true"
    else:
        unit = "apache2" if application.web_server == "apache" or app_type in ("php", "laravel", "wordpress") else "nginx"
        cmd = f"systemctl stop {unit} || true"

    try:
        aws_acct = (
            db.session.get(AwsAccount, application.aws_account_record_id)
            if application.aws_account_record_id
            else None
        )
        session = get_boto3_session_for_account(aws_acct, region=region)
        run_shell_commands(
            session=session,
            instance_id=instance_id,
            region=region,
            commands=["set -euo pipefail", cmd],
            timeout_seconds=30,
            wait_online_seconds=0,
        )
    except Exception as exc:
        logger.info("Best-effort service stop skipped before termination (%s): %s", instance_id, exc)


def preview_destruction(application: Application) -> dict[str, Any]:
    """Return EC2, SG, and EBS resources attached to this application prior to confirmation."""
    resources = ResourceTracking.query.filter(
        ResourceTracking.application_id == application.id,
        ResourceTracking.resource_status.notin_(("terminated", "deleted")),
    ).all()
    ebs_vols = EbsVolume.query.filter(
        EbsVolume.application_id == application.id,
        EbsVolume.status != "deleted",
    ).all()

    items = [
        {
            "resource_id": r.resource_id,
            "resource_type": r.resource_type,
            "region": r.region,
            "status": r.resource_status,
            "is_shared": r.is_shared,
        }
        for r in resources
    ]
    for vol in ebs_vols:
        items.append(
            {
                "resource_id": vol.volume_id or f"ebs-{vol.id}",
                "resource_type": "ebs_volume",
                "region": "attached",
                "status": f"{vol.status} (retention: {vol.retention_policy})",
                "is_shared": False,
            }
        )

    return {
        "application_id": application.id,
        "app_name": application.app_name,
        "environment_type": application.environment_type,
        "requires_typed_name": application.environment_type == "production",
        "resources": items,
    }


def destroy_environment(
    application: Application,
    user_id: int,
    confirm: bool = False,
    confirm_app_name: str | None = None,
) -> dict[str, Any]:
    """Stop services, terminate owned EC2 instances, honor EBS retention, and delete unused SGs."""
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
    retained_volumes: list[str] = []
    deleted_volumes: list[str] = []

    # 1. Verify ownership & control-plane guard, stop service, and terminate EC2 instances
    for res in resources:
        if res.resource_type == "ec2_instance":
            validate_deployease_ownership(res.resource_id, application.id)
            _stop_service_best_effort(application, res.resource_id, res.region)
            control_ec2_instance(application, res.resource_id, res.region, "terminate")
            terminated_instances.append(res.resource_id)

    # 2. Apply EBS volume retention policies
    ebs_vols = EbsVolume.query.filter(
        EbsVolume.application_id == application.id,
        EbsVolume.status != "deleted",
    ).all()
    for vol in ebs_vols:
        if vol.retention_policy == "retain":
            vol.status = "retained"
            retained_volumes.append(vol.volume_id or f"ebs-{vol.id}")
        else:
            vol.status = "deleted"
            vol.deleted_at = utcnow()
            deleted_volumes.append(vol.volume_id or f"ebs-{vol.id}")

    # 3. Delete unused platform-created Security Groups safely (never delete shared SGs)
    for res in resources:
        if res.resource_type == "security_group":
            deleted = delete_security_group_if_unused(application, res.resource_id, res.region)
            if deleted:
                deleted_sgs.append(res.resource_id)
            else:
                skipped_sgs.append(res.resource_id)

    # 4. Preserve deployment history, logs, and rollback records; update application state & audit trail
    application.current_status = "Destroyed"
    application.active_deployment_id = None
    application.is_deleted = True

    log_activity(
        activity=(
            f"Destroyed environment for {application.app_name} "
            f"(EC2={terminated_instances}, SGs deleted={deleted_sgs}, SGs skipped={skipped_sgs}, "
            f"EBS deleted={deleted_volumes}, EBS retained={retained_volumes})"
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
        "deleted_ebs_volumes": deleted_volumes,
        "retained_ebs_volumes": retained_volumes,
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
