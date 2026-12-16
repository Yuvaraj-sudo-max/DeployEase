"""Automated deployment engine, history, comparison, and log writer (SRS Modules 8, 10, 12)."""

from __future__ import annotations

import base64
import shlex
from pathlib import Path
from typing import Any

from ..extensions import db
from ..models import (
    Application,
    BackgroundJob,
    Deployment,
    DeploymentEnvSnapshot,
    DeploymentEvent,
    DeploymentLog,
    DeploymentTemplate,
)
from ..models.base import utcnow
from ..utils.crypto import mask_secret, redact_secrets
from .audit_service import log_activity
from .aws_ec2_service import (
    create_security_group,
    get_instance_live_status,
    launch_ec2_instance,
    resolve_ubuntu_ami,
)
from .env_config_service import get_decrypted_env_map, snapshot_env_for_deployment
from .github_service import (
    GitHubIntegrationError,
    get_branch_commit,
    get_decrypted_repo_token,
)
from .monitoring_service import run_single_health_check
from .notification_service import create_notification
from .remote_exec_service import execute_remote_commands
from .validation_service import run_pre_deployment_validation

ACTIVE_DEPLOYMENT_STATUSES = (
    "PENDING",
    "VALIDATING",
    "PROVISIONING",
    "INSTALLING",
    "DEPLOYING",
    "HEALTH_CHECKING",
    "ROLLING_BACK",
)


class DeploymentEngineError(Exception):
    """Domain error for deployment queuing and execution."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def append_deployment_log(
    deployment_id: int,
    message: str,
    level: str = "INFO",
    stage: str = "GENERAL",
    extra_secrets: list[str] | None = None,
) -> None:
    """Persist a secret-redacted deployment log entry."""
    safe_message = redact_secrets(message, extra_secrets=extra_secrets)
    db.session.add(
        DeploymentLog(
            deployment_id=deployment_id,
            stage=stage[:64],
            log_level=level,
            log_content=safe_message,
        )
    )
    db.session.commit()


def transition_deployment_status(
    deployment: Deployment, new_status: str, message: str
) -> None:
    """Record deployment state transition and timeline event."""
    old_status = deployment.deployment_status
    deployment.deployment_status = new_status
    db.session.add(
        DeploymentEvent(
            deployment_id=deployment.id,
            from_status=old_status,
            to_status=new_status,
            message=message[:500],
        )
    )
    db.session.commit()


def enqueue_deployment(
    application: Application,
    user_id: int,
    region: str = "us-east-1",
    instance_type: str = "t3.micro",
    storage_gb: int = 20,
    branch: str | None = None,
    ami_id: str | None = None,
    ssh_fallback: bool = False,
    idempotency_key: str | None = None,
    redeploy: bool = False,
) -> Deployment:
    """Validate duplicate locks and enqueue an asynchronous deployment job."""
    if idempotency_key:
        existing_job = BackgroundJob.query.filter_by(idempotency_key=idempotency_key).first()
        if existing_job and existing_job.deployment_id:
            existing_dep = db.session.get(Deployment, existing_job.deployment_id)
            if existing_dep:
                return existing_dep

    in_flight = Deployment.query.filter(
        Deployment.application_id == application.id,
        Deployment.deployment_status.in_(ACTIVE_DEPLOYMENT_STATUSES),
    ).first()
    if in_flight:
        raise DeploymentEngineError(
            "DEPLOYMENT_IN_PROGRESS",
            f"Deployment #{in_flight.id} is already in progress ({in_flight.deployment_status}).",
            409,
        )

    template = db.session.get(DeploymentTemplate, application.template_id)
    if not template or template.status != "enabled":
        raise DeploymentEngineError(
            "TEMPLATE_DISABLED",
            "Assigned deployment template is disabled or missing.",
            400,
        )

    target_branch = (branch or application.branch_name).strip()
    deployment = Deployment(
        application_id=application.id,
        template_id=template.id,
        template_version=template.version,
        region=region,
        instance_type=instance_type,
        storage_gb=storage_gb,
        ami_id=ami_id,
        repository_branch=target_branch,
        deployment_status="PENDING",
        deployed_by=user_id,
        deployed_at=utcnow(),
    )
    db.session.add(deployment)
    db.session.flush()

    application.current_status = "Deploying"
    db.session.add(
        DeploymentEvent(
            deployment_id=deployment.id,
            from_status=None,
            to_status="PENDING",
            message="Deployment queued for background execution.",
        )
    )

    job = BackgroundJob(
        job_type="REDEPLOY" if redeploy else "DEPLOY",
        application_id=application.id,
        deployment_id=deployment.id,
        payload_json={
            "ssh_fallback": ssh_fallback,
            "redeploy": redeploy,
            "ami_id": ami_id,
        },
        status="QUEUED",
        idempotency_key=idempotency_key,
    )
    db.session.add(job)

    log_activity(
        activity=f"Queued deployment #{deployment.id} for {application.app_name}",
        activity_type="deploy",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    create_notification(
        user_id=user_id,
        title=f"Deployment Started: {application.app_name}",
        message=f"Deployment #{deployment.id} on branch '{target_branch}' has been queued.",
        notification_type="info",
        application_id=application.id,
        deployment_id=deployment.id,
        commit=False,
    )
    db.session.commit()
    return deployment


def _read_template_scripts(template: DeploymentTemplate) -> tuple[str, str]:
    """Load common.sh and the template's deploy.sh from repository root."""
    repo_root = Path(__file__).resolve().parents[3]
    common_script = (repo_root / "deployment" / "scripts" / "common.sh").read_text(encoding="utf-8")
    template_script = (repo_root / template.script_path).read_text(encoding="utf-8")
    return common_script, template_script


