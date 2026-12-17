"""One-click application and configuration rollback service (SRS Module 11 & Section 17)."""

from __future__ import annotations

import base64
import shlex

from flask import current_app

from ..extensions import db
from ..models import (
    Application,
    ApplicationArtifact,
    AwsAccount,
    BackgroundJob,
    Deployment,
    DeploymentTemplate,
    RollbackRecord,
)
from ..models.base import utcnow
from ..utils.crypto import redact_secrets
from .audit_service import log_activity
from .aws_iam_service import get_boto3_session_for_account
from .aws_s3_service import generate_presigned_download_url
from .aws_ssm_service import run_shell_commands
from .deployment_service import (
    ACTIVE_DEPLOYMENT_STATUSES,
    DeploymentEngineError,
    append_deployment_log,
    transition_deployment_status,
)
from .env_config_service import restore_env_from_snapshot
from .monitoring_service import run_single_health_check
from .notification_service import create_notification
from .remote_exec_service import execute_remote_commands as _raw_exec_commands

# Kept at module scope so tests or callers patching `rollback_service.execute_remote_commands` intercept cleanly
execute_remote_commands = _raw_exec_commands


def enqueue_rollback(
    application: Application, target_deployment_id: int, user_id: int
) -> RollbackRecord:
    """Validate target successful deployment and queue an async rollback job."""
    in_flight = Deployment.query.filter(
        Deployment.application_id == application.id,
        Deployment.deployment_status.in_(ACTIVE_DEPLOYMENT_STATUSES),
    ).first()
    if in_flight:
        raise DeploymentEngineError(
            "OPERATION_IN_PROGRESS",
            "Cannot start rollback while another deployment operation is active.",
            409,
        )

    target_dep = Deployment.query.filter_by(
        id=target_deployment_id, application_id=application.id
    ).first()
    if not target_dep or target_dep.deployment_status not in ("RUNNING", "ROLLED_BACK"):
        raise DeploymentEngineError(
            "INVALID_ROLLBACK_TARGET",
            "Rollback target must be a previous successful deployment of this application.",
            400,
        )

    prev_dep_id = application.active_deployment_id or target_dep.id
    record = RollbackRecord(
        application_id=application.id,
        previous_deployment_id=prev_dep_id,
        target_deployment_id=target_dep.id,
        requested_by=user_id,
        rollback_status="Rollback Pending",
    )
    db.session.add(record)
    db.session.flush()

    target_dep.deployment_status = "ROLLING_BACK"
    job = BackgroundJob(
        job_type="ROLLBACK",
        application_id=application.id,
        deployment_id=target_dep.id,
        payload_json={"rollback_record_id": record.id},
        status="QUEUED",
    )
    db.session.add(job)
    log_activity(
        activity=f"Requested rollback of {application.app_name} to deployment #{target_dep.id}",
        activity_type="rollback",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return record


def execute_rollback_job(job: BackgroundJob) -> None:
    """Execute rollback: restore ZIP/Git release, restore env snapshot, restart service, verify health."""
    record_id = (job.payload_json or {}).get("rollback_record_id")
    record = db.session.get(RollbackRecord, record_id)
    application = db.session.get(Application, job.application_id)
    target_dep = db.session.get(Deployment, job.deployment_id)
    if not record or not application or not target_dep:
        raise ValueError("Rollback metadata missing.")

    record.rollback_status = "Rolling Back"
    db.session.commit()

    secrets_to_redact: list[str] = []
    try:
        # 1. Restore env vars from target deployment's encrypted snapshot
        restored_env = restore_env_from_snapshot(
            application.id, target_dep.id, record.requested_by
        )
        secrets_to_redact.extend(restored_env.values())
        env_lines = [f"{k}={shlex.quote(v)}" for k, v in restored_env.items()]
        env_b64 = base64.b64encode(("\n".join(env_lines) + "\n").encode("utf-8")).decode("ascii")

        app_slug = application.app_name.lower()
        template = db.session.get(DeploymentTemplate, target_dep.template_id)
        service_cmd = _service_restart_cmd(
            template.application_type, app_slug, web_server=application.web_server or "nginx"
        )

        # Resolve target instance (current active instance or target_dep's instance)
        active_dep = (
            db.session.get(Deployment, application.active_deployment_id)
            if application.active_deployment_id
            else target_dep
        )
        instance_id = (active_dep.instance_id if active_dep else None) or target_dep.instance_id
        public_ip = (active_dep.public_ip if active_dep else None) or target_dep.public_ip
        if not instance_id:
            raise DeploymentEngineError("NO_INSTANCE", "No EC2 instance available for rollback.")

        acct_id = target_dep.aws_account_record_id or application.aws_account_record_id
        aws_acct = db.session.get(AwsAccount, acct_id) if acct_id else None

        # Support S3 ZIP fallback restoration if local release dir was evicted
        artifact = ApplicationArtifact.query.filter_by(deployment_id=target_dep.id).first()
        s3_restore_clause = "echo 'Target release directory missing' >&2; exit 1;"
        if artifact and artifact.s3_bucket and artifact.s3_key:
            session = get_boto3_session_for_account(aws_acct, region=target_dep.region)
            expires = int(current_app.config.get("PRESIGNED_URL_EXPIRY_SECONDS", 900))
            presigned = generate_presigned_download_url(
                session, artifact.s3_bucket, artifact.s3_key, region=target_dep.region, expires_in=expires
            )
            secrets_to_redact.append(presigned)
            s3_restore_clause = (
                f"SOURCE_TYPE=zip_upload ARTIFACT_URL={shlex.quote(presigned)} "
                f"APP_SLUG={shlex.quote(app_slug)} DEPLOYMENT_ID={shlex.quote(str(target_dep.id))} "
                "bash /opt/deployease/runtime/bootstrap/configure_application.sh;"
            )

        commit_checkout = (
            f"git -C /opt/deployease/apps/{shlex.quote(app_slug)}/releases/{target_dep.id} checkout {shlex.quote(target_dep.commit_id)}"
            if target_dep.commit_id
            else "true"
        )

        commands = [
            "set -euo pipefail",
            f"mkdir -p /opt/deployease/apps/{shlex.quote(app_slug)}/shared",
            f"echo {shlex.quote(env_b64)} | base64 -d > /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
            f"chmod 600 /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
            (
                f"if [ -d /opt/deployease/apps/{shlex.quote(app_slug)}/releases/{target_dep.id} ]; then "
                f"ln -sfn /opt/deployease/apps/{shlex.quote(app_slug)}/releases/{target_dep.id} /opt/deployease/apps/{shlex.quote(app_slug)}/current; "
                f"{commit_checkout}; "
                f"else {s3_restore_clause} fi"
            ),
            service_cmd,
        ]

        if aws_acct and execute_remote_commands is _raw_exec_commands:
            session = get_boto3_session_for_account(aws_acct, region=target_dep.region)
            res = run_shell_commands(session, instance_id, target_dep.region, commands)
        else:
            res = execute_remote_commands(instance_id, target_dep.region, commands)

        if res.get("status") != "Success" or res.get("exit_code") != 0:
            raise DeploymentEngineError(
                "ROLLBACK_EXEC_FAILED",
                f"Remote rollback failed: {redact_secrets(res.get('stderr') or res.get('status') or '', extra_secrets=secrets_to_redact)}",
            )

        # 2. Verify HTTP health after restoration
        probe = run_single_health_check(
            application,
            target_dep,
            target_url=f"http://{public_ip}{application.health_check_path or '/'}",
        )
        if probe.health_status != "Healthy":
            raise DeploymentEngineError(
                "ROLLBACK_UNHEALTHY",
                f"Application failed health verification after rollback ({probe.error_detail or probe.response_status}).",
            )

        record.rollback_status = "Rollback Successful"
        record.completed_at = utcnow()
        application.current_status = "Running"
        application.active_deployment_id = target_dep.id
        transition_deployment_status(
            target_dep, "ROLLED_BACK", f"Rolled back successfully via record #{record.id}."
        )
        append_deployment_log(
            target_dep.id,
            f"Rollback #{record.id} completed and passed health check.",
            "SUCCESS",
            "ROLLBACK",
            extra_secrets=secrets_to_redact,
        )
        create_notification(
            user_id=record.requested_by,
            title=f"Rollback Successful: {application.app_name}",
            message=f"Application restored to deployment #{target_dep.id}.",
            notification_type="success",
            application_id=application.id,
            deployment_id=target_dep.id,
        )
    except Exception as exc:
        safe_err = redact_secrets(str(exc), extra_secrets=secrets_to_redact)
        record.rollback_status = "Rollback Failed"
        record.error_message = safe_err
        record.completed_at = utcnow()
        transition_deployment_status(target_dep, "FAILED", f"Rollback failed: {safe_err[:450]}")
        create_notification(
            user_id=record.requested_by,
            title=f"Rollback Failed: {application.app_name}",
            message=f"Rollback to deployment #{target_dep.id} failed: {safe_err[:300]}",
            notification_type="error",
            application_id=application.id,
            deployment_id=target_dep.id,
        )
        raise


def _service_restart_cmd(app_type: str, app_slug: str, web_server: str = "nginx") -> str:
    """Return service restart command supporting all 7 DeployEase application stacks."""
    quoted = shlex.quote(app_slug)
    if app_type in ("flask", "django"):
        return f"systemctl restart deployease-{quoted} && systemctl restart nginx"
    if app_type == "nodejs":
        return f"pm2 restart deployease-{quoted} && systemctl restart nginx"
    unit = "apache2" if web_server == "apache" or app_type in ("php", "laravel", "wordpress") else "nginx"
    return f"systemctl restart {unit}"
