"""AWS IAM account & cross-account AssumeRole API blueprint (Section 6)."""

from __future__ import annotations

from flask import Blueprint, current_app, request
from flask_login import current_user, login_required
from pydantic import BaseModel, Field

from ..extensions import db
from ..models import AwsAccount, AwsCredentialSession, AwsRoleConnection
from ..services.aws_iam_service import (
    AwsIamError,
    create_aws_account_connection,
    refresh_aws_credential_snapshot,
    revoke_aws_credential_session,
    sign_in_with_aws_credentials,
    verify_aws_account_connection,
)
from ..utils.responses import api_error, api_success

aws_accounts_api_bp = Blueprint(
    "aws_accounts_api", __name__, url_prefix="/api/v1/aws-accounts"
)


class AwsAccountCreateRequest(BaseModel):
    account_name: str = Field(..., min_length=2, max_length=120)
    aws_account_id: str = Field(..., min_length=12, max_length=12)
    connection_type: str = Field(
        default="cross_account_role", pattern="^(instance_profile|cross_account_role)$"
    )
    default_region: str = Field(default="us-east-1", min_length=5, max_length=32)
    role_arn: str | None = Field(default=None, max_length=255)
    external_id: str | None = Field(default=None, max_length=128)
    max_instances: int = Field(default=10, ge=1, le=200)
    monthly_spending_limit_usd: float = Field(default=250.0, ge=1.0, le=100000.0)


def _serialize_account(acct: AwsAccount) -> dict:
    role_conn = AwsRoleConnection.query.filter_by(aws_account_record_id=acct.id).first()
    cred_sess = AwsCredentialSession.query.filter_by(
        aws_account_record_id=acct.id, is_active=True
    ).first()
    return {
        "id": acct.id,
        "account_name": acct.account_name,
        "aws_account_id": acct.aws_account_id,
        "connection_type": acct.connection_type,
        "auth_method": "iam_credentials" if cred_sess else acct.connection_type,
        "default_region": acct.default_region,
        "status": acct.status,
        "max_instances": acct.max_instances,
        "monthly_spending_limit_usd": float(acct.monthly_spending_limit_usd),
        "last_verified_at": acct.last_verified_at.isoformat() if acct.last_verified_at else None,
        "role_connection": (
            {
                "role_arn": role_conn.role_arn,
                "external_id": role_conn.external_id,
                "connection_status": role_conn.connection_status,
                "verified_permissions": role_conn.verified_permissions_json,
                "last_error": role_conn.last_error,
            }
            if role_conn
            else None
        ),
        "credential_session": (
            {
                "access_key_id_masked": cred_sess.access_key_id_masked,
                "caller_arn": cred_sess.caller_arn,
                "caller_user_id": cred_sess.caller_user_id,
                "principal_type": cred_sess.principal_type,
                "artifact_s3_bucket": cred_sess.artifact_s3_bucket,
                "discovered_regions": cred_sess.discovered_regions_json or [],
                "discovered_buckets": cred_sess.discovered_buckets_json or [],
                "ec2_summary": cred_sess.discovered_ec2_summary_json or {},
                "verified_permissions": cred_sess.verified_permissions_json or {},
                "last_fetched_at": (
                    cred_sess.last_fetched_at.isoformat() if cred_sess.last_fetched_at else None
                ),
            }
            if cred_sess
            else None
        ),
    }


class AwsCredentialLoginRequest(BaseModel):
    access_key_id: str = Field(..., min_length=16, max_length=64)
    secret_access_key: str = Field(..., min_length=16, max_length=256)
    session_token: str | None = Field(default=None, max_length=4096)
    default_region: str = Field(default="us-east-1", min_length=5, max_length=32)
    account_name: str | None = Field(default=None, max_length=120)
    artifact_s3_bucket: str | None = Field(default=None, max_length=128)
    auto_create_s3_bucket: bool = True
    max_instances: int = Field(default=10, ge=1, le=200)
    monthly_spending_limit_usd: float = Field(default=250.0, ge=1.0, le=100000.0)


@aws_accounts_api_bp.post("/login")
@login_required
def login_aws_account():
    """Sign in directly using AWS IAM Access Keys, verify via STS, and fetch live AWS details."""
    payload = AwsCredentialLoginRequest.model_validate(request.get_json(silent=True) or {})
    try:
        acct, snapshot = sign_in_with_aws_credentials(
            user_id=current_user.id,
            access_key_id=payload.access_key_id,
            secret_access_key=payload.secret_access_key,
            session_token=payload.session_token,
            default_region=payload.default_region,
            account_name=payload.account_name,
            artifact_s3_bucket=payload.artifact_s3_bucket,
            auto_create_s3_bucket=payload.auto_create_s3_bucket,
            max_instances=payload.max_instances,
            monthly_spending_limit_usd=payload.monthly_spending_limit_usd,
        )
        return api_success(
            {
                "account": _serialize_account(acct),
                "snapshot": snapshot,
            },
            status_code=201,
        )
    except AwsIamError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@aws_accounts_api_bp.post("/<int:account_record_id>/fetch")
