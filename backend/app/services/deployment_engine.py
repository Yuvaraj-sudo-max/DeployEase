"""Automated One-Click AWS Application Deployment Engine (Sections 10 & 22)."""

from __future__ import annotations

import base64
import shlex
from decimal import Decimal
from pathlib import Path
from typing import Any

from flask import current_app

from ..extensions import db
from ..models import (
    Application,
    ApplicationArtifact,
    AwsAccount,
    BackgroundJob,
    CostEstimate,
    Deployment,
    DeploymentConfiguration,
    DeploymentEvent,
    DeploymentLog,
    DeploymentTemplate,
    Ec2Instance,
)
from ..models.base import utcnow
from ..utils.crypto import redact_secrets
from . import deployment_service
from .aws_ec2_service import AWSProvisioningError, get_instance_live_status
from .aws_iam_service import (
    get_boto3_session_for_account,
    resolve_artifact_bucket_for_account,
    verify_aws_account_connection,
)
from .aws_provisioning_service import provision_deployment_infrastructure, sync_ec2_record_action
from .aws_s3_service import AwsS3Error, generate_presigned_download_url, upload_artifact_bytes
from .aws_ssm_service import AwsSsmError, run_shell_commands
from .env_config_service import get_decrypted_env_map, snapshot_env_for_deployment
from .github_service import GitHubIntegrationError, get_decrypted_repo_token
from .infra_catalog_service import evaluate_infrastructure_selection
from .monitoring_service import run_single_health_check
from .notification_service import create_notification
from .remote_exec_service import execute_remote_commands as _raw_remote_exec
from .validation_service import run_pre_deployment_validation

# Deterministic progress percentages derived directly from deployment lifecycle stages
STAGE_PROGRESS_MAP: dict[str, int] = {
    "PENDING": 0,
    "VALIDATING": 10,
    "AUTHORIZING": 18,
    "UPLOADING": 25,
    "PROVISIONING": 38,
    "INITIALIZING": 50,
    "INSTALLING": 62,
    "TRANSFERRING": 74,
    "CONFIGURING": 84,
    "STARTING": 90,
    "DEPLOYING": 78,  # Legacy alias preserved for backwards compatibility
    "HEALTH_CHECKING": 95,
    "RUNNING": 100,
    "ROLLING_BACK": 50,
    "ROLLED_BACK": 100,
}

ACTIVE_PIPELINE_STATUSES: tuple[str, ...] = (
    "PENDING",
    "VALIDATING",
    "AUTHORIZING",
    "UPLOADING",
    "PROVISIONING",
    "INITIALIZING",
    "INSTALLING",
    "TRANSFERRING",
    "CONFIGURING",
    "STARTING",
    "DEPLOYING",
    "HEALTH_CHECKING",
    "ROLLING_BACK",
)

BOOTSTRAP_SCRIPT_NAMES: tuple[str, ...] = (
    "ubuntu_24_setup.sh",
    "install_apache.sh",
    "install_nginx.sh",
    "install_python.sh",
    "install_nodejs.sh",
    "install_php.sh",
    "install_composer.sh",
    "configure_systemd.sh",
    "configure_application.sh",
    "health_check.sh",
)


