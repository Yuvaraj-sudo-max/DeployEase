"""Infrastructure catalog, sizing validation, and unified New Application Deployment routes (Section 5)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from flask import Blueprint, current_app, request
from flask_login import current_user, login_required
from pydantic import BaseModel, Field

from ..extensions import db
from ..models import (
    Application,
    ApplicationArtifact,
    AwsAccount,
    CostEstimate,
    Deployment,
    DeploymentConfiguration,
    DeploymentTemplate,
    ResourceTracking,
)
from ..services.audit_service import log_activity
from ..services.deployment_service import DeploymentEngineError, enqueue_deployment
from ..services.infra_catalog_service import (
    INSTANCE_CATALOG,
    RESOURCE_PROFILES,
    SUPPORTED_OS_OPTIONS,
    SUPPORTED_REGIONS,
    evaluate_infrastructure_selection,
    get_hourly_ec2_rate,
)
from ..utils.responses import api_error, api_success

infra_api_bp = Blueprint("infra_api", __name__, url_prefix="/api/v1/infrastructure")


class EvaluateInfraRequest(BaseModel):
    region: str = "ap-south-1"
    instance_type: str = "t3.micro"
    resource_profile: str = "development"
    min_ram_gib: float | None = None
    ebs_size_gb: int = 20
    ebs_volume_type: str = "gp3"
    http_enabled: bool = True
    https_enabled: bool = False
    ssh_enabled: bool = False
    authorized_ssh_cidr: str | None = None
    custom_ports: list[int] = Field(default_factory=list)


class DeployWizardRequest(BaseModel):
    # Section A: App Info & Source
    app_name: str = Field(..., min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,79}$")
    app_version: str = Field(default="1.0.0", min_length=1, max_length=32)
    description: str = Field(default="", max_length=2000)
    application_type: str = Field(
        ..., pattern="^(static_html|php|laravel|flask|django|nodejs|wordpress)$"
    )
    environment_type: str = Field(
        default="development", pattern="^(development|testing|production)$"
    )
    source_type: str = Field(..., pattern="^(zip_upload|github)$")
    artifact_id: int | None = None
    repository_url: str | None = None
    branch_name: str = Field(default="main", min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9._/\-]+$")
    entry_point: str | None = Field(default=None, max_length=255, pattern=r"^[a-zA-Z0-9_.:/\-]+$")
    application_port: int | None = Field(default=None, ge=1, le=65535)
    web_server: str = Field(default="nginx", pattern="^(apache|nginx)$")

    # Section C & D: AWS Account, Infra, Storage, Network
    aws_account_record_id: int | None = None
    region: str = "ap-south-1"
    os_id: str = "ubuntu-24.04"
    resource_profile: str = "development"
    instance_type: str = "t3.micro"
    ebs_size_gb: int = Field(default=20, ge=8, le=16384)
    ebs_volume_type: str = Field(default="gp3", pattern="^(gp3|gp2|io2)$")
    ebs_encrypted: bool = True
    ebs_delete_on_termination: bool = True
    http_enabled: bool = True
    https_enabled: bool = False
    ssh_enabled: bool = False
    authorized_ssh_cidr: str | None = None
    custom_ports: list[int] = Field(default_factory=list)
    public_deployment: bool = True

    # Section E: Explicit Confirmation
    confirm_billable: bool = False
    idempotency_key: str | None = None


@infra_api_bp.get("/catalog")
@login_required
def get_catalog():
    """Return regions, OS choices, resource profiles, and EC2 instance metadata with rates."""
    region = request.args.get("region", "us-east-1")
    enriched_instances = [
        {**inst, "hourly_usd": get_hourly_ec2_rate(region, inst["instance_type"])}
        for inst in INSTANCE_CATALOG
    ]
    return api_success(
        {
            "regions": SUPPORTED_REGIONS,
            "os_options": SUPPORTED_OS_OPTIONS,
            "resource_profiles": RESOURCE_PROFILES,
            "instances": enriched_instances,
        }
    )


@infra_api_bp.post("/evaluate")
@login_required
def evaluate_infra():
    """Validate selected EC2/RAM/EBS/Network settings and compute cost + IAM summary."""
    payload = EvaluateInfraRequest.model_validate(request.get_json(silent=True) or {})
    result = evaluate_infrastructure_selection(
        region=payload.region,
        instance_type=payload.instance_type,
        resource_profile=payload.resource_profile,
        min_ram_gib=payload.min_ram_gib,
        ebs_size_gb=payload.ebs_size_gb,
        ebs_volume_type=payload.ebs_volume_type,
        http_enabled=payload.http_enabled,
        https_enabled=payload.https_enabled,
        ssh_enabled=payload.ssh_enabled,
        authorized_ssh_cidr=payload.authorized_ssh_cidr,
        custom_ports=payload.custom_ports,
    )
    return api_success(result)


@infra_api_bp.post("/deploy-wizard")
@login_required
def submit_deploy_wizard():
    """Create application + infra config + cost snapshot and enqueue one-click deployment."""
    payload = DeployWizardRequest.model_validate(request.get_json(silent=True) or {})
    if not payload.confirm_billable:
        return api_error(
            "CONFIRMATION_REQUIRED",
            "Explicit confirmation is required before provisioning billable AWS EC2 resources.",
            400,
        )

    evaluation = evaluate_infrastructure_selection(
        region=payload.region,
        instance_type=payload.instance_type,
        resource_profile=payload.resource_profile,
        ebs_size_gb=payload.ebs_size_gb,
        ebs_volume_type=payload.ebs_volume_type,
        http_enabled=payload.http_enabled,
        https_enabled=payload.https_enabled,
        ssh_enabled=payload.ssh_enabled,
        authorized_ssh_cidr=payload.authorized_ssh_cidr,
        custom_ports=payload.custom_ports,
    )
    if not evaluation["valid"]:
        return api_error(
            "INFRA_VALIDATION_FAILED",
            "; ".join(evaluation["errors"]),
            422,
            details={"alternatives": evaluation["alternatives"]},
        )

    # Check AWS Account limits & spending guardrails (Section 16)
    aws_acct = None
    max_instances = int(current_app.config.get("MAX_ACTIVE_INSTANCES_PER_USER", 10))
    spend_limit = float(current_app.config.get("MAX_MONTHLY_SPEND_LIMIT_USD", 250.0))
    if payload.aws_account_record_id:
        aws_acct = db.session.get(AwsAccount, payload.aws_account_record_id)
        if not aws_acct or (not current_user.is_admin and aws_acct.user_id != current_user.id):
            return api_error("ACCESS_DENIED", "Unauthorized AWS account connection.", 403)
        max_instances = aws_acct.max_instances
        spend_limit = float(aws_acct.monthly_spending_limit_usd)

    active_count = ResourceTracking.query.filter(
        ResourceTracking.owner_id == current_user.id,
        ResourceTracking.resource_type == "ec2_instance",
        ResourceTracking.resource_status.notin_(("terminated", "deleted")),
    ).count()
    if active_count >= max_instances:
        return api_error(
            "INSTANCE_LIMIT_EXCEEDED",
            f"Active EC2 instance limit ({max_instances}) reached.",
            400,
        )
    if evaluation["cost_estimate"]["estimated_monthly_usd"] > spend_limit:
        return api_error(
            "SPEND_LIMIT_EXCEEDED",
            f"Estimated monthly cost (${evaluation['cost_estimate']['estimated_monthly_usd']}) exceeds spending limit (${spend_limit}).",
            400,
        )

    # Validate source artifact or GitHub URL
    artifact = None
    if payload.source_type == "zip_upload":
        if not payload.artifact_id:
            return api_error("MISSING_ARTIFACT", "Uploaded ZIP artifact_id is required.", 422)
        artifact = db.session.get(ApplicationArtifact, payload.artifact_id)
        if not artifact or (not current_user.is_admin and artifact.uploaded_by != current_user.id):
            return api_error("ARTIFACT_NOT_FOUND", "Authorized ZIP artifact not found.", 404)
    elif not (payload.repository_url or "").strip():
        return api_error("MISSING_REPO_URL", "GitHub repository_url is required.", 422)

    tpl = DeploymentTemplate.query.filter_by(
        application_type=payload.application_type, status="enabled"
    ).first()
    if not tpl:
        return api_error("TEMPLATE_UNAVAILABLE", f"No enabled template for '{payload.application_type}'.", 400)

    draft_app = None
    if artifact and artifact.application_id:
        candidate = db.session.get(Application, artifact.application_id)
        if (
            candidate
            and candidate.created_by == current_user.id
            and candidate.current_status == "Registered"
            and Deployment.query.filter_by(application_id=candidate.id).count() == 0
        ):
            draft_app = candidate

    existing_name = Application.query.filter_by(app_name=payload.app_name).first()
    if existing_name and (not draft_app or existing_name.id != draft_app.id):
        return api_error("APP_EXISTS", f"Application '{payload.app_name}' already exists.", 409)

    if draft_app:
        app_obj = draft_app
        app_obj.app_name = payload.app_name
        app_obj.app_version = payload.app_version
        app_obj.description = payload.description
        app_obj.source_type = payload.source_type
        app_obj.repository_url = (payload.repository_url or "").strip() or None
        app_obj.branch_name = payload.branch_name
        app_obj.deployment_type = payload.application_type
        app_obj.template_id = tpl.id
        app_obj.web_server = payload.web_server
        app_obj.aws_account_record_id = aws_acct.id if aws_acct else None
        app_obj.environment_type = payload.environment_type
        app_obj.application_port = payload.application_port or tpl.default_port
        app_obj.entry_point = payload.entry_point
    else:
        app_obj = Application(
            app_name=payload.app_name,
            app_version=payload.app_version,
            description=payload.description,
            source_type=payload.source_type,
            repository_url=(payload.repository_url or "").strip() or None,
            branch_name=payload.branch_name,
            deployment_type=payload.application_type,
            template_id=tpl.id,
            web_server=payload.web_server,
            aws_account_record_id=aws_acct.id if aws_acct else None,
            environment_type=payload.environment_type,
            application_port=payload.application_port or tpl.default_port,
            entry_point=payload.entry_point,
            current_status="Registered",
            created_by=current_user.id,
        )
        db.session.add(app_obj)
    db.session.flush()

    if artifact:
        artifact.application_id = app_obj.id

    try:
        dep = enqueue_deployment(
            application=app_obj,
            user_id=current_user.id,
            region=payload.region,
            instance_type=payload.instance_type,
            storage_gb=payload.ebs_size_gb,
            branch=payload.branch_name,
            ssh_fallback=payload.ssh_enabled,
            idempotency_key=payload.idempotency_key,
        )
    except DeploymentEngineError as exc:
        db.session.rollback()
        return api_error(exc.code, exc.message, exc.status_code)

    dep.aws_account_record_id = aws_acct.id if aws_acct else None
    if artifact:
        artifact.deployment_id = dep.id

    spec = evaluation["instance_spec"]
    os_name = next(
        (o["name"] for o in SUPPORTED_OS_OPTIONS if o["id"] == payload.os_id),
        "Ubuntu 24.04 LTS",
    )
    dep_cfg = DeploymentConfiguration(
        application_id=app_obj.id,
        deployment_id=dep.id,
        aws_account_record_id=aws_acct.id if aws_acct else None,
        region=payload.region,
        os_name=os_name,
        resource_profile=payload.resource_profile,
        instance_type=payload.instance_type,
        vcpu=spec["vcpu"],
        ram_gib=spec["ram_gib"],
        ebs_size_gb=payload.ebs_size_gb,
        ebs_volume_type=payload.ebs_volume_type,
        ebs_encrypted=payload.ebs_encrypted,
        ebs_delete_on_termination=payload.ebs_delete_on_termination,
        http_enabled=payload.http_enabled,
        https_enabled=payload.https_enabled,
        ssh_enabled=payload.ssh_enabled,
        authorized_ssh_cidr=payload.authorized_ssh_cidr,
        custom_ports_json=payload.custom_ports,
        public_deployment=payload.public_deployment,
        web_server=payload.web_server,
    )
    cost_data = evaluation["cost_estimate"]
    cost_est = CostEstimate(
        application_id=app_obj.id,
        deployment_id=dep.id,
        region=payload.region,
        instance_type=payload.instance_type,
        ec2_hourly_usd=Decimal(str(cost_data["ec2_hourly_usd"])),
        ebs_hourly_usd=Decimal(str(cost_data["ebs_hourly_usd"])),
        total_hourly_usd=Decimal(str(cost_data["total_hourly_usd"])),
        estimated_daily_usd=Decimal(str(cost_data["estimated_daily_usd"])),
        estimated_monthly_usd=Decimal(str(cost_data["estimated_monthly_usd"])),
    )
    db.session.add_all([dep_cfg, cost_est])
    log_activity(
        activity=f"Launched one-click deployment wizard for {app_obj.app_name} ({payload.instance_type} in {payload.region})",
        activity_type="deploy",
        user_id=current_user.id,
        application_id=app_obj.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()

    return api_success(
        {
            "application_id": app_obj.id,
            "deployment_id": dep.id,
            "deployment_status": dep.deployment_status,
            "cost_estimate": cost_data,
        },
        status_code=202,
    )
