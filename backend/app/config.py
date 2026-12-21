"""Environment-specific configuration classes for DeployEase."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

# Load .env before BaseConfig class attributes evaluate os.environ
if "PYTEST_CURRENT_TEST" not in os.environ:
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")


class BaseConfig:
    """Base configuration shared across all environments."""

    APP_NAME: str = "DeployEase"
    SECRET_KEY: str = os.environ.get("SECRET_KEY", "dev-only-insecure-secret-key-change-me")
    DEPLOYEASE_MASTER_KEY: str = os.environ.get("DEPLOYEASE_MASTER_KEY", "")

    SQLALCHEMY_DATABASE_URI: str = os.environ.get(
        "DATABASE_URL",
        "mysql+pymysql://deployease_user:change_me@127.0.0.1:3306/deployease",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS: bool = False
    SQLALCHEMY_ENGINE_OPTIONS: dict = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
    }

    # Session & Cookie Hardening
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    SESSION_COOKIE_SECURE: bool = os.environ.get("SESSION_COOKIE_SECURE", "False").lower() == "true"
    REMEMBER_COOKIE_HTTPONLY: bool = True
    REMEMBER_COOKIE_DURATION: timedelta = timedelta(hours=12)
    PERMANENT_SESSION_LIFETIME: timedelta = timedelta(hours=12)

    # CSRF & Rate Limiting
    WTF_CSRF_ENABLED: bool = os.environ.get("WTF_CSRF_ENABLED", "True").lower() == "true"
    WTF_CSRF_TIME_LIMIT: int = 3600
    RATELIMIT_STORAGE_URI: str = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED: bool = True

    # AWS & Control Plane Identity
    AWS_DEFAULT_REGION: str = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    WORKLOAD_IAM_INSTANCE_PROFILE: str = os.environ.get(
        "WORKLOAD_IAM_INSTANCE_PROFILE", "DeployEase-Workload-Profile"
    )
    CONTROL_PLANE_INSTANCE_ID: str = os.environ.get("CONTROL_PLANE_INSTANCE_ID", "")
    ALLOWED_SSH_CIDR: str = os.environ.get("ALLOWED_SSH_CIDR", "")

    # S3 Artifact Storage & Upload Limits (Section 7)
    ARTIFACT_S3_BUCKET: str = os.environ.get("ARTIFACT_S3_BUCKET", "")
    MAX_UPLOAD_MB: int = int(os.environ.get("MAX_UPLOAD_MB", "50"))
    MAX_CONTENT_LENGTH: int = int(os.environ.get("MAX_UPLOAD_MB", "50")) * 1024 * 1024
    MAX_ARCHIVE_ENTRIES: int = int(os.environ.get("MAX_ARCHIVE_ENTRIES", "20000"))
    MAX_RAW_ARCHIVE_ENTRIES: int = int(os.environ.get("MAX_RAW_ARCHIVE_ENTRIES", "100000"))
    ALLOWED_ARCHIVE_EXTENSIONS: tuple[str, ...] = (".zip",)
    PRESIGNED_URL_EXPIRY_SECONDS: int = int(os.environ.get("PRESIGNED_URL_EXPIRY_SECONDS", "900"))
    ARTIFACT_RETENTION_DAYS: int = int(os.environ.get("ARTIFACT_RETENTION_DAYS", "30"))

    # Account Limits & Cost Guardrails (Section 16)
    MAX_ACTIVE_INSTANCES_PER_USER: int = int(os.environ.get("MAX_ACTIVE_INSTANCES_PER_USER", "10"))
    MAX_MONTHLY_SPEND_LIMIT_USD: float = float(os.environ.get("MAX_MONTHLY_SPEND_LIMIT_USD", "250.0"))

    # Worker & Monitoring Defaults
    HEALTH_CHECK_DEFAULT_INTERVAL: int = int(os.environ.get("HEALTH_CHECK_DEFAULT_INTERVAL", "60"))
    WORKER_POLL_INTERVAL: int = int(os.environ.get("WORKER_POLL_INTERVAL", "3"))
    JOB_LEASE_SECONDS: int = int(os.environ.get("JOB_LEASE_SECONDS", "300"))
    LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO")


class DevelopmentConfig(BaseConfig):
    """Local development configuration."""

    FLASK_ENV: str = "development"
    DEBUG: bool = True
    TESTING: bool = False
    SESSION_COOKIE_SECURE: bool = False


class TestingConfig(BaseConfig):
    """Automated test suite configuration."""

    FLASK_ENV: str = "testing"
    DEBUG: bool = False
    TESTING: bool = True
    WTF_CSRF_ENABLED: bool = False
    RATELIMIT_ENABLED: bool = False
    SQLALCHEMY_DATABASE_URI: str = os.environ.get(
        "TEST_DATABASE_URL", "sqlite:///:memory:"
    )
    SQLALCHEMY_ENGINE_OPTIONS: dict = {}
    SECRET_KEY: str = "test-secret-key-for-pytest-only-32-bytes"
    DEPLOYEASE_MASTER_KEY: str = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
    ARTIFACT_S3_BUCKET: str = ""
    AWS_DEFAULT_REGION: str = "us-east-1"


class ProductionConfig(BaseConfig):
    """Hardened production configuration for AWS EC2 hosting."""

    FLASK_ENV: str = "production"
    DEBUG: bool = False
    TESTING: bool = False
    SESSION_COOKIE_SECURE: bool = True
    REMEMBER_COOKIE_SECURE: bool = True
    WTF_CSRF_ENABLED: bool = True

    @classmethod
    def validate_production_secrets(cls) -> None:
        """Fail fast if required production secrets are missing or insecure."""
        secret_key = os.environ.get("SECRET_KEY", "")
        master_key = os.environ.get("DEPLOYEASE_MASTER_KEY", "")
        db_url = os.environ.get("DATABASE_URL", "")
        if not secret_key or "insecure" in secret_key or len(secret_key) < 32:
            raise RuntimeError("Production requires a strong SECRET_KEY (>= 32 chars).")
        if not master_key:
            raise RuntimeError("Production requires DEPLOYEASE_MASTER_KEY to be set.")
        if not db_url or "change_me" in db_url:
            raise RuntimeError("Production requires a valid DATABASE_URL.")


CONFIG_MAP: dict[str, type[BaseConfig]] = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}