class DeploymentEngineError(Exception):
    """Domain error raised during deployment validation, provisioning, or execution."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class DeploymentCancelledError(Exception):
    """Control-flow signal raised when user cancels deployment cleanly between stages."""


def derive_progress_pct(status: str, fallback: int = 0) -> int:
    """Return deterministic progress percentage for a deployment state."""
    return STAGE_PROGRESS_MAP.get(status, fallback)


def append_deployment_log(
    deployment_id: int,
    message: str,
    level: str = "INFO",
    stage: str = "GENERAL",
    extra_secrets: list[str] | None = None,
) -> None:
    """Persist a secret-redacted operational log entry."""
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


def transition_deployment_stage(
    deployment: Deployment,
    new_status: str,
    message: str,
    extra_secrets: list[str] | None = None,
) -> None:
    """Record state transition, derived progress_pct, DeploymentEvent, and INFO log."""
    old_status = deployment.deployment_status
    safe_message = redact_secrets(message, extra_secrets=extra_secrets)
    deployment.deployment_status = new_status
    if new_status in STAGE_PROGRESS_MAP:
        deployment.progress_pct = STAGE_PROGRESS_MAP[new_status]
    db.session.add(
        DeploymentEvent(
            deployment_id=deployment.id,
            from_status=old_status,
            to_status=new_status,
            message=safe_message[:500],
        )
    )
    db.session.commit()


def _abort_if_cancelled(deployment: Deployment) -> None:
    """Stop execution cleanly if deployment was marked CANCELLED by user."""
    db.session.refresh(deployment)
    if deployment.deployment_status == "CANCELLED":
        raise DeploymentCancelledError("Deployment was cancelled by user.")


def _load_bootstrap_and_template_scripts(template: DeploymentTemplate) -> dict[str, Any]:
    """Read bootstrap scripts and stack template deploy script from disk."""
    repo_root = Path(__file__).resolve().parents[3]
    bootstrap_dir = repo_root / "deployment" / "bootstrap"
    bootstrap_scripts: dict[str, str] = {}
    for name in BOOTSTRAP_SCRIPT_NAMES:
        script_file = bootstrap_dir / name
        if not script_file.exists():
            raise DeploymentEngineError(
                "MISSING_BOOTSTRAP_SCRIPT",
                f"Required OS bootstrap script missing: deployment/bootstrap/{name}",
                500,
            )
        bootstrap_scripts[name] = script_file.read_text(encoding="utf-8")

    template_file = repo_root / template.script_path
    if not template_file.exists():
        raise DeploymentEngineError(
            "MISSING_TEMPLATE_SCRIPT",
            f"Deployment template script missing: {template.script_path}",
            500,
        )
    template_script = template_file.read_text(encoding="utf-8")

    common_file = repo_root / "deployment" / "scripts" / "common.sh"
    common_script = common_file.read_text(encoding="utf-8") if common_file.exists() else ""

    return {
        "bootstrap": bootstrap_scripts,
        "template_script": template_script,
        "common_script": common_script,
    }


def _build_remote_execution_commands(
    application: Application,
    deployment: Deployment,
    template: DeploymentTemplate,
    env_map: dict[str, str],
    web_server: str,
    repo_token: str | None = None,
    artifact_url: str | None = None,
    artifact_sha256: str | None = None,
) -> list[str]:
    """Build hardened remote commands transferring bootstrap/template scripts, .env, and executing stack setup."""
    scripts = _load_bootstrap_and_template_scripts(template)

    app_slug = application.app_name.lower()
    port = application.application_port or template.default_port
    entry_point = application.entry_point or ""
    source_type = application.source_type or ("zip_upload" if artifact_url else "github")

    env_lines = [f"{k}={shlex.quote(v)}" for k, v in env_map.items()]
    env_b64 = base64.b64encode(("\n".join(env_lines) + "\n").encode("utf-8")).decode("ascii")
    deploy_b64 = base64.b64encode(scripts["template_script"].encode("utf-8")).decode("ascii")

    cmds: list[str] = [
        "set -euo pipefail",
        "mkdir -p /opt/deployease/runtime/bootstrap /opt/deployease/runtime/scripts /opt/deployease/runtime/templates",
    ]

    for script_name, content in scripts["bootstrap"].items():
        b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
        target = f"/opt/deployease/runtime/bootstrap/{script_name}"
        cmds.append(f"echo {shlex.quote(b64)} | base64 -d > {shlex.quote(target)}")
        cmds.append(f"chmod +x {shlex.quote(target)}")

    if scripts["common_script"]:
        common_b64 = base64.b64encode(scripts["common_script"].encode("utf-8")).decode("ascii")
        cmds.append(f"echo {shlex.quote(common_b64)} | base64 -d > /opt/deployease/runtime/scripts/common.sh")
        cmds.append("chmod +x /opt/deployease/runtime/scripts/common.sh")

    stack_dir = f"/opt/deployease/runtime/templates/{template.application_type}"
    stack_deploy = f"{stack_dir}/deploy.sh"
    cmds.extend(
        [
            f"mkdir -p {shlex.quote(stack_dir)}",
            f"echo {shlex.quote(deploy_b64)} | base64 -d > {shlex.quote(stack_deploy)}",
            f"chmod +x {shlex.quote(stack_deploy)}",
            f"mkdir -p /opt/deployease/apps/{shlex.quote(app_slug)}/shared",
            f"echo {shlex.quote(env_b64)} | base64 -d > /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
            f"chmod 600 /opt/deployease/apps/{shlex.quote(app_slug)}/shared/.env",
        ]
    )

    auth_header = ""
    if repo_token:
        basic = base64.b64encode(f"x-access-token:{repo_token}".encode("utf-8")).decode("ascii")
        auth_header = f"Authorization: Basic {basic}"

    env_prefix = [
        f"BOOTSTRAP_DIR={shlex.quote('/opt/deployease/runtime/bootstrap')}",
        f"APP_SLUG={shlex.quote(app_slug)}",
        f"DEPLOYMENT_ID={shlex.quote(str(deployment.id))}",
        f"SOURCE_TYPE={shlex.quote(source_type)}",
        f"WEB_SERVER={shlex.quote(web_server or 'nginx')}",
        f"APP_PORT={shlex.quote(str(port))}",
        f"ENTRY_POINT={shlex.quote(entry_point)}",
    ]
    if source_type == "zip_upload" and artifact_url:
        env_prefix.append(f"ARTIFACT_URL={shlex.quote(artifact_url)}")
        if artifact_sha256:
            env_prefix.append(f"ARTIFACT_SHA256={shlex.quote(artifact_sha256)}")
    else:
        env_prefix.extend(
            [
                f"REPO_URL={shlex.quote(application.repository_url or '')}",
                f"BRANCH_NAME={shlex.quote(deployment.repository_branch or application.branch_name or 'main')}",
                f"GITHUB_AUTH_HEADER={shlex.quote(auth_header)}",
            ]
        )

    cmds.append(f"{' '.join(env_prefix)} bash {shlex.quote(stack_deploy)}")
    return cmds


def _ensure_deployment_configuration(
    application: Application,
    deployment: Deployment,
    aws_acct: AwsAccount | None,
) -> DeploymentConfiguration:
    """Return existing DeploymentConfiguration for this deployment or create a validated default."""
    cfg = DeploymentConfiguration.query.filter_by(deployment_id=deployment.id).first()
    if cfg:
        return cfg

    evaluation = evaluate_infrastructure_selection(
        region=deployment.region,
        instance_type=deployment.instance_type,
        resource_profile="development",
        ebs_size_gb=deployment.storage_gb,
        http_enabled=True,
        https_enabled=False,
        ssh_enabled=False,
    )
    spec = evaluation.get("instance_spec") or {"vcpu": 2, "ram_gib": 1.0}
    cfg = DeploymentConfiguration(
        application_id=application.id,
        deployment_id=deployment.id,
        aws_account_record_id=aws_acct.id if aws_acct else None,
        region=deployment.region,
        os_name="Ubuntu 24.04 LTS",
        ami_id=deployment.ami_id,
        resource_profile="development",
        instance_type=deployment.instance_type,
        vcpu=spec.get("vcpu", 2),
        ram_gib=spec.get("ram_gib", 1.0),
        ebs_size_gb=deployment.storage_gb,
        ebs_volume_type="gp3",
        ebs_encrypted=True,
        ebs_delete_on_termination=True,
        http_enabled=True,
        https_enabled=False,
        ssh_enabled=False,
        public_deployment=True,
        web_server=application.web_server or "nginx",
    )
    db.session.add(cfg)
    db.session.flush()

    existing_cost = CostEstimate.query.filter_by(deployment_id=deployment.id).first()
    if not existing_cost:
        cost_data = evaluation["cost_estimate"]
        db.session.add(
            CostEstimate(
                application_id=application.id,
                deployment_id=deployment.id,
                region=deployment.region,
                instance_type=deployment.instance_type,
                ec2_hourly_usd=Decimal(str(cost_data["ec2_hourly_usd"])),
                ebs_hourly_usd=Decimal(str(cost_data["ebs_hourly_usd"])),
                total_hourly_usd=Decimal(str(cost_data["total_hourly_usd"])),
                estimated_daily_usd=Decimal(str(cost_data["estimated_daily_usd"])),
                estimated_monthly_usd=Decimal(str(cost_data["estimated_monthly_usd"])),
            )
        )
    db.session.commit()
    return cfg


def _validate_zip_deployment(
    application: Application,
    deployment: Deployment,
    template: DeploymentTemplate,
) -> ApplicationArtifact:
    """Validate uploaded ZIP artifact metadata, ownership, and stack compatibility."""
    artifact = (
        ApplicationArtifact.query.filter_by(deployment_id=deployment.id).first()
        or ApplicationArtifact.query.filter_by(application_id=application.id)
        .order_by(ApplicationArtifact.id.desc())
        .first()
    )
    if not artifact:
        raise DeploymentEngineError(
            "ARTIFACT_MISSING",
            "No validated ZIP artifact is associated with this deployment.",
            422,
        )
    if artifact.uploaded_by != application.created_by and artifact.uploaded_by != deployment.deployed_by:
        raise DeploymentEngineError("ARTIFACT_UNAUTHORIZED", "Artifact ownership check failed.", 403)
    if not artifact.s3_bucket or not artifact.s3_key:
        raise DeploymentEngineError("ARTIFACT_S3_MISSING", "Artifact S3 storage reference is missing.", 422)
    if artifact.scan_status == "infected":
        raise DeploymentEngineError("MALWARE_DETECTED", "Uploaded artifact failed security scan.", 400)

    if template.application_type == "flask" and not application.entry_point:
        append_deployment_log(
            deployment.id,
            "No explicit Flask entry_point configured; verify WSGI target (e.g. app:app) matches source.",
            "WARNING",
            "VALIDATION",
        )
    return artifact


def _execute_remote_step(
    session: Any,
    deployment: Deployment,
    commands: list[str],
) -> dict[str, Any]:
    """Run remote shell commands using patched test executor if present, otherwise authorized SSM session."""
    if deployment_service.execute_remote_commands is not _raw_remote_exec:
        return deployment_service.execute_remote_commands(
            deployment.instance_id, deployment.region, commands
        )
    return run_shell_commands(
        session=session,
        instance_id=deployment.instance_id,
        region=deployment.region,
        commands=commands,
    )


def execute_deployment_pipeline(job: BackgroundJob) -> None:
    """Coordinate the full 23-step asynchronous AWS EC2 deployment workflow."""
    deployment = db.session.get(Deployment, job.deployment_id)
    application = db.session.get(Application, job.application_id)
    if not deployment or not application:
        raise ValueError("Deployment or Application record missing.")

    template = db.session.get(DeploymentTemplate, deployment.template_id)
    if not template or template.status != "enabled":
        raise DeploymentEngineError("TEMPLATE_UNAVAILABLE", "Deployment template is disabled or missing.")

    aws_acct = (
        db.session.get(AwsAccount, deployment.aws_account_record_id or application.aws_account_record_id)
        if (deployment.aws_account_record_id or application.aws_account_record_id)
        else None
    )
    repo_token = get_decrypted_repo_token(application) if application.repository_url else None
    env_map = get_decrypted_env_map(application.id)
    secrets_to_redact: list[str] = ([repo_token] if repo_token else []) + list(env_map.values())

    try:
        # STEPS 1-6: Application & Infrastructure Pre-Deployment Validation
        _abort_if_cancelled(deployment)
        transition_deployment_stage(
            deployment, "VALIDATING", "Validating application source, template, and infrastructure settings."
        )

        dep_cfg = _ensure_deployment_configuration(application, deployment, aws_acct)
        infra_eval = evaluate_infrastructure_selection(
            region=dep_cfg.region,
            instance_type=dep_cfg.instance_type,
            resource_profile=dep_cfg.resource_profile,
            ebs_size_gb=dep_cfg.ebs_size_gb,
            ebs_volume_type=dep_cfg.ebs_volume_type,
            http_enabled=dep_cfg.http_enabled,
            https_enabled=dep_cfg.https_enabled,
            ssh_enabled=dep_cfg.ssh_enabled,
            authorized_ssh_cidr=dep_cfg.authorized_ssh_cidr,
            custom_ports=dep_cfg.custom_ports_json or [],
        )
        if not infra_eval["valid"]:
            raise DeploymentEngineError(
                "INFRA_VALIDATION_FAILED",
                "; ".join(infra_eval["errors"]),
                422,
            )

        artifact: ApplicationArtifact | None = None
        if application.source_type == "zip_upload":
            artifact = _validate_zip_deployment(application, deployment, template)
            append_deployment_log(
                deployment.id,
                f"Validated S3 ZIP artifact '{artifact.original_filename}' ({artifact.file_size_bytes} bytes).",
                "INFO",
                "VALIDATION",
            )
        else:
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

        # STEP 7: Verify AWS IAM Authorization
        _abort_if_cancelled(deployment)
        transition_deployment_stage(
            deployment, "AUTHORIZING", "Verifying AWS IAM authorization and account permissions."
        )
        session = get_boto3_session_for_account(aws_acct, region=deployment.region)
        if aws_acct:
            auth_check = verify_aws_account_connection(aws_acct, region=deployment.region)
            if not auth_check.get("verified"):
                raise DeploymentEngineError(
                    "IAM_VERIFICATION_FAILED",
                    auth_check.get("error") or "AWS cross-account IAM verification failed.",
                    403,
                )
            append_deployment_log(
                deployment.id,
                f"Verified cross-account IAM role on AWS account {auth_check.get('caller_account')}.",
                "SUCCESS",
                "AUTHORIZING",
            )
        else:
            try:
                identity = session.client("sts", region_name=deployment.region).get_caller_identity()
                append_deployment_log(
                    deployment.id,
                    f"Verified platform IAM session (Account {identity.get('Account')}).",
                    "INFO",
                    "AUTHORIZING",
                )
            except Exception as exc:
                raise DeploymentEngineError(
                    "IAM_VERIFICATION_FAILED", f"AWS STS verification failed: {exc}", 403
                ) from exc

        # STEPS 3, 8, 9: Artifact Presigned Transfer Prep / Git Commit + Env Snapshot
        _abort_if_cancelled(deployment)
        transition_deployment_stage(
            deployment, "UPLOADING", "Preparing deployment source package and encrypted environment snapshot."
        )
        presigned_url: str | None = None
        if artifact is not None:
            if artifact.s3_bucket == "local-dev-quarantine":
                configured_bucket = (current_app.config.get("ARTIFACT_S3_BUCKET") or "").strip()
                target_bucket = resolve_artifact_bucket_for_account(
                    aws_acct,
                    configured_bucket=configured_bucket,
                    region=deployment.region,
                    auto_provision=bool(aws_acct),
                )
                if target_bucket:
                    local_file = Path(artifact.s3_key)
                    if not local_file.is_file():
                        raise DeploymentEngineError(
                            "ARTIFACT_MISSING",
                            "Local staged ZIP artifact could not be found on disk.",
                            404,
                        )
                    promoted_key = f"artifacts/user-{deployment.deployed_by}/app-{application.id}/dep-{deployment.id}-{artifact.original_filename}"
                    upload_res = upload_artifact_bytes(
                        session=session,
                        bucket_name=target_bucket,
                        key=promoted_key,
                        data=local_file.read_bytes(),
                        sha256_hex=artifact.sha256_checksum,
                        region=deployment.region,
                        retention_days=int(current_app.config.get("ARTIFACT_RETENTION_DAYS", 30)),
                    )
                    artifact.s3_bucket = target_bucket
                    artifact.s3_key = promoted_key
                    artifact.s3_version_id = upload_res.get("version_id")
                    db.session.commit()
                    append_deployment_log(
                        deployment.id,
                        f"Promoted staged ZIP artifact to private S3 bucket s3://{target_bucket}/{promoted_key}.",
                        "INFO",
                        "UPLOADING",
                    )
                elif not current_app.config.get("TESTING"):
                    raise DeploymentEngineError(
                        "S3_BUCKET_UNCONFIGURED",
                        "Artifact is in local storage and no S3 bucket is configured for EC2 transfer. Connect an AWS account via AWS Sign-In or set ARTIFACT_S3_BUCKET.",
                        400,
                    )

            expires_in = int(current_app.config.get("PRESIGNED_URL_EXPIRY_SECONDS", 900))
            presigned_url = generate_presigned_download_url(
                session=session,
                bucket_name=artifact.s3_bucket,
                key=artifact.s3_key,
                region=deployment.region,
                expires_in=expires_in,
            )
            secrets_to_redact.append(presigned_url)
            append_deployment_log(
                deployment.id,
                f"Generated short-lived S3 download authorization (TTL={expires_in}s).",
                "INFO",
                "UPLOADING",
            )
        elif application.repository_url:
            try:
                commit_info = deployment_service.get_branch_commit(
                    application.repository_url, deployment.repository_branch, repo_token
                )
                deployment.commit_id = commit_info["sha"]
                deployment.commit_message = commit_info["message"]
            except GitHubIntegrationError as exc:
                append_deployment_log(
                    deployment.id, f"Commit lookup warning: {exc.message}", "WARNING", "GITHUB"
                )

        snapshot_env_for_deployment(application.id, deployment.id)

        # STEPS 10-12: Launch or Reuse Target EC2 Infrastructure & Initialize OS/SSM
        _abort_if_cancelled(deployment)
        transition_deployment_stage(
            deployment, "PROVISIONING", "Provisioning AWS Security Group, EBS volume, and target EC2 instance."
        )
        reuse_existing = bool((job.payload_json or {}).get("redeploy")) and application.active_deployment_id
        prev_dep = db.session.get(Deployment, application.active_deployment_id) if reuse_existing else None

        if prev_dep and prev_dep.instance_id:
            live = get_instance_live_status(prev_dep.instance_id, deployment.region)
            if live.get("state") in ("running", "stopped"):
                if live.get("state") == "stopped":
                    sync_ec2_record_action(application, prev_dep.instance_id, "start")
                    live = get_instance_live_status(prev_dep.instance_id, deployment.region)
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
            prov_result = provision_deployment_infrastructure(
                application=application,
                deployment=deployment,
                config=dep_cfg,
                owner_id=deployment.deployed_by,
                wait_for_ssm=bool(current_app.config.get("ENABLE_LIVE_SSM_WAIT", False)),
            )
            append_deployment_log(
                deployment.id,
                f"Provisioned EC2 {prov_result['instance_id']} ({prov_result['public_ip']}) with SG {prov_result['security_group_id']}.",
                "SUCCESS",
                "PROVISIONING",
            )

        transition_deployment_stage(
            deployment, "INITIALIZING", f"Waiting for Ubuntu initialization and SSM readiness on {deployment.instance_id}."
        )
        db.session.commit()

        # STEPS 13-19: Install Bootstrap, Transfer Source, Configure Server, Start Application
        transition_deployment_stage(
            deployment, "INSTALLING", "Staging OS bootstrap scripts and stack runtime installers."
        )
        commands = _build_remote_execution_commands(
            application=application,
            deployment=deployment,
            template=template,
            env_map=env_map,
            web_server=dep_cfg.web_server,
            repo_token=repo_token,
            artifact_url=presigned_url,
            artifact_sha256=artifact.sha256_checksum if artifact else None,
        )

        transition_deployment_stage(
            deployment, "TRANSFERRING", "Transferring verified application package and runtime scripts to EC2."
        )
        transition_deployment_stage(
            deployment, "CONFIGURING", f"Configuring {dep_cfg.web_server}, encrypted .env, and systemd units."
        )
        transition_deployment_stage(
            deployment, "STARTING", f"Executing {template.application_type} template and starting service."
        )

        exec_result = _execute_remote_step(session, deployment, commands)
        if exec_result.get("stdout"):
            append_deployment_log(
                deployment.id,
                exec_result["stdout"],
                "INFO",
                "STARTING",
                extra_secrets=secrets_to_redact,
            )
        if exec_result.get("stderr"):
            append_deployment_log(
                deployment.id,
                exec_result["stderr"],
                "WARNING" if exec_result.get("exit_code") == 0 else "ERROR",
                "STARTING",
                extra_secrets=secrets_to_redact,
            )
        if exec_result.get("status") != "Success" or exec_result.get("exit_code") != 0:
            raise DeploymentEngineError(
                "REMOTE_DEPLOY_FAILED",
                f"Remote deployment script failed with status {exec_result.get('status')} (exit={exec_result.get('exit_code')}).",
            )

        ec2_rec = Ec2Instance.query.filter_by(
            instance_id=deployment.instance_id, application_id=application.id
        ).first()
        if ec2_rec:
            ec2_rec.state = "running"
            ec2_rec.ssm_status = "Online"
            db.session.commit()

        # STEP 20: Live HTTP/HTTPS Health Verification (NEVER report RUNNING before pass)
        transition_deployment_stage(
            deployment, "HEALTH_CHECKING", "Verifying live HTTP/HTTPS application health check."
        )
        scheme = "https" if (dep_cfg.https_enabled and not dep_cfg.http_enabled) else "http"
        host_addr = deployment.public_ip or "127.0.0.1"
        health_path = application.health_check_path or "/"
        app_url = f"{scheme}://{host_addr}{health_path}"
        deployment.application_url = f"{scheme}://{host_addr}/"
        db.session.commit()

        probe = run_single_health_check(application, deployment, target_url=app_url)
        if probe.health_status != "Healthy":
            raise DeploymentEngineError(
                "HEALTH_CHECK_FAILED",
                f"Application health probe failed: {probe.error_detail or probe.response_status}",
            )

        # STEPS 21-23: Save Metadata, Mark RUNNING (100%), Emit URL & Notification
        completed = utcnow()
        deployment.completed_at = completed
        deployment.deployment_duration = max(0, int((completed - deployment.deployed_at).total_seconds()))
        application.current_status = "Running"
        application.active_deployment_id = deployment.id
        transition_deployment_stage(
            deployment, "RUNNING", f"Application running live at {deployment.application_url}"
        )
        append_deployment_log(
            deployment.id,
            f"Deployment succeeded in {deployment.deployment_duration}s at {deployment.application_url}",
            "SUCCESS",
            "COMPLETE",
            extra_secrets=secrets_to_redact,
        )
        create_notification(
            user_id=deployment.deployed_by,
            title=f"Deployment Successful: {application.app_name}",
            message=f"Deployment #{deployment.id} is live at {deployment.application_url}.",
            notification_type="success",
            application_id=application.id,
            deployment_id=deployment.id,
        )

    except DeploymentCancelledError:
        deployment.completed_at = utcnow()
        deployment.error_summary = "Cancelled by user prior to provisioning."
        application.current_status = "Stopped"
        db.session.commit()
        append_deployment_log(deployment.id, "Deployment cancelled safely.", "WARNING", "CANCELLED")
    except (AWSProvisioningError, AwsS3Error, AwsSsmError, DeploymentEngineError, Exception) as exc:
        completed = utcnow()
        deployment.completed_at = completed
        deployment.deployment_duration = max(0, int((completed - deployment.deployed_at).total_seconds()))
        err_text = getattr(exc, "message", None) or str(exc)
        deployment.error_summary = redact_secrets(err_text, extra_secrets=secrets_to_redact)
        application.current_status = "Failed"
        transition_deployment_stage(
            deployment,
            "FAILED",
            deployment.error_summary[:500],
            extra_secrets=secrets_to_redact,
        )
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
