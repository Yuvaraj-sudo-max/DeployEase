"""Pydantic validation schemas for Applications, GitHub, Templates, Env Vars, Deployments, Schedules."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

APP_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,80}$")
ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,120}$")
BRANCH_RE = re.compile(r"^[a-zA-Z0-9._/\-]{1,120}$")


class ApplicationCreateRequest(BaseModel):
    app_name: str = Field(..., min_length=2, max_length=80)
    app_version: str = Field(default="1.0.0", min_length=1, max_length=32)
    description: str | None = Field(default="", max_length=2000)
    source_type: str = Field(default="github", pattern="^(zip_upload|github)$")
    repository_url: str | None = Field(default=None, max_length=500)
    branch_name: str = Field(default="main", min_length=1, max_length=120)
    deployment_type: str = Field(
        ..., pattern="^(static_html|php|laravel|flask|django|nodejs|wordpress)$"
    )
    template_id: int = Field(..., ge=1)
    web_server: str = Field(default="nginx", pattern="^(apache|nginx)$")
    environment_type: str = Field(
        default="development", pattern="^(development|testing|production)$"
    )
    application_port: int | None = Field(default=None, ge=1, le=65535)
    entry_point: str | None = Field(default=None, max_length=255)
    health_check_path: str = Field(default="/", max_length=255)
    health_check_interval_sec: int = Field(default=60, ge=30, le=300)
    monthly_budget_usd: float | None = Field(default=None, ge=0.0, le=100000.0)

    @field_validator("app_name")
    @classmethod
    def check_app_name(cls, v: str) -> str:
        val = v.strip()
        if not APP_NAME_RE.match(val):
            raise ValueError(
                "app_name must start with alphanumeric and use only letters, digits, '-' or '_'."
            )
        return val

    @field_validator("branch_name")
    @classmethod
    def check_branch(cls, v: str) -> str:
        val = v.strip()
        if not BRANCH_RE.match(val) or ".." in val:
            raise ValueError("Invalid Git branch name.")
        return val

    @field_validator("health_check_path")
    @classmethod
    def check_health_path(cls, v: str) -> str:
        val = (v or "/").strip()
        if not val.startswith("/"):
            val = "/" + val
        if any(c in val for c in (" ", "\n", "\r", ";", "|", "&")):
            raise ValueError("Invalid health_check_path.")
        return val


class ApplicationUpdateRequest(BaseModel):
    description: str | None = Field(default=None, max_length=2000)
    repository_url: str | None = Field(default=None, min_length=19, max_length=500)
    branch_name: str | None = Field(default=None, min_length=1, max_length=120)
    template_id: int | None = Field(default=None, ge=1)
    environment_type: str | None = Field(
        default=None, pattern="^(development|testing|production)$"
    )
    application_port: int | None = Field(default=None, ge=1, le=65535)
    entry_point: str | None = Field(default=None, max_length=255)
    health_check_path: str | None = Field(default=None, max_length=255)
    health_check_interval_sec: int | None = Field(default=None, ge=30, le=300)
    monthly_budget_usd: float | None = Field(default=None, ge=0.0, le=100000.0)


class GitHubConnectRequest(BaseModel):
    repository_url: str = Field(..., min_length=19, max_length=500)
    access_token: str | None = Field(default=None, max_length=500)
    is_private: bool = False


class TemplateCreateRequest(BaseModel):
    template_name: str = Field(..., min_length=2, max_length=120)
    application_type: str = Field(
        ..., pattern="^(static_html|php|laravel|flask|django|nodejs|wordpress)$"
    )
    description: str = Field(default="", max_length=2000)
    script_path: str = Field(..., min_length=5, max_length=255)
    default_port: int = Field(default=80, ge=1, le=65535)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    config_schema_json: dict | None = None


class TemplateUpdateRequest(BaseModel):
    template_name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    default_port: int | None = Field(default=None, ge=1, le=65535)
    version: str | None = Field(default=None, min_length=1, max_length=32)
    config_schema_json: dict | None = None


class EnvVarItemRequest(BaseModel):
    variable_name: str = Field(..., min_length=1, max_length=120)
    variable_value: str = Field(..., max_length=8000)
    is_sensitive: bool = True

    @field_validator("variable_name")
    @classmethod
    def check_var_name(cls, v: str) -> str:
        val = v.strip()
        if not ENV_VAR_RE.match(val):
            raise ValueError(
                "Environment variable names must match ^[A-Z_][A-Z0-9_]*$."
            )
        return val


class DeployTriggerRequest(BaseModel):
    region: str = Field(default="us-east-1", min_length=5, max_length=32)
    instance_type: str = Field(default="t3.micro", min_length=4, max_length=32)
    storage_gb: int = Field(default=20, ge=8, le=500)
    branch: str | None = Field(default=None, max_length=120)
    ami_id: str | None = Field(default=None, max_length=64)
    ssh_fallback: bool = False
    allocate_elastic_ip: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)


class RollbackTriggerRequest(BaseModel):
    target_deployment_id: int = Field(..., ge=1)
    confirm: bool = False


class ScheduleCreateRequest(BaseModel):
    application_id: int = Field(..., ge=1)
    task_type: str = Field(..., pattern="^(start|stop)$")
    schedule_mode: str = Field(
        default="once", pattern="^(once|daily|weekdays|weekly)$"
    )
    scheduled_date: str | None = None
    scheduled_time: str = Field(..., pattern=r"^\d{2}:\d{2}(:\d{2})?$")
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    authorize_production: bool = False


class DestroyEnvironmentRequest(BaseModel):
    confirm: bool = False
    confirm_app_name: str | None = None