def _build_remote_deploy_commands(
    application: Application,
    deployment: Deployment,
    template: DeploymentTemplate,
    env_map: dict[str, str],
    repo_token: str | None,
) -> list[str]:
    """Build safe remote shell commands transferring scripts, .env, and executing template."""
    common_sh, deploy_sh = _read_template_scripts(template)
    common_b64 = base64.b64encode(common_sh.encode("utf-8")).decode("ascii")
    deploy_b64 = base64.b64encode(deploy_sh.encode("utf-8")).decode("ascii")

    env_lines = [f"{k}={shlex.quote(v)}" for k, v in env_map.items()]
    env_b64 = base64.b64encode(("\n".join(env_lines) + "\n").encode("utf-8")).decode("ascii")

    app_slug = application.app_name.lower()
    port = application.application_port or template.default_port
    entry_point = application.entry_point or ""

    auth_header = ""
    if repo_token:
        basic = base64.b64encode(f"x-access-token:{repo_token}".encode("utf-8")).decode("ascii")
        auth_header = f"Authorization: Basic {basic}"

    return [
        "set -euo pipefail",
        "mkdir -p /opt/deployease/runtime/scripts /opt/deployease/runtime/templates",
        f"echo {shlex.quote(common_b64)} | base64 -d > /opt/deployease/runtime/scripts/common.sh",
        f"mkdir -p /opt/deployease/runtime/templates/{shlex.quote(template.application_type)}",
        f"echo {shlex.quote(deploy_b64)} | base64 -d > /opt/deployease/runtime/templates/{shlex.quote(template.application_type)}/deploy.sh",
        f"chmod +x /opt/deployease/runtime/scripts/common.sh /opt/deployease/runtime/templates/{shlex.quote(template.application_type)}/deploy.sh",
        f"mkdir -p /opt/deployease/apps/{shlex.quote(app_slug)}/shared",
        f"echo {shlex.quote(env_b64)} | base64 -d > /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
        f"chmod 600 /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
        (
            f"APP_SLUG={shlex.quote(app_slug)} "
            f"DEPLOYMENT_ID={shlex.quote(str(deployment.id))} "
            f"REPO_URL={shlex.quote(application.repository_url)} "
            f"BRANCH_NAME={shlex.quote(deployment.repository_branch)} "
            f"APP_PORT={shlex.quote(str(port))} "
            f"ENTRY_POINT={shlex.quote(entry_point)} "
            f"GITHUB_AUTH_HEADER={shlex.quote(auth_header)} "
            f"bash /opt/deployease/runtime/templates/{shlex.quote(template.application_type)}/deploy.sh"
        ),
    ]


