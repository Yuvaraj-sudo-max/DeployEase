"""Deployment lifecycle, logs, events, snapshots, rollbacks, and job queue models."""

from __future__ import annotations

from ..extensions import db
from .base import utcnow


class Deployment(db.Model):
    """Historical and active deployment records."""

    __tablename__ = "deployments"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    template_id = db.Column(
        db.Integer, db.ForeignKey("deployment_templates.id"), nullable=False
    )
    template_version = db.Column(db.String(32), nullable=False, default="1.0.0")
    instance_id = db.Column(db.String(64), nullable=True, index=True)
    security_group_id = db.Column(db.String(64), nullable=True)
    public_ip = db.Column(db.String(64), nullable=True)
    application_url = db.Column(db.String(255), nullable=True)
    region = db.Column(db.String(32), nullable=False)
    instance_type = db.Column(db.String(32), nullable=False)
    storage_gb = db.Column(db.Integer, nullable=False, default=20)
    ami_id = db.Column(db.String(64), nullable=True)
    aws_account_record_id = db.Column(
        db.Integer, db.ForeignKey("aws_accounts.id"), nullable=True
    )
    repository_branch = db.Column(db.String(120), nullable=True, default="main")
    commit_id = db.Column(db.String(64), nullable=True)
    commit_message = db.Column(db.String(500), nullable=True)
    progress_pct = db.Column(db.Integer, nullable=False, default=0)
    deployment_status = db.Column(
        db.Enum(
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
            "RUNNING",
            "FAILED",
            "CANCELLED",
            "ROLLING_BACK",
            "ROLLED_BACK",
            name="deployment_status_enum",
        ),
        nullable=False,
        default="PENDING",
        index=True,
    )
    error_summary = db.Column(db.Text, nullable=True)
    deployed_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    deployed_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    deployment_duration = db.Column(db.Integer, nullable=True)

    application = db.relationship("Application", back_populates="deployments")
    deployer = db.relationship("User")
    template = db.relationship("DeploymentTemplate")
    logs = db.relationship("DeploymentLog", back_populates="deployment", lazy="dynamic")


class DeploymentLog(db.Model):
    """Structured per-stage deployment logs."""

    __tablename__ = "deployment_logs"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    stage = db.Column(db.String(64), nullable=False, default="GENERAL")
    log_level = db.Column(
        db.Enum("INFO", "WARNING", "ERROR", "SUCCESS", name="log_level_enum"),
        nullable=False,
        default="INFO",
        index=True,
    )
    log_content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    deployment = db.relationship("Deployment", back_populates="logs")


class DeploymentEvent(db.Model):
    """Timeline transitions for each deployment."""

    __tablename__ = "deployment_events"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    from_status = db.Column(db.String(32), nullable=True)
    to_status = db.Column(db.String(32), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class DeploymentEnvSnapshot(db.Model):
    """Encrypted environment variable snapshot captured at deployment time."""

    __tablename__ = "deployment_env_snapshots"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    variable_name = db.Column(db.String(128), nullable=False)
    encrypted_value = db.Column(db.Text, nullable=False)
    is_sensitive = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class RollbackRecord(db.Model):
    """Audit record of deployment rollback operations."""

    __tablename__ = "rollback_records"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    previous_deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False
    )
    target_deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False
    )
    requested_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    rollback_status = db.Column(
        db.Enum(
            "Rollback Pending",
            "Rolling Back",
            "Rollback Successful",
            "Rollback Failed",
            name="rollback_status_enum",
        ),
        nullable=False,
        default="Rollback Pending",
    )
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)


class BackgroundJob(db.Model):
    """Database-backed transactional queue for async worker tasks."""

    __tablename__ = "background_jobs"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    job_type = db.Column(
        db.Enum("DEPLOY", "REDEPLOY", "ROLLBACK", "DESTROY", name="bg_job_type_enum"),
        nullable=False,
    )
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=True, index=True
    )
    payload_json = db.Column(db.JSON, nullable=False)
    status = db.Column(
        db.Enum("QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", name="bg_job_status_enum"),
        nullable=False,
        default="QUEUED",
        index=True,
    )
    attempts = db.Column(db.Integer, nullable=False, default=0)
    max_attempts = db.Column(db.Integer, nullable=False, default=2)
    locked_by = db.Column(db.String(128), nullable=True)
    locked_until = db.Column(db.DateTime, nullable=True, index=True)
    idempotency_key = db.Column(db.String(128), nullable=True, unique=True)
    last_error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )


class IdempotencyKey(db.Model):
    """API-level idempotency tracking to prevent duplicate deployments."""

    __tablename__ = "idempotency_keys"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    key_value = db.Column(db.String(128), nullable=False, unique=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    endpoint = db.Column(db.String(255), nullable=False)
    response_code = db.Column(db.Integer, nullable=False)
    response_body_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
