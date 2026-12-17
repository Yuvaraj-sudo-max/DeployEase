"""Application, template, GitHub connection, and environment variable models."""

from __future__ import annotations

from ..extensions import db
from .base import utcnow


class DeploymentTemplate(db.Model):
    """Predefined and custom deployment stack templates."""

    __tablename__ = "deployment_templates"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    template_name = db.Column(db.String(120), nullable=False, unique=True)
    application_type = db.Column(
        db.Enum(
            "static_html",
            "php",
            "laravel",
            "flask",
            "django",
            "nodejs",
            "wordpress",
            name="app_type_enum",
        ),
        nullable=False,
        index=True,
    )
    description = db.Column(db.Text, nullable=True)
    script_path = db.Column(db.String(255), nullable=False)
    default_port = db.Column(db.Integer, nullable=False, default=80)
    config_schema_json = db.Column(db.JSON, nullable=True)
    version = db.Column(db.String(32), nullable=False, default="1.0.0")
    status = db.Column(
        db.Enum("enabled", "disabled", name="template_status_enum"),
        nullable=False,
        default="enabled",
    )
    is_custom = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "template_name": self.template_name,
            "application_type": self.application_type,
            "description": self.description,
            "script_path": self.script_path,
            "default_port": self.default_port,
            "config_schema_json": self.config_schema_json,
            "version": self.version,
            "status": self.status,
            "is_custom": self.is_custom,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Application(db.Model):
    """Registered application managed by DeployEase."""

    __tablename__ = "applications"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    app_name = db.Column(db.String(120), nullable=False, unique=True, index=True)
    app_version = db.Column(db.String(32), nullable=False, default="1.0.0")
    description = db.Column(db.Text, nullable=True)
    source_type = db.Column(
        db.Enum("zip_upload", "github", name="app_source_type_enum"),
        nullable=False,
        default="github",
    )
    repository_url = db.Column(db.Text, nullable=True)
    branch_name = db.Column(db.String(120), nullable=False, default="main")
    deployment_type = db.Column(
        db.Enum(
            "static_html",
            "php",
            "laravel",
            "flask",
            "django",
            "nodejs",
            "wordpress",
            name="app_deploy_type_enum",
        ),
        nullable=False,
    )
    template_id = db.Column(
        db.Integer, db.ForeignKey("deployment_templates.id"), nullable=False
    )
    web_server = db.Column(
        db.Enum("apache", "nginx", name="app_web_server_enum"),
        nullable=False,
        default="nginx",
    )
    aws_account_record_id = db.Column(
        db.Integer, db.ForeignKey("aws_accounts.id"), nullable=True
    )
    environment_type = db.Column(
        db.Enum("development", "testing", "production", name="app_env_type_enum"),
        nullable=False,
        default="development",
    )
    application_port = db.Column(db.Integer, nullable=True)
    entry_point = db.Column(db.String(255), nullable=True)
    health_check_path = db.Column(db.String(255), nullable=False, default="/")
    health_check_interval_sec = db.Column(db.Integer, nullable=False, default=60)
    monthly_budget_usd = db.Column(db.Numeric(10, 2), nullable=True)
    current_status = db.Column(
        db.Enum(
            "Registered",
            "Not Deployed",
            "Deploying",
            "Running",
            "Failed",
            "Stopped",
            "Restarting",
            "Destroyed",
            name="app_current_status_enum",
        ),
        nullable=False,
        default="Registered",
        index=True,
    )
    active_deployment_id = db.Column(db.Integer, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    creator = db.relationship("User", back_populates="applications")
    template = db.relationship("DeploymentTemplate")
    github_connection = db.relationship(
        "GitHubConnection", uselist=False, back_populates="application"
    )
    deployments = db.relationship(
        "Deployment", back_populates="application", lazy="dynamic"
    )
    env_variables = db.relationship(
        "EnvironmentConfiguration", back_populates="application", lazy="dynamic"
    )


class GitHubConnection(db.Model):
    """GitHub repository integration metadata and encrypted PAT storage."""

    __tablename__ = "github_connections"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer,
        db.ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    repo_owner = db.Column(db.String(120), nullable=False)
    repo_name = db.Column(db.String(120), nullable=False)
    is_private = db.Column(db.Boolean, nullable=False, default=False)
    encrypted_token = db.Column(db.Text, nullable=True)
    connection_status = db.Column(
        db.Enum("connected", "error", "unverified", name="gh_conn_status_enum"),
        nullable=False,
        default="unverified",
    )
    last_verified_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    application = db.relationship("Application", back_populates="github_connection")


class EnvironmentConfiguration(db.Model):
    """Encrypted per-application environment variables."""

    __tablename__ = "environment_configurations"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    application_id = db.Column(
        db.Integer,
        db.ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    variable_name = db.Column(db.String(128), nullable=False)
    encrypted_value = db.Column(db.Text, nullable=False)
    is_sensitive = db.Column(db.Boolean, nullable=False, default=True)
    updated_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    application = db.relationship("Application", back_populates="env_variables")

    __table_args__ = (
        db.UniqueConstraint("application_id", "variable_name", name="uq_app_env_var"),
    )
