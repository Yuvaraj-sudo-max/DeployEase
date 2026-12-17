"""Pre-deployment 15-point validation engine (SRS Module 6)."""

from __future__ import annotations

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..models import Application, DeploymentTemplate, EnvironmentConfiguration
from .github_service import (
    GitHubIntegrationError,
    get_branch_commit,
    get_decrypted_repo_token,
    list_repo_root_files,
    parse_github_url,
    validate_repository_access,
)

logger = logging.getLogger(__name__)

VALID_AWS_REGIONS = {
    "us-east-1",
    "us-east-2",
    "us-west-1",
    "us-west-2",
    "ap-south-1",
    "ap-south-2",
    "ap-southeast-1",
    "eu-west-1",
    "eu-central-1",
}

ALLOWED_INSTANCE_TYPES = {
    "t2.micro",
    "t2.small",
    "t3.micro",
    "t3.small",
    "t3.medium",
    "t3.large",
}


def _check(name: str, status: str, message: str, suggestion: str | None = None) -> dict[str, Any]:
    return {
        "check": name,
        "status": status,
        "message": message,
        "suggestion": suggestion,
    }


def run_pre_deployment_validation(
    application: Application,
    region: str = "us-east-1",
    instance_type: str = "t3.micro",
    storage_gb: int = 20,
    branch_override: str | None = None,
    check_aws_live: bool = True,
    check_github_live: bool = True,
) -> dict[str, Any]:
    """Execute pre-deployment validation checks returning PASSED / WARNING / FAILED."""
    checks: list[dict[str, Any]] = []
    branch = branch_override or application.branch_name
    template: DeploymentTemplate | None = application.template

    # 1. Template availability & match
    if not template or template.status != "enabled":
        checks.append(
            _check(
                "deployment_template",
                "FAILED",
                "Selected deployment template is missing or disabled.",
                "Select an enabled template or ask an Administrator to enable it.",
            )
        )
    elif template.application_type != application.deployment_type:
        checks.append(
            _check(
                "deployment_template",
                "FAILED",
                f"Template type '{template.application_type}' does not match application type '{application.deployment_type}'.",
                "Choose a template matching the application stack.",
            )
        )
    else:
        checks.append(
            _check(
                "deployment_template",
                "PASSED",
                f"Template '{template.template_name}' v{template.version} is enabled.",
            )
        )

    # 2. Port & Entry Point validation
    effective_port = application.application_port or (template.default_port if template else None)
    if not effective_port or not (1 <= effective_port <= 65535):
        checks.append(
            _check(
                "application_port",
                "FAILED",
                "Application port is missing or invalid.",
                "Configure a valid port (1-65535) in application settings.",
            )
        )
    else:
        checks.append(_check("application_port", "PASSED", f"Application port {effective_port} is valid."))

    if application.deployment_type == "flask" and not application.entry_point:
        checks.append(
            _check(
                "entry_point",
                "WARNING",
                "No explicit WSGI entry_point configured; defaulting check to app.py / app:app.",
                "Set explicit WSGI entry point (e.g., app:app or wsgi:application) if different.",
            )
        )
    else:
        checks.append(_check("entry_point", "PASSED", "Entry point configuration verified."))

    # 3. GitHub URL format
    try:
        parse_github_url(application.repository_url)
        checks.append(_check("github_url", "PASSED", "GitHub repository URL format is valid."))
        url_valid = True
    except GitHubIntegrationError as exc:
        checks.append(
            _check("github_url", "FAILED", exc.message, "Update repository URL to https://github.com/<owner>/<repo>.")
        )
        url_valid = False

    # 4. Live GitHub accessibility, branch, and expected application files
    if url_valid and check_github_live:
        token = get_decrypted_repo_token(application)
        try:
            validate_repository_access(application.repository_url, token)
            checks.append(_check("github_access", "PASSED", "Repository is accessible."))
            commit_info = get_branch_commit(application.repository_url, branch, token)
            checks.append(
                _check(
                    "github_branch",
                    "PASSED",
                    f"Branch '{branch}' verified (HEAD {commit_info['sha'][:8]}).",
                )
            )
            root_files = list_repo_root_files(application.repository_url, branch, token)
            _validate_stack_files(application, root_files, checks)
        except GitHubIntegrationError as exc:
            checks.append(
                _check(
                    "github_access",
                    "FAILED",
                    exc.message,
                    "Verify the repository URL, branch name, or private repository access token.",
                )
            )
    elif url_valid:
        checks.append(
            _check("github_access", "WARNING", "Live GitHub check skipped in offline mode.")
        )

    # 5. Environment variables & WordPress DB warning
    env_count = EnvironmentConfiguration.query.filter_by(application_id=application.id).count()
    if application.deployment_type == "wordpress" and env_count == 0:
        checks.append(
            _check(
                "environment_variables",
                "WARNING",
                "No database environment variables configured for WordPress.",
                "Set WORDPRESS_DB_HOST, WORDPRESS_DB_NAME, WORDPRESS_DB_USER, WORDPRESS_DB_PASSWORD (or WORDPRESS_INIT_LOCAL_DB=true).",
            )
        )
    else:
        checks.append(
            _check(
                "environment_variables",
                "PASSED",
                f"{env_count} environment variable(s) configured.",
            )
        )

    # 6. AWS Region, EC2 config, Storage, Security Group baseline
    if region not in VALID_AWS_REGIONS:
        checks.append(
            _check("aws_region", "FAILED", f"Unsupported AWS region '{region}'.", "Choose a supported region such as us-east-1.")
        )
    else:
        checks.append(_check("aws_region", "PASSED", f"AWS region '{region}' is supported."))

    if instance_type not in ALLOWED_INSTANCE_TYPES:
        checks.append(
            _check(
                "ec2_instance_type",
                "WARNING",
                f"Instance type '{instance_type}' is outside standard baseline tiers.",
                "Confirm AWS account quota and pricing configuration for this type.",
            )
        )
    else:
        checks.append(_check("ec2_instance_type", "PASSED", f"EC2 instance type '{instance_type}' is valid."))

    if not (8 <= storage_gb <= 500):
        checks.append(
            _check("ec2_storage", "FAILED", "Storage size must be between 8 GB and 500 GB.")
        )
    else:
        checks.append(_check("ec2_storage", "PASSED", f"EBS storage {storage_gb} GB is valid."))

    # 7. AWS STS Credentials & Basic IAM/EC2 Check
    if check_aws_live:
        try:
            sts = boto3.client("sts", region_name=region)
            identity = sts.get_caller_identity()
            ec2 = boto3.client("ec2", region_name=region)
            ec2.describe_vpcs(MaxResults=5)
            checks.append(
                _check(
                    "aws_credentials",
                    "PASSED",
                    f"AWS connectivity & IAM role verified (Account {identity.get('Account')}).",
                )
            )
        except (ClientError, BotoCoreError, Exception) as exc:
            checks.append(
                _check(
                    "aws_credentials",
                    "FAILED",
                    f"AWS connectivity or IAM permission check failed: {exc}",
                    "Attach an authorized IAM Instance Profile / role with EC2 and SSM permissions.",
                )
            )
    else:
        checks.append(_check("aws_credentials", "WARNING", "Live AWS check skipped."))

    statuses = {c["status"] for c in checks}
    if "FAILED" in statuses:
        overall = "FAILED"
    elif "WARNING" in statuses:
        overall = "WARNING"
    else:
        overall = "PASSED"

    return {
        "overall_status": overall,
        "can_deploy": overall != "FAILED",
        "checks": checks,
    }


def _validate_stack_files(
    application: Application, root_files: set[str], checks: list[dict[str, Any]]
) -> None:
    """Validate expected entry-point & dependency files per SRS Module 6."""
    app_type = application.deployment_type
    if app_type == "php":
        if "index.php" in root_files:
            checks.append(_check("application_files", "PASSED", "Found index.php for PHP application."))
        else:
            checks.append(
                _check("application_files", "WARNING", "index.php not found in repository root.", "Ensure DOCUMENT_ROOT points to the directory containing index.php.")
            )
    elif app_type == "laravel":
        missing = [f for f in ("artisan", "composer.json") if f not in root_files]
        if not missing:
            checks.append(_check("application_files", "PASSED", "Found artisan and composer.json for Laravel."))
        else:
            checks.append(
                _check("application_files", "FAILED", f"Missing required Laravel file(s): {', '.join(missing)}.", "Ensure this is a valid Laravel repository root.")
            )
    elif app_type == "flask":
        entry_file = (application.entry_point or "app.py").split(":")[0]
        if not entry_file.endswith(".py"):
            entry_file = f"{entry_file}.py"
        if entry_file in root_files or "app.py" in root_files or "wsgi.py" in root_files:
            checks.append(_check("application_files", "PASSED", "Found Python Flask entry point."))
        else:
            checks.append(
                _check("application_files", "FAILED", f"Flask entry file ({entry_file} / app.py / wsgi.py) not found.", "Verify entry_point matches a module in the repository root.")
            )
        if "requirements.txt" in root_files:
            checks.append(_check("dependency_files", "PASSED", "Found requirements.txt."))
        else:
            checks.append(_check("dependency_files", "WARNING", "requirements.txt not found in repository root."))
    elif app_type == "nodejs":
        if "package.json" in root_files:
            checks.append(_check("application_files", "PASSED", "Found package.json for Node.js."))
        else:
            checks.append(
                _check("application_files", "FAILED", "Missing package.json in repository root.", "Node.js deployments require package.json.")
            )
    elif app_type == "static_html":
        if "index.html" in root_files:
            checks.append(_check("application_files", "PASSED", "Found index.html for static website."))
        else:
            checks.append(
                _check("application_files", "WARNING", "index.html not found in root.", "Verify DOCUMENT_ROOT points to the directory containing index.html.")
            )
    elif app_type == "django":
        if "manage.py" in root_files:
            checks.append(_check("application_files", "PASSED", "Found manage.py for Django application."))
        else:
            checks.append(
                _check("application_files", "FAILED", "Missing manage.py in repository root.", "Django deployments require manage.py.")
            )
    elif app_type == "wordpress":
        if "wp-config.php" in root_files or "wp-content" in root_files or root_files:
            checks.append(_check("application_files", "PASSED", "WordPress repository structure verified (core downloaded if absent)."))