def execute_deployment_job(job: BackgroundJob) -> None:
    """Execute full asynchronous deployment lifecycle inside worker.py."""
    deployment = db.session.get(Deployment, job.deployment_id)
    application = db.session.get(Application, job.application_id)
    if not deployment or not application:
        raise ValueError("Deployment or Application record missing.")

    template = db.session.get(DeploymentTemplate, deployment.template_id)
    repo_token = get_decrypted_repo_token(application)
    env_map = get_decrypted_env_map(application.id)
    secrets_to_redact = ([repo_token] if repo_token else []) + list(env_map.values())

    try:
        # Step 1: Pre-Deployment Validation
        transition_deployment_status(deployment, "VALIDATING", "Running pre-deployment validation checks.")
        validation = run_pre_deployment_validation(
            application,
            region=deployment.region,
            instance_type=deployment.instance_type,
            storage_gb=deployment.storage_gb,
            branch_override=deployment.repository_branch,
        )
        append_deployment_log(
            deployment.id,
            f"Pre-deployment validation result: {validation['overall_status']}",
            level="INFO" if validation["can_deploy"] else "ERROR",
            stage="VALIDATION",
        )
        if not validation["can_deploy"]:
            failed_msgs = "; ".join(
                c["message"] for c in validation["checks"] if c["status"] == "FAILED"
            )
            raise DeploymentEngineError("VALIDATION_FAILED", failed_msgs)

        # Capture Git commit metadata & environment snapshot
        try:
            commit_info = get_branch_commit(
                application.repository_url, deployment.repository_branch, repo_token
            )
            deployment.commit_id = commit_info["sha"]
            deployment.commit_message = commit_info["message"]
        except GitHubIntegrationError as exc:
            append_deployment_log(deployment.id, f"Commit lookup warning: {exc.message}", "WARNING", "GITHUB")
        snapshot_env_for_deployment(application.id, deployment.id)

        # Step 2: Provision or reuse EC2 Infrastructure
        transition_deployment_status(deployment, "PROVISIONING", "Provisioning AWS EC2 infrastructure.")
        reuse_existing = bool((job.payload_json or {}).get("redeploy")) and application.active_deployment_id
        prev_dep = db.session.get(Deployment, application.active_deployment_id) if reuse_existing else None

        if prev_dep and prev_dep.instance_id:
            live = get_instance_live_status(prev_dep.instance_id, deployment.region)
            if live.get("state") in ("running", "stopped"):
                deployment.instance_id = prev_dep.instance_id
                deployment.security_group_id = prev_dep.security_group_id
                deployment.public_ip = live.get("public_ip")
                append_deployment_log(
                    deployment.id,
                    f"Reusing existing EC2 instance {deployment.instance_id} (state={live.get('state')}).",
                    "INFO",
                    "PROVISIONING",
                )

        if not deployment.instance_id:
            ami_id = resolve_ubuntu_ami(deployment.region, deployment.ami_id)
            deployment.ami_id = ami_id
            sg_id = create_security_group(
                application, deployment.region, deployment.deployed_by, deployment.id
            )
            deployment.security_group_id = sg_id
            launch = launch_ec2_instance(
                application, deployment, deployment.deployed_by, sg_id, ami_id
            )
            deployment.instance_id = launch["instance_id"]
            deployment.public_ip = launch["public_ip"]
            append_deployment_log(
                deployment.id,
                f"Provisioned EC2 {deployment.instance_id} ({deployment.public_ip}) with SG {sg_id}.",
                "SUCCESS",
                "PROVISIONING",
            )

        db.session.commit()

        # Step 3 & 4: Remote Installation & Deployment
        transition_deployment_status(deployment, "INSTALLING", "Installing software stack and dependencies.")
        commands = _build_remote_deploy_commands(
            application, deployment, template, env_map, repo_token
        )
        transition_deployment_status(deployment, "DEPLOYING", "Deploying source code and starting service.")
        exec_result = execute_remote_commands(
            deployment.instance_id, deployment.region, commands
        )
        if exec_result.get("stdout"):
            append_deployment_log(
                deployment.id,
                exec_result["stdout"],
                "INFO",
                "DEPLOYING",
                extra_secrets=secrets_to_redact,
            )
        if exec_result.get("stderr"):
            append_deployment_log(
                deployment.id,
                exec_result["stderr"],
                "WARNING" if exec_result["exit_code"] == 0 else "ERROR",
                "DEPLOYING",
                extra_secrets=secrets_to_redact,
            )
        if exec_result.get("status") != "Success" or exec_result.get("exit_code") != 0:
            raise DeploymentEngineError(
                "REMOTE_DEPLOY_FAILED",
                f"Remote deployment script failed with status {exec_result.get('status')} (exit={exec_result.get('exit_code')}).",
            )

        # Step 5: HTTP Health Check (NEVER report RUNNING before health check passes)
        transition_deployment_status(deployment, "HEALTH_CHECKING", "Verifying application HTTP availability.")
        app_url = f"http://{deployment.public_ip}{application.health_check_path or '/'}"
        deployment.application_url = f"http://{deployment.public_ip}/"
        db.session.commit()

        probe = run_single_health_check(application, deployment, target_url=app_url)
        if probe.health_status != "Healthy":
            raise DeploymentEngineError(
                "HEALTH_CHECK_FAILED",
                f"Application health probe failed: {probe.error_detail or probe.response_status}",
            )

        # Step 6: Mark RUNNING
        completed = utcnow()
        deployment.completed_at = completed
        deployment.deployment_duration = int((completed - deployment.deployed_at).total_seconds())
        application.current_status = "Running"
        application.active_deployment_id = deployment.id
        transition_deployment_status(deployment, "RUNNING", f"Application running at {deployment.application_url}")
        append_deployment_log(
            deployment.id,
            f"Deployment succeeded in {deployment.deployment_duration}s at {deployment.application_url}",
            "SUCCESS",
            "COMPLETE",
        )
        create_notification(
            user_id=deployment.deployed_by,
            title=f"Deployment Successful: {application.app_name}",
            message=f"Deployment #{deployment.id} is live at {deployment.application_url}.",
            notification_type="success",
            application_id=application.id,
            deployment_id=deployment.id,
        )

    except Exception as exc:
        completed = utcnow()
        deployment.completed_at = completed
        deployment.deployment_duration = int((completed - deployment.deployed_at).total_seconds())
        deployment.error_summary = redact_secrets(str(exc), extra_secrets=secrets_to_redact)
        application.current_status = "Failed"
        transition_deployment_status(deployment, "FAILED", deployment.error_summary[:500])
        append_deployment_log(
            deployment.id,
            f"Deployment failed: {deployment.error_summary}",
            "ERROR",
            "FAILURE",
            extra_secrets=secrets_to_redact,
        )
        create_notification(
            user_id=deployment.deployed_by,
            title=f"Deployment Failed: {application.app_name}",
            message=f"Deployment #{deployment.id} failed: {deployment.error_summary[:300]}",
            notification_type="error",
            application_id=application.id,
            deployment_id=deployment.id,
        )
        raise


