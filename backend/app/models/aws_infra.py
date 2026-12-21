"""Extended AWS IAM, S3 artifact, EC2, Security Group, EBS, and cost estimate models (Section 18)."""

from __future__ import annotations

from ..extensions import db
from .base import utcnow


class AwsAccount(db.Model):
    """Authorized AWS account connection (instance profile or cross-account AssumeRole)."""

    __tablename__ = "aws_accounts"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_name = db.Column(db.String(120), nullable=False)
    aws_account_id = db.Column(db.String(12), nullable=False, index=True)
    connection_type = db.Column(
        db.Enum("instance_profile", "cross_account_role", name="aws_conn_type_enum"),
        nullable=False,
        default="cross_account_role",
    )
    default_region = db.Column(db.String(32), nullable=False, default="us-east-1")
    status = db.Column(
        db.Enum("active", "unverified", "error", "disabled", name="aws_acct_status_enum"),
        nullable=False,
        default="unverified",
    )
    max_instances = db.Column(db.Integer, nullable=False, default=10)
    monthly_spending_limit_usd = db.Column(db.Numeric(10, 2), nullable=False, default=250.00)
    last_verified_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    role_connections = db.relationship(
        "AwsRoleConnection", back_populates="aws_account", lazy="dynamic"
    )
    credential_session = db.relationship(
        "AwsCredentialSession",
        back_populates="aws_account",
        uselist=False,
        cascade="all, delete-orphan",
    )


