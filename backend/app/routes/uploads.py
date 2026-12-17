"""ZIP artifact upload & S3 presigned download API routes (Section 7)."""

from __future__ import annotations

from flask import Blueprint, current_app, request
from flask_login import current_user, login_required

from ..extensions import db
from ..middleware.rbac import user_has_app_access
from ..models import Application, ApplicationArtifact, AwsAccount
from ..services.application_detector import detect_application_from_metadata
from ..services.aws_iam_service import AwsIamError
from ..services.aws_s3_service import AwsS3Error
from ..services.github_service import GitHubIntegrationError, list_repo_root_files
from ..services.upload_service import (
    UploadValidationError,
    get_artifact_download_url,
    process_zip_upload,
)
from ..utils.responses import api_error, api_success

uploads_api_bp = Blueprint("uploads_api", __name__, url_prefix="/api/v1/artifacts")


def _serialize_artifact(a: ApplicationArtifact) -> dict:
    return {
        "id": a.id,
        "application_id": a.application_id,
        "source_type": a.source_type,
        "original_filename": a.original_filename,
        "file_size_bytes": a.file_size_bytes,
        "sha256_checksum": a.sha256_checksum,
        "s3_bucket": a.s3_bucket,
        "s3_key": a.s3_key,
        "s3_version_id": a.s3_version_id,
        "scan_status": a.scan_status,
        "validation_status": a.validation_status,
        "detected_app_type": a.detected_app_type,
        "detection_confidence": a.detection_confidence,
        "detection_details": a.detection_details_json,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


@uploads_api_bp.get("")
@login_required
def list_artifacts():
    """List uploaded application artifacts accessible to current user."""
    query = ApplicationArtifact.query
    if not current_user.is_admin:
        query = query.filter_by(uploaded_by=current_user.id)
    app_id = request.args.get("application_id", type=int)
    if app_id:
        query = query.filter_by(application_id=app_id)
    items = query.order_by(ApplicationArtifact.created_at.desc()).limit(50).all()
    return api_success(
        {
            "artifacts": [_serialize_artifact(item) for item in items],
            "limits": {
                "max_upload_mb": current_app.config.get("MAX_UPLOAD_MB", 50),
                "allowed_extensions": list(
                    current_app.config.get("ALLOWED_ARCHIVE_EXTENSIONS", (".zip",))
                ),
            },
        }
    )


@uploads_api_bp.post("/upload")
@login_required
def upload_artifact():
    """Upload, validate, malware-screen, and store a ZIP application archive."""
    if "file" not in request.files:
        return api_error("MISSING_FILE", "No ZIP file field named 'file' was provided.", 400)

    file_storage = request.files["file"]
    app_id = request.form.get("application_id", type=int)
    aws_account_id = request.form.get("aws_account_record_id", type=int)

    if app_id is not None:
        app_obj = Application.query.filter_by(id=app_id, is_deleted=False).first()
        if not app_obj:
            return api_error("NOT_FOUND", "Target application not found.", 404)
        if not user_has_app_access(current_user, app_obj, "deploy"):
            return api_error("ACCESS_DENIED", "Permission denied for this application.", 403)

    if aws_account_id is not None:
        acct = db.session.get(AwsAccount, aws_account_id)
        if not acct or (not current_user.is_admin and acct.user_id != current_user.id):
            return api_error("ACCESS_DENIED", "Unauthorized AWS account selection.", 403)

    try:
        artifact = process_zip_upload(
            file_storage=file_storage,
            user_id=current_user.id,
            application_id=app_id,
            aws_account_record_id=aws_account_id,
        )
        return api_success({"artifact": _serialize_artifact(artifact)}, status_code=201)
    except UploadValidationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
    except (AwsS3Error, AwsIamError) as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@uploads_api_bp.get("/<int:artifact_id>/download-url")
@login_required
def presign_artifact(artifact_id: int):
    """Generate a short-lived presigned S3 download URL for authorized users."""
    artifact = db.session.get(ApplicationArtifact, artifact_id)
    if not artifact:
        return api_error("NOT_FOUND", "Artifact not found.", 404)
    if not current_user.is_admin and artifact.uploaded_by != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    app_obj = db.session.get(Application, artifact.application_id)
    aws_acct = (
        db.session.get(AwsAccount, app_obj.aws_account_record_id)
        if app_obj and app_obj.aws_account_record_id
        else None
    )
    try:
        url = get_artifact_download_url(artifact, aws_account=aws_acct)
        return api_success(
            {
                "presigned_url": url,
                "expires_in_seconds": current_app.config.get("PRESIGNED_URL_EXPIRY_SECONDS", 900),
            }
        )
    except (UploadValidationError, AwsS3Error, AwsIamError) as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@uploads_api_bp.post("/<int:artifact_id>/detect")
@login_required
def detect_from_artifact(artifact_id: int):
    """Return or re-run application type detection for an uploaded ZIP artifact."""
    artifact = db.session.get(ApplicationArtifact, artifact_id)
    if not artifact:
        return api_error("NOT_FOUND", "Artifact not found.", 404)
    if not current_user.is_admin and artifact.uploaded_by != current_user.id:
        return api_error("ACCESS_DENIED", "Access denied.", 403)

    details = artifact.detection_details_json or {}
    if "detection" in details:
        return api_success({"detection": details["detection"]})

    detection = detect_application_from_metadata(details.get("file_paths", []))
    return api_success({"detection": detection})


@uploads_api_bp.post("/detect-github")
@login_required
def detect_from_github():
    """Detect application stack from a GitHub repository root file list."""
    body = request.get_json(silent=True) or {}
    repo_url = (body.get("repository_url") or "").strip()
    branch = (body.get("branch") or "main").strip()
    token = body.get("access_token")
    try:
        files = sorted(list_repo_root_files(repo_url, branch, token))
        detection = detect_application_from_metadata(files)
        return api_success({"detection": detection})
    except GitHubIntegrationError as exc:
        return api_error(exc.code, exc.message, exc.status_code)
