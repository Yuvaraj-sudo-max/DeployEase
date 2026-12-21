"""AWS IAM authorization, STS verification, and Cross-Account AssumeRole service (Section 6)."""

from __future__ import annotations

import re
import secrets
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..extensions import db
from ..models import AwsAccount, AwsCredentialSession, AwsRoleConnection
from ..models.base import utcnow
from ..utils.crypto import decrypt_secret, encrypt_secret
from .audit_service import log_activity
from .aws_s3_service import AwsS3Error, ensure_private_bucket

ACCOUNT_ID_RE = re.compile(r"^\d{12}$")
ROLE_ARN_RE = re.compile(r"^arn:aws:iam::(\d{12}):role/([A-Za-z0-9+=,.@_/-]+)$")
ACCESS_KEY_RE = re.compile(r"^(AKIA|ASIA)[0-9A-Z]{16,24}$")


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


def _mask_access_key_id(access_key_id: str) -> str:
    cleaned = (access_key_id or "").strip()
    if len(cleaned) <= 8:
        return "********"
    return f"{cleaned[:4]}{'*' * (len(cleaned) - 8)}{cleaned[-4:]}"


def _classify_principal(arn: str) -> str:
    lowered = (arn or "").lower()
    if ":root" in lowered:
        return "root"
    if ":assumed-role/" in lowered:
        return "assumed_role"
    if ":user/" in lowered:
        return "iam_user"
    return "federated_or_service"


