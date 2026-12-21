"""Private S3 artifact storage, encryption, versioning, and presigned URLs (Section 7)."""

from __future__ import annotations

from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError


class AwsS3Error(Exception):
    """Domain error for S3 artifact operations."""

    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def ensure_private_bucket(
    session: boto3.Session,
    bucket_name: str,
    region: str = "us-east-1",
    retention_days: int = 30,
) -> None:
    """Create S3 bucket if missing and enforce private access, SSE, versioning, and retention."""
    s3 = session.client("s3", region_name=region)
    created_new = False
    try:
        try:
            s3.head_bucket(Bucket=bucket_name)
        except ClientError as exc:
            err_code = str(exc.response.get("Error", {}).get("Code", ""))
            if err_code in ("404", "NoSuchBucket", "NotFound"):
                if region == "us-east-1":
                    s3.create_bucket(Bucket=bucket_name)
                else:
                    s3.create_bucket(
                        Bucket=bucket_name,
                        CreateBucketConfiguration={"LocationConstraint": region},
                    )
                created_new = True
            else:
                raise

        try:
            s3.put_public_access_block(
                Bucket=bucket_name,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
            s3.put_bucket_encryption(
                Bucket=bucket_name,
                ServerSideEncryptionConfiguration={
                    "Rules": [
                        {
                            "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                            "BucketKeyEnabled": True,
                        }
                    ]
                },
            )
            s3.put_bucket_versioning(
                Bucket=bucket_name,
                VersioningConfiguration={"Status": "Enabled"},
            )
            s3.put_bucket_lifecycle_configuration(
                Bucket=bucket_name,
                LifecycleConfiguration={
                    "Rules": [
                        {
                            "ID": "DeployEaseArtifactRetention",
                            "Filter": {"Prefix": "artifacts/"},
                            "Status": "Enabled",
                            "Expiration": {"Days": max(1, retention_days)},
                        }
                    ]
                },
            )
        except ClientError as harden_exc:
            harden_code = str(harden_exc.response.get("Error", {}).get("Code", ""))
            # Pre-existing buckets managed by least-privilege roles may allow PutObject/GetObject without PutBucket*
            if created_new or "AccessDenied" not in harden_code:
                raise
    except (ClientError, BotoCoreError) as exc:
        raise AwsS3Error("S3_BUCKET_ERROR", f"S3 bucket setup failed: {exc}", 502) from exc


def upload_artifact_bytes(
    session: boto3.Session,
    bucket_name: str,
    key: str,
    data: bytes,
    sha256_hex: str,
    region: str = "us-east-1",
    retention_days: int = 30,
) -> dict[str, Any]:
    """Upload validated ZIP bytes into private encrypted S3 bucket."""
    ensure_private_bucket(session, bucket_name, region=region, retention_days=retention_days)
    s3 = session.client("s3", region_name=region)
    try:
        resp = s3.put_object(
            Bucket=bucket_name,
            Key=key,
            Body=data,
            ContentType="application/zip",
            ServerSideEncryption="AES256",
            Metadata={"sha256": sha256_hex, "managed-by": "deployease"},
        )
        return {
            "bucket": bucket_name,
            "key": key,
            "version_id": resp.get("VersionId"),
        }
    except (ClientError, BotoCoreError) as exc:
        raise AwsS3Error("S3_UPLOAD_FAILED", f"S3 artifact upload failed: {exc}", 502) from exc


def generate_presigned_download_url(
    session: boto3.Session,
    bucket_name: str,
    key: str,
    region: str = "us-east-1",
    expires_in: int = 900,
) -> str:
    """Generate a short-lived presigned GET URL for target EC2 host retrieval."""
    s3 = session.client("s3", region_name=region)
    try:
        return s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": bucket_name, "Key": key},
            ExpiresIn=min(3600, max(60, expires_in)),
        )
    except (ClientError, BotoCoreError) as exc:
        raise AwsS3Error("S3_PRESIGN_FAILED", f"Failed to create presigned URL: {exc}", 502) from exc