def compare_deployments(left: Deployment, right: Deployment) -> dict[str, Any]:
    """Compare metadata and masked environment snapshots between two deployments of the same app."""
    if left.application_id != right.application_id:
        raise DeploymentEngineError(
            "INVALID_COMPARISON",
            "Both deployments must belong to the same application.",
            400,
        )

    left_snaps = {
        s.variable_name: s
        for s in DeploymentEnvSnapshot.query.filter_by(deployment_id=left.id).all()
    }
    right_snaps = {
        s.variable_name: s
        for s in DeploymentEnvSnapshot.query.filter_by(deployment_id=right.id).all()
    }
    all_keys = sorted(set(left_snaps.keys()) | set(right_snaps.keys()))
    config_changes = []
    for key in all_keys:
        l_var = left_snaps.get(key)
        r_var = right_snaps.get(key)
        if not l_var:
            status = "added"
        elif not r_var:
            status = "removed"
        elif l_var.encrypted_value != r_var.encrypted_value:
            status = "modified"
        else:
            status = "unchanged"
        config_changes.append(
            {
                "variable_name": key,
                "change_type": status,
                "left_present": l_var is not None,
                "right_present": r_var is not None,
                "masked_preview": mask_secret(),
            }
        )

    return {
        "left": {
            "id": left.id,
            "branch": left.repository_branch,
            "commit_id": left.commit_id,
            "template_version": left.template_version,
            "instance_type": left.instance_type,
            "status": left.deployment_status,
            "deployed_at": left.deployed_at.isoformat() if left.deployed_at else None,
        },
        "right": {
            "id": right.id,
            "branch": right.repository_branch,
            "commit_id": right.commit_id,
            "template_version": right.template_version,
            "instance_type": right.instance_type,
            "status": right.deployment_status,
            "deployed_at": right.deployed_at.isoformat() if right.deployed_at else None,
        },
        "config_changes": config_changes,
    }