def get_boto3_session_for_account(
    aws_account: AwsAccount | None, region: str = "us-east-1"
) -> boto3.Session:
    """Return a Boto3 Session via encrypted credential session, AssumeRole, or default profile."""
    if not aws_account:
        return boto3.Session(region_name=region)

    cred_session = AwsCredentialSession.query.filter_by(
        aws_account_record_id=aws_account.id, is_active=True
    ).first()
    if cred_session:
        try:
            access_key = decrypt_secret(cred_session.encrypted_access_key_id)
            secret_key = decrypt_secret(cred_session.encrypted_secret_access_key)
            session_token = (
                decrypt_secret(cred_session.encrypted_session_token)
                if cred_session.encrypted_session_token
                else None
            )
            return boto3.Session(
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                aws_session_token=session_token,
                region_name=region,
            )
        except ValueError as exc:
            raise AwsIamError(
                "CREDENTIAL_DECRYPT_FAILED",
                "Stored AWS session credentials could not be decrypted with the current master key.",
                500,
            ) from exc

    if aws_account.connection_type == "instance_profile":
        return boto3.Session(region_name=region)

    role_conn = AwsRoleConnection.query.filter_by(
        aws_account_record_id=aws_account.id
    ).first()
    if not role_conn:
        raise AwsIamError(
            "MISSING_ROLE_CONNECTION",
            "No cross-account IAM role metadata or active credential session found for this AWS account.",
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


def fetch_aws_account_snapshot(session: boto3.Session, region: str = "us-east-1") -> dict[str, Any]:
    """Probe STS identity, enabled regions, S3 buckets, EC2 summary, and IAM capabilities."""
    sts = session.client("sts", region_name=region)
    identity = sts.get_caller_identity()
    account_id = str(identity.get("Account") or "").strip()
    arn = str(identity.get("Arn") or "")
    raw_user_id = str(identity.get("UserId") or "")
    caller_user_id = (
        _mask_access_key_id(raw_user_id)
        if ACCESS_KEY_RE.match(raw_user_id)
        else raw_user_id
    )
    principal_type = _classify_principal(arn)

    verified_perms: dict[str, bool] = {
        "sts": True,
        "ec2_describe": False,
        "s3_list": False,
        "ssm_describe": False,
        "cloudwatch_read": False,
    }
    regions: list[str] = []
    buckets: list[str] = []
    ec2_summary: dict[str, Any] = {"total": 0, "running": 0, "stopped": 0, "sample_ids": []}

    try:
        ec2 = session.client("ec2", region_name=region)
        reg_resp = ec2.describe_regions(AllRegions=False)
        regions = sorted(
            r["RegionName"] for r in reg_resp.get("Regions", []) if r.get("RegionName")
        )
        ec2.describe_vpcs(MaxResults=5)
        verified_perms["ec2_describe"] = True

        inst_resp = ec2.describe_instances(MaxResults=25)
        sample_ids: list[str] = []
        total = running = stopped = 0
        for res in inst_resp.get("Reservations", []):
            for inst in res.get("Instances", []):
                total += 1
                state = (inst.get("State") or {}).get("Name", "")
                if state == "running":
                    running += 1
                elif state == "stopped":
                    stopped += 1
                if len(sample_ids) < 5 and inst.get("InstanceId"):
                    sample_ids.append(inst["InstanceId"])
        ec2_summary = {
            "total": total,
            "running": running,
            "stopped": stopped,
            "sample_ids": sample_ids,
        }
    except (ClientError, BotoCoreError, NotImplementedError):
        pass

    try:
        s3 = session.client("s3", region_name=region)
        b_resp = s3.list_buckets()
        buckets = [b["Name"] for b in b_resp.get("Buckets", []) if b.get("Name")]
        verified_perms["s3_list"] = True
    except (ClientError, BotoCoreError, NotImplementedError):
        pass

    try:
        ssm = session.client("ssm", region_name=region)
        ssm.describe_parameters(MaxResults=5)
        verified_perms["ssm_describe"] = True
    except (ClientError, BotoCoreError, NotImplementedError):
        pass

    try:
        cw = session.client("cloudwatch", region_name=region)
        cw.list_metrics(RecentlyActive="PT3H")
        verified_perms["cloudwatch_read"] = True
    except (ClientError, BotoCoreError, NotImplementedError):
        pass

    return {
        "account_id": account_id,
        "arn": arn,
        "user_id": caller_user_id,
        "principal_type": principal_type,
        "region": region,
        "regions": regions,
        "buckets": buckets,
        "ec2_summary": ec2_summary,
        "verified_permissions": verified_perms,
    }


def sign_in_with_aws_credentials(
    user_id: int,
    access_key_id: str,
    secret_access_key: str,
    session_token: str | None = None,
    default_region: str = "us-east-1",
    account_name: str | None = None,
    artifact_s3_bucket: str | None = None,
    auto_create_s3_bucket: bool = True,
    max_instances: int = 10,
    monthly_spending_limit_usd: float = 250.0,
) -> tuple[AwsAccount, dict[str, Any]]:
    """Authenticate AWS keys via STS, fetch live account details, and persist Fernet-encrypted session."""
    ak = (access_key_id or "").strip()
    sk = (secret_access_key or "").strip()
    st = (session_token or "").strip() or None
    region = (default_region or "us-east-1").strip()

    if not ACCESS_KEY_RE.match(ak):
        raise AwsIamError(
            "INVALID_ACCESS_KEY_FORMAT",
            "AWS Access Key ID must start with AKIA or ASIA followed by 16-24 alphanumeric characters.",
            422,
        )
    if len(sk) < 16:
        raise AwsIamError("INVALID_SECRET_KEY", "AWS Secret Access Key appears too short or empty.", 422)

    try:
        ephemeral = boto3.Session(
            aws_access_key_id=ak,
            aws_secret_access_key=sk,
            aws_session_token=st,
            region_name=region,
        )
        snapshot = fetch_aws_account_snapshot(ephemeral, region=region)
    except (ClientError, BotoCoreError) as exc:
        raise AwsIamError(
            "AWS_SIGN_IN_FAILED",
            f"AWS rejected the provided credentials during STS verification: {exc}",
            401,
        ) from exc

    acct_id = snapshot["account_id"]
    if not ACCOUNT_ID_RE.match(acct_id):
        raise AwsIamError("INVALID_ACCOUNT_ID", "STS did not return a valid 12-digit AWS account ID.", 502)

    # Resolve or auto-provision a private S3 bucket for artifact transfers
    resolved_bucket = (artifact_s3_bucket or "").strip() or None
    if not resolved_bucket:
        existing_de = [b for b in snapshot["buckets"] if b.startswith(f"deployease-artifacts-{acct_id}")]
        if existing_de:
            resolved_bucket = existing_de[0]
        elif auto_create_s3_bucket:
            candidate = f"deployease-artifacts-{acct_id}-{region}".lower()
            try:
                ensure_private_bucket(ephemeral, candidate, region=region)
                resolved_bucket = candidate
                if candidate not in snapshot["buckets"]:
                    snapshot["buckets"].append(candidate)
            except AwsS3Error:
                # Non-fatal during sign-in if IAM principal lacks s3:CreateBucket; user can pick bucket later
                resolved_bucket = None

    principal_slug = (snapshot["arn"].split("/")[-1] if "/" in snapshot["arn"] else snapshot["principal_type"])
    friendly_name = (account_name or "").strip() or f"AWS {acct_id} ({principal_slug})"[:120]

    # Reuse existing direct-credential account for this user + AWS account ID if present
    acct = (
        AwsAccount.query.join(
            AwsCredentialSession,
            AwsCredentialSession.aws_account_record_id == AwsAccount.id,
        )
        .filter(AwsAccount.user_id == user_id, AwsAccount.aws_account_id == acct_id)
        .first()
    )
    now = utcnow()
    if not acct:
        acct = AwsAccount(
            user_id=user_id,
            account_name=friendly_name,
            aws_account_id=acct_id,
            connection_type="instance_profile",
            default_region=region,
            status="active",
            max_instances=max_instances,
            monthly_spending_limit_usd=monthly_spending_limit_usd,
            last_verified_at=now,
        )
        db.session.add(acct)
        db.session.flush()
    else:
        acct.account_name = friendly_name
        acct.default_region = region
        acct.status = "active"
        acct.max_instances = max_instances
        acct.monthly_spending_limit_usd = monthly_spending_limit_usd
        acct.last_verified_at = now

    cred_session = AwsCredentialSession.query.filter_by(aws_account_record_id=acct.id).first()
    masked_key = _mask_access_key_id(ak)
    if not cred_session:
        cred_session = AwsCredentialSession(aws_account_record_id=acct.id)
        db.session.add(cred_session)

    cred_session.access_key_id_masked = masked_key
    cred_session.encrypted_access_key_id = encrypt_secret(ak)
    cred_session.encrypted_secret_access_key = encrypt_secret(sk)
    cred_session.encrypted_session_token = encrypt_secret(st) if st else None
    cred_session.caller_arn = snapshot["arn"][:255]
    cred_session.caller_user_id = snapshot["user_id"][:128]
    cred_session.principal_type = snapshot["principal_type"]
    cred_session.artifact_s3_bucket = resolved_bucket
    cred_session.discovered_regions_json = snapshot["regions"]
    cred_session.discovered_buckets_json = snapshot["buckets"]
    cred_session.discovered_ec2_summary_json = snapshot["ec2_summary"]
    cred_session.verified_permissions_json = snapshot["verified_permissions"]
    cred_session.is_active = True
    cred_session.last_fetched_at = now

    log_activity(
        activity=f"Signed in to AWS Account {acct_id} via key {masked_key} ({snapshot['principal_type']})",
        activity_type="iam",
        user_id=user_id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    snapshot["resolved_artifact_bucket"] = resolved_bucket
    return acct, snapshot


def refresh_aws_credential_snapshot(aws_account: AwsAccount, user_id: int) -> dict[str, Any]:
    """Re-fetch live STS identity, regions, S3 buckets, and EC2 counts for a connected account."""
    cred_session = AwsCredentialSession.query.filter_by(
        aws_account_record_id=aws_account.id, is_active=True
    ).first()
    session = get_boto3_session_for_account(aws_account, region=aws_account.default_region)
    try:
        snapshot = fetch_aws_account_snapshot(session, region=aws_account.default_region)
    except (ClientError, BotoCoreError) as exc:
        aws_account.status = "error"
        db.session.commit()
        raise AwsIamError("AWS_FETCH_FAILED", f"Live AWS fetch failed: {exc}", 403) from exc

    now = utcnow()
    aws_account.status = "active"
    aws_account.last_verified_at = now
    if cred_session:
        cred_session.caller_arn = snapshot["arn"][:255]
        cred_session.caller_user_id = snapshot["user_id"][:128]
        cred_session.principal_type = snapshot["principal_type"]
        cred_session.discovered_regions_json = snapshot["regions"]
        cred_session.discovered_buckets_json = snapshot["buckets"]
        cred_session.discovered_ec2_summary_json = snapshot["ec2_summary"]
        cred_session.verified_permissions_json = snapshot["verified_permissions"]
        cred_session.last_fetched_at = now

    log_activity(
        activity=f"Fetched live AWS details for account {aws_account.aws_account_id}",
        activity_type="iam",
        user_id=user_id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return snapshot


def revoke_aws_credential_session(aws_account: AwsAccount, user_id: int) -> None:
    """Deactivate and scrub stored encrypted credentials while preserving deployment history."""
    cred_session = AwsCredentialSession.query.filter_by(
        aws_account_record_id=aws_account.id
    ).first()
    if cred_session:
        db.session.delete(cred_session)
    aws_account.status = "disabled"
    log_activity(
        activity=f"Signed out / revoked AWS credentials for account {aws_account.aws_account_id}",
        activity_type="iam",
        user_id=user_id,
        status="INFO",
        commit=False,
    )
    db.session.commit()


def resolve_artifact_bucket_for_account(
    aws_account: AwsAccount | None,
    configured_bucket: str = "",
    region: str = "us-east-1",
    auto_provision: bool = True,
) -> str:
    """Resolve the S3 artifact bucket from connected AWS account, env config, or auto-provisioned bucket."""
    if aws_account:
        cred_session = AwsCredentialSession.query.filter_by(
            aws_account_record_id=aws_account.id, is_active=True
        ).first()
        if cred_session:
            if cred_session.artifact_s3_bucket:
                return cred_session.artifact_s3_bucket
            if configured_bucket:
                return configured_bucket
            if auto_provision:
                candidate = f"deployease-artifacts-{aws_account.aws_account_id}-{region}".lower()
                session = get_boto3_session_for_account(aws_account, region=region)
                ensure_private_bucket(session, candidate, region=region)
                cred_session.artifact_s3_bucket = candidate
                db.session.commit()
                return candidate
    return (configured_bucket or "").strip()


def verify_aws_account_connection(
    aws_account: AwsAccount,
    user_id: int | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Verify STS identity and minimal EC2/VPC permissions for an AWS account connection."""
    effective_user_id = user_id or aws_account.user_id
    effective_region = region or aws_account.default_region
    role_conn = AwsRoleConnection.query.filter_by(
        aws_account_record_id=aws_account.id
    ).first()
    cred_session = AwsCredentialSession.query.filter_by(
        aws_account_record_id=aws_account.id, is_active=True
    ).first()
    verified_perms: dict[str, bool] = {"sts": False, "ec2_describe": False, "ssm_describe": False}

    try:
        session = get_boto3_session_for_account(aws_account, region=effective_region)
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
        if cred_session:
            cred_session.verified_permissions_json = verified_perms
            cred_session.last_fetched_at = now

        auth_label = "iam_credentials" if cred_session else aws_account.connection_type
        log_activity(
            activity=f"Verified AWS account {aws_account.aws_account_id} ({auth_label})",
            activity_type="iam",
            user_id=effective_user_id,
            status="SUCCESS",
            commit=False,
        )
        db.session.commit()
        return {
            "verified": True,
            "account_id": actual_account,
            "caller_account": actual_account,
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