@login_required
def fetch_aws_account_details(account_record_id: int):
    """Re-fetch live STS identity, accessible regions, S3 buckets, and EC2 counts."""
    acct = db.session.get(AwsAccount, account_record_id)
    if not acct:
        return api_error("NOT_FOUND", "AWS account connection not found.", 404)
    if not current_user.is_admin and acct.user_id != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    try:
        snapshot = refresh_aws_credential_snapshot(acct, current_user.id)
        return api_success({"snapshot": snapshot, "account": _serialize_account(acct)})
    except AwsIamError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@aws_accounts_api_bp.post("/<int:account_record_id>/logout")
@login_required
def logout_aws_account(account_record_id: int):
    """Sign out of an AWS key connection and delete encrypted keys from session storage."""
    acct = db.session.get(AwsAccount, account_record_id)
    if not acct:
        return api_error("NOT_FOUND", "AWS account connection not found.", 404)
    if not current_user.is_admin and acct.user_id != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    revoke_aws_credential_session(acct, current_user.id)
    return api_success(
        {"message": "Signed out of AWS account credentials.", "account": _serialize_account(acct)}
    )


@aws_accounts_api_bp.get("/active-env")
@login_required
def active_env_status():
    """Return non-sensitive metadata about environment AWS config (never returning raw keys)."""
    import os

    env_ak = (os.environ.get("AWS_ACCESS_KEY_ID") or "").strip()
    masked = f"{env_ak[:4]}{'*' * max(0, len(env_ak) - 8)}{env_ak[-4:]}" if len(env_ak) > 8 else None
    return api_success(
        {
            "env_credentials_present": bool(env_ak and os.environ.get("AWS_SECRET_ACCESS_KEY")),
            "env_access_key_masked": masked,
            "default_region": current_app.config.get("AWS_DEFAULT_REGION", "us-east-1"),
            "configured_s3_bucket": (current_app.config.get("ARTIFACT_S3_BUCKET") or "").strip() or None,
        }
    )


@aws_accounts_api_bp.get("")
@login_required
def list_aws_accounts():
    """List authorized AWS account connections."""
    query = AwsAccount.query
    if not current_user.is_admin:
        query = query.filter_by(user_id=current_user.id)
    accounts = query.order_by(AwsAccount.created_at.desc()).all()
    return api_success({"accounts": [_serialize_account(a) for a in accounts]})


@aws_accounts_api_bp.post("")
@login_required
def create_aws_account():
    """Register a same-account instance profile or cross-account AssumeRole connection."""
    payload = AwsAccountCreateRequest.model_validate(request.get_json(silent=True) or {})
    try:
        acct = create_aws_account_connection(
            user_id=current_user.id,
            account_name=payload.account_name,
            aws_account_id=payload.aws_account_id,
            connection_type=payload.connection_type,
            default_region=payload.default_region,
            role_arn=payload.role_arn,
            external_id=payload.external_id,
            max_instances=payload.max_instances,
            monthly_spending_limit_usd=payload.monthly_spending_limit_usd,
        )
        return api_success({"account": _serialize_account(acct)}, status_code=201)
    except AwsIamError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@aws_accounts_api_bp.post("/<int:account_record_id>/verify")
@login_required
def verify_aws_account(account_record_id: int):
    """Verify STS AssumeRole / GetCallerIdentity and permissions."""
    acct = db.session.get(AwsAccount, account_record_id)
    if not acct:
        return api_error("NOT_FOUND", "AWS account connection not found.", 404)
    if not current_user.is_admin and acct.user_id != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    try:
        result = verify_aws_account_connection(acct, current_user.id)
        return api_success({"verification": result, "account": _serialize_account(acct)})
    except AwsIamError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


class AwsAccountLimitsRequest(BaseModel):
    max_instances: int = Field(..., ge=1, le=200)
    monthly_spending_limit_usd: float = Field(..., ge=1.0, le=100000.0)


@aws_accounts_api_bp.patch("/<int:account_record_id>/limits")
@login_required
def update_aws_account_limits(account_record_id: int):
    """Update configurable EC2 instance count and monthly spending limits."""
    acct = db.session.get(AwsAccount, account_record_id)
    if not acct:
        return api_error("NOT_FOUND", "AWS account connection not found.", 404)
    if not current_user.is_admin and acct.user_id != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    payload = AwsAccountLimitsRequest.model_validate(request.get_json(silent=True) or {})
    acct.max_instances = payload.max_instances
    acct.monthly_spending_limit_usd = payload.monthly_spending_limit_usd
    db.session.commit()
    return api_success({"account": _serialize_account(acct)})


@aws_accounts_api_bp.delete("/<int:account_record_id>")
@login_required
def delete_aws_account(account_record_id: int):
    """Remove an AWS account connection."""
    acct = db.session.get(AwsAccount, account_record_id)
    if not acct:
        return api_error("NOT_FOUND", "AWS account connection not found.", 404)
    if not current_user.is_admin and acct.user_id != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)
    db.session.delete(acct)
    db.session.commit()
    return api_success({"message": "AWS account connection removed."})
