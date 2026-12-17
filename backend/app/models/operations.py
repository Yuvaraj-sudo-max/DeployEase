"""Monitoring, notifications, scheduling, resource tracking, cost, and audit models."""

from __future__ import annotations

from ..extensions import db
from .base import utcnow


class HealthMonitoring(db.Model):
    """Periodic HTTP availability check records."""

    __tablename__ = "health_monitoring"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(
        db.Integer, db.ForeignKey("deployments.id"), nullable=False, index=True
    )
    health_status = db.Column(
        db.Enum("Healthy", "Degraded", "Unhealthy", "Unknown", name="health_status_enum"),
        nullable=False,
        default="Unknown",
    )
    response_status = db.Column(db.Integer, nullable=True)
    response_time = db.Column(db.Float, nullable=True)
    error_detail = db.Column(db.String(500), nullable=True)
    checked_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class Notification(db.Model):
    """User dashboard notifications."""

    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id"), nullable=True)
    deployment_id = db.Column(db.Integer, db.ForeignKey("deployments.id"), nullable=True)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    notification_type = db.Column(
        db.Enum("info", "success", "warning", "error", name="notification_type_enum"),
        nullable=False,
        default="info",
    )
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    user = db.relationship("User", back_populates="notifications")


class ScheduledTask(db.Model):
    """Persistent scheduled EC2 start/stop operations."""

    __tablename__ = "scheduled_tasks"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    instance_id = db.Column(db.String(64), nullable=False)
    task_type = db.Column(
        db.Enum("start", "stop", name="scheduled_task_type_enum"), nullable=False
    )
    schedule_mode = db.Column(
        db.Enum("once", "daily", "weekdays", "weekly", name="schedule_mode_enum"),
        nullable=False,
        default="once",
    )
    scheduled_date = db.Column(db.Date, nullable=True)
    scheduled_time = db.Column(db.Time, nullable=False)
    timezone = db.Column(db.String(64), nullable=False, default="UTC")
    is_enabled = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(
        db.Enum(
            "pending",
            "running",
            "completed",
            "failed",
            "disabled",
            name="scheduled_status_enum",
        ),
        nullable=False,
        default="pending",
    )
    last_executed_slot = db.Column(db.String(64), nullable=True)
    last_executed_at = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class ResourceTracking(db.Model):
    """AWS resources created and owned by DeployEase."""

    __tablename__ = "resource_tracking"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    deployment_id = db.Column(db.Integer, db.ForeignKey("deployments.id"), nullable=True)
    resource_id = db.Column(db.String(128), nullable=False, index=True)
    resource_type = db.Column(
        db.Enum(
            "ec2_instance",
            "security_group",
            "elastic_ip",
            "key_pair",
            name="aws_resource_type_enum",
        ),
        nullable=False,
    )
    region = db.Column(db.String(32), nullable=False)
    instance_type = db.Column(db.String(32), nullable=True)
    resource_status = db.Column(db.String(64), nullable=False, default="active")
    tags_json = db.Column(db.JSON, nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    is_shared = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    terminated_at = db.Column(db.DateTime, nullable=True)


class ActivityLog(db.Model):
    """Administrator audit log of user and platform actions."""

    __tablename__ = "activity_logs"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    activity = db.Column(db.String(255), nullable=False)
    activity_type = db.Column(db.String(64), nullable=False, default="general", index=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=True, index=True
    )
    activity_status = db.Column(
        db.Enum("SUCCESS", "FAILED", "DENIED", name="activity_status_enum"),
        nullable=False,
        default="SUCCESS",
    )
    ip_address = db.Column(db.String(64), nullable=True)
    metadata_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class InstancePricing(db.Model):
    """Configured regional hourly EC2 instance pricing."""

    __tablename__ = "instance_pricing"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    region = db.Column(db.String(32), nullable=False)
    instance_type = db.Column(db.String(32), nullable=False)
    hourly_rate_usd = db.Column(db.Numeric(10, 5), nullable=False)
    rate_updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("region", "instance_type", name="uq_region_instance_pricing"),
    )


class InstanceUptimeLog(db.Model):
    """Tracks EC2 running intervals for accurate hourly cost estimation."""

    __tablename__ = "instance_uptime_logs"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("applications.id"), nullable=False, index=True
    )
    instance_id = db.Column(db.String(64), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    stopped_at = db.Column(db.DateTime, nullable=True)


class PlatformSetting(db.Model):
    """Administrator-managed platform settings."""

    __tablename__ = "platform_settings"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    setting_key = db.Column(db.String(128), nullable=False, unique=True)
    setting_value = db.Column(db.Text, nullable=True)
    is_encrypted = db.Column(db.Boolean, nullable=False, default=False)
    updated_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )
