"""AWS IAM authorization, STS verification, and Cross-Account AssumeRole service (Section 6)."""

from __future__ import annotations

import re
import secrets
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..extensions import db
from ..models import AwsAccount, AwsRoleConnection
from ..models.base import utcnow
from .audit_service import log_activity

ACCOUNT_ID_RE = re.compile(r"^\d{12}$")
ROLE_ARN_RE = re.compile(r"^arn:aws:iam::(\d{12}):role/([A-Za-z0-9+=,.@_/-]+)$")


class AwsIamError(Exception):
    """Domain exception for AWS IAM authorization failures."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def validate_role_arn(role_arn: str, expected_account_id: str) -> str:
    """Validate IAM Role ARN format and verify it belongs to expected_account_id."""
    cleaned = (role_arn or "").strip()
    match = ROLE_ARN_RE.match(cleaned)
    if not match:
        raise AwsIamError(
            "INVALID_ROLE_ARN",
            "Role ARN must match arn:aws:iam::<12-digit-account>:role/<role-name>.",
            422,
        )
    if match.group(1) != expected_account_id:
        raise AwsIamError(
            "ACCOUNT_ARN_MISMATCH",
            "Role ARN account ID does not match the provided AWS Account ID.",
            422,
        )
    return cleaned


def create_aws_account_connection(
    user_id: int,
    account_name: str,
    aws_account_id: str,
    connection_type: str = "cross_account_role",
    default_region: str = "us-east-1",
    role_arn: str | None = None,
    external_id: str | None = None,
    max_instances: int = 10,
    monthly_spending_limit_usd: float = 250.0,
) -> AwsAccount:
    """Register an AWS account connection (instance_profile or cross_account_role)."""
    acct_id = (aws_account_id or "").strip()
    if not ACCOUNT_ID_RE.match(acct_id):
        raise AwsIamError("INVALID_ACCOUNT_ID", "AWS Account ID must be 12 digits.", 422)

    if connection_type not in ("instance_profile", "cross_account_role"):
        raise AwsIamError("INVALID_CONNECTION_TYPE", "Unsupported AWS connection type.", 422)

    cleaned_role_arn = None
    if connection_type == "cross_account_role":
        if not role_arn:
            raise AwsIamError("MISSING_ROLE_ARN", "role_arn is required for cross-account connections.", 422)
        cleaned_role_arn = validate_role_arn(role_arn, acct_id)

    account = AwsAccount(
        user_id=user_id,
        account_name=account_name.strip(),
        aws_account_id=acct_id,
        connection_type=connection_type,
        default_region=default_region.strip(),
        status="unverified",
        max_instances=max_instances,
        monthly_spending_limit_usd=monthly_spending_limit_usd,
    )
    db.session.add(account)
    db.session.flush()

    if connection_type == "cross_account_role":
        ext_id = (external_id or "").strip() or f"de-{secrets.token_urlsafe(18)}"
        db.session.add(
            AwsRoleConnection(
                aws_account_record_id=account.id,
                role_arn=cleaned_role_arn,
                external_id=ext_id,
                connection_status="pending",
            )
        )

    log_activity(
        activity=f"Registered AWS account connection '{account.account_name}' ({acct_id})",
        activity_type="iam",
        user_id=user_id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return account


def get_boto3_session_for_account(
    aws_account: AwsAccount | None, region: str = "us-east-1"
) -> boto3.Session:
    """Return a Boto3 Session using either default instance profile or STS AssumeRole."""
    if not aws_account or aws_account.connection_type == "instance_profile":
        return boto3.Session(region_name=region)

    role_conn = AwsRoleConnection.query.filter_by(
        aws_account_record_id=aws_account.id
    ).first()
    if not role_conn:
        raise AwsIamError(
            "MISSING_ROLE_CONNECTION",
            "No cross-account IAM role metadata found for this AWS account.",
            400,
        )

    try:
        sts = boto3.client("sts", region_name=region)
        assumed = sts.assume_role(
            RoleArn=role_conn.role_arn,
            RoleSessionName=f"deployease-acct-{aws_account.id}",
            ExternalId=role_conn.external_id,
            DurationSeconds=900,
        )
        creds = assumed["Credentials"]
        return boto3.Session(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            region_name=region,
        )
    except (ClientError, BotoCoreError) as exc:
        raise AwsIamError("ASSUME_ROLE_FAILED", f"STS AssumeRole failed: {exc}", 403) from exc


def verify_aws_account_connection(aws_account: AwsAccount, user_id: int) -> dict[str, Any]:
    """Verify STS identity and minimal EC2/VPC permissions for an AWS account connection."""
    role_conn = AwsRoleConnection.query.filter_by(
        aws_account_record_id=aws_account.id
    ).first()
    verified_perms: dict[str, bool] = {"sts": False, "ec2_describe": False, "ssm_describe": False}

    try:
        session = get_boto3_session_for_account(aws_account, region=aws_account.default_region)
        sts = session.client("sts")
        identity = sts.get_caller_identity()
        verified_perms["sts"] = True

        actual_account = identity.get("Account")
        if actual_account != aws_account.aws_account_id:
            raise AwsIamError(
                "ACCOUNT_ID_MISMATCH",
                f"STS returned account {actual_account}, expected {aws_account.aws_account_id}.",
                403,
            )

        ec2 = session.client("ec2")
        ec2.describe_regions()
        ec2.describe_vpcs(MaxResults=5)
        verified_perms["ec2_describe"] = True

        try:
            ssm = session.client("ssm")
            ssm.describe_parameters(MaxResults=5)
            verified_perms["ssm_describe"] = True
        except (ClientError, BotoCoreError, NotImplementedError):
            verified_perms["ssm_describe"] = False

        now = utcnow()
        aws_account.status = "active"
        aws_account.last_verified_at = now
        if role_conn:
            role_conn.connection_status = "connected"
            role_conn.last_assumed_at = now
            role_conn.verified_permissions_json = verified_perms
            role_conn.last_error = None

        log_activity(
            activity=f"Verified AWS account {aws_account.aws_account_id} ({aws_account.connection_type})",
            activity_type="iam",
            user_id=user_id,
            status="SUCCESS",
            commit=False,
        )
        db.session.commit()
        return {
            "account_id": actual_account,
            "arn": identity.get("Arn"),
            "status": aws_account.status,
            "verified_permissions": verified_perms,
        }
    except (AwsIamError, ClientError, BotoCoreError) as exc:
        msg = exc.message if isinstance(exc, AwsIamError) else str(exc)
        aws_account.status = "error"
        if role_conn:
            role_conn.connection_status = "failed"
            role_conn.last_error = msg
        db.session.commit()
        if isinstance(exc, AwsIamError):
            raise
        raise AwsIamError("AWS_VERIFICATION_FAILED", f"AWS IAM verification failed: {msg}", 403) from exc