class AwsCredentialSession(db.Model):
    """Fernet-encrypted AWS IAM credential sign-in session with discovered metadata."""

    __tablename__ = "aws_credential_sessions"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    aws_account_record_id = db.Column(
        db.Integer,
        db.ForeignKey("aws_accounts.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    access_key_id_masked = db.Column(db.String(32), nullable=False)
    encrypted_access_key_id = db.Column(db.Text, nullable=False)
    encrypted_secret_access_key = db.Column(db.Text, nullable=False)
    encrypted_session_token = db.Column(db.Text, nullable=True)
    caller_arn = db.Column(db.String(255), nullable=True)
    caller_user_id = db.Column(db.String(128), nullable=True)
    principal_type = db.Column(db.String(32), nullable=False, default="iam_user")
    artifact_s3_bucket = db.Column(db.String(128), nullable=True)
    discovered_regions_json = db.Column(db.JSON, nullable=True)
    discovered_buckets_json = db.Column(db.JSON, nullable=True)
    discovered_ec2_summary_json = db.Column(db.JSON, nullable=True)
    verified_permissions_json = db.Column(db.JSON, nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    last_fetched_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    aws_account = db.relationship("AwsAccount", back_populates="credential_session")


class AwsRoleConnection(db.Model):
    """Cross-account STS AssumeRole metadata and ExternalId."""

    __tablename__ = "aws_role_connections"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    aws_account_record_id = db.Column(
        db.Integer,
        db.ForeignKey("aws_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role_arn = db.Column(db.String(255), nullable=False)
    external_id = db.Column(db.String(128), nullable=False)
    verified_permissions_json = db.Column(db.JSON, nullable=True)
    last_assumed_at = db.Column(db.DateTime, nullable=True)
    connection_status = db.Column(
        db.Enum("connected", "failed", "pending", name="aws_role_status_enum"),
        nullable=False,
        default="pending",
    )
    last_error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    aws_account = db.relationship("AwsAccount", back_populates="role_connections")


class ApplicationArtifact(db.Model):
    """Uploaded ZIP archive metadata and private S3 storage pointer."""

    __tablename__ = "application_artifacts"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(db.Integer, db.ForeignKey("deployments.id"), nullable=True)
    source_type = db.Column(
        db.Enum("zip_upload", "github", name="artifact_source_enum"),
        nullable=False,
        default="zip_upload",
    )
    original_filename = db.Column(db.String(255), nullable=False)
    file_size_bytes = db.Column(db.BigInteger, nullable=False)
    sha256_checksum = db.Column(db.String(64), nullable=False, index=True)
    s3_bucket = db.Column(db.String(255), nullable=True)
    s3_key = db.Column(db.String(512), nullable=True)
    s3_version_id = db.Column(db.String(128), nullable=True)
    scan_status = db.Column(
        db.Enum("pending", "clean", "rejected", name="artifact_scan_status_enum"),
        nullable=False,
        default="pending",
    )
    validation_status = db.Column(
        db.Enum("pending", "valid", "invalid", name="artifact_valid_status_enum"),
        nullable=False,
        default="pending",
    )
    detected_app_type = db.Column(db.String(64), nullable=True)
    detection_confidence = db.Column(db.String(32), nullable=True)
    detection_details_json = db.Column(db.JSON, nullable=True)
    uploaded_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class DeploymentConfiguration(db.Model):
    """Per-deployment infrastructure, storage, and network configuration."""

    __tablename__ = "deployment_configurations"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(db.Integer, db.ForeignKey("deployments.id"), nullable=True)
    aws_account_record_id = db.Column(
        db.Integer, db.ForeignKey("aws_accounts.id"), nullable=True
    )
    region = db.Column(db.String(32), nullable=False, default="us-east-1")
    os_name = db.Column(db.String(120), nullable=False, default="Ubuntu 24.04 LTS")
    ami_id = db.Column(db.String(64), nullable=True)
    resource_profile = db.Column(
        db.Enum("development", "standard", "performance", "custom", name="resource_profile_enum"),
        nullable=False,
        default="development",
    )
    instance_type = db.Column(db.String(32), nullable=False, default="t3.micro")
    vcpu = db.Column(db.Integer, nullable=False, default=2)
    ram_gib = db.Column(db.Float, nullable=False, default=1.0)
    ebs_size_gb = db.Column(db.Integer, nullable=False, default=20)
    ebs_volume_type = db.Column(db.String(16), nullable=False, default="gp3")
    ebs_encrypted = db.Column(db.Boolean, nullable=False, default=True)
    ebs_delete_on_termination = db.Column(db.Boolean, nullable=False, default=True)
    http_enabled = db.Column(db.Boolean, nullable=False, default=True)
    https_enabled = db.Column(db.Boolean, nullable=False, default=False)
    ssh_enabled = db.Column(db.Boolean, nullable=False, default=False)
    authorized_ssh_cidr = db.Column(db.String(64), nullable=True)
    custom_ports_json = db.Column(db.JSON, nullable=True)
    public_deployment = db.Column(db.Boolean, nullable=False, default=True)
    web_server = db.Column(
        db.Enum("apache", "nginx", name="web_server_enum"),
        nullable=False,
        default="nginx",
    )
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class Ec2Instance(db.Model):
    """Dedicated inventory table for DeployEase-provisioned EC2 instances."""

    __tablename__ = "ec2_instances"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    aws_account_record_id = db.Column(
        db.Integer, db.ForeignKey("aws_accounts.id"), nullable=True
    )
    instance_id = db.Column(db.String(64), nullable=False, unique=True, index=True)
    region = db.Column(db.String(32), nullable=False)
    instance_type = db.Column(db.String(32), nullable=False)
    vcpu = db.Column(db.Integer, nullable=True)
    ram_gib = db.Column(db.Float, nullable=True)
    ami_id = db.Column(db.String(64), nullable=True)
    public_ip = db.Column(db.String(64), nullable=True)
    private_ip = db.Column(db.String(64), nullable=True)
    state = db.Column(db.String(32), nullable=False, default="pending")
    ssm_status = db.Column(db.String(32), nullable=False, default="Pending")
    instance_profile_name = db.Column(db.String(128), nullable=True)
    tags_json = db.Column(db.JSON, nullable=True)
    launched_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    terminated_at = db.Column(db.DateTime, nullable=True)


class SecurityGroup(db.Model):
    """Dedicated inventory table for DeployEase-created Security Groups."""

    __tablename__ = "security_groups"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    group_id = db.Column(db.String(64), nullable=False, index=True)
    group_name = db.Column(db.String(255), nullable=False)
    vpc_id = db.Column(db.String(64), nullable=True)
    region = db.Column(db.String(32), nullable=False)
    ingress_rules_json = db.Column(db.JSON, nullable=True)
    is_shared = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(32), nullable=False, default="active")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    deleted_at = db.Column(db.DateTime, nullable=True)


class EbsVolume(db.Model):
    """Dedicated inventory table for EBS volumes attached to target EC2 hosts."""

    __tablename__ = "ebs_volumes"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    ec2_instance_record_id = db.Column(
        db.Integer, db.ForeignKey("ec2_instances.id"), nullable=True
    )
    volume_id = db.Column(db.String(64), nullable=True, index=True)
    size_gb = db.Column(db.Integer, nullable=False, default=20)
    volume_type = db.Column(db.String(16), nullable=False, default="gp3")
    encrypted = db.Column(db.Boolean, nullable=False, default=True)
    delete_on_termination = db.Column(db.Boolean, nullable=False, default=True)
    retention_policy = db.Column(
        db.Enum("delete", "retain", "snapshot", name="ebs_retention_enum"),
        nullable=False,
        default="delete",
    )
    status = db.Column(db.String(32), nullable=False, default="in-use")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    deleted_at = db.Column(db.DateTime, nullable=True)


class CostEstimate(db.Model):
    """Pre-deployment and runtime EC2 + EBS cost estimation snapshots."""

    __tablename__ = "cost_estimates"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(db.Integer, db.ForeignKey("deployments.id"), nullable=True)
    region = db.Column(db.String(32), nullable=False)
    instance_type = db.Column(db.String(32), nullable=False)
    ec2_hourly_usd = db.Column(db.Numeric(10, 5), nullable=False)
    ebs_hourly_usd = db.Column(db.Numeric(10, 5), nullable=False, default=0.0)
    total_hourly_usd = db.Column(db.Numeric(10, 5), nullable=False)
    estimated_daily_usd = db.Column(db.Numeric(10, 4), nullable=False)
    estimated_monthly_usd = db.Column(db.Numeric(10, 2), nullable=False)
    rate_source = db.Column(db.String(128), nullable=False, default="configured_regional_rates")
    calculated_at = db.Column(db.DateTime, nullable=False, default=utcnow)
