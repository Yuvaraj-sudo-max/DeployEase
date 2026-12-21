"""Secure ZIP archive upload, automatic bloat management, stage discovery, and S3 storage (Section 7)."""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import shutil
import stat
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from flask import current_app
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from ..extensions import db
from ..models import Application, ApplicationArtifact, AwsAccount, DeploymentTemplate
from .application_detector import detect_application_from_zip
from .audit_service import log_activity
from .aws_iam_service import get_boto3_session_for_account, resolve_artifact_bucket_for_account
from .aws_s3_service import AwsS3Error, generate_presigned_download_url, upload_artifact_bytes

MAX_ARCHIVE_ENTRIES = 20000
MAX_RAW_ARCHIVE_ENTRIES = 100000
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MiB extraction bomb ceiling
MAX_COMPRESSION_RATIO = 100.0
EICAR_SIGNATURE = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"

# Dependency, virtualenv, VCS, and cache folders installed/generated freshly on target EC2
PRUNABLE_BLOAT_DIRS: frozenset[str] = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "vendor",
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".tox",
    }
)

STACK_PIPELINE_STAGES: dict[str, list[dict[str, str]]] = {
    "static_html": [
        {"stage": "VALIDATING", "label": "Validate static HTML assets & index.html"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Run ubuntu_24_setup.sh + Nginx/Apache installer"},
        {"stage": "CONFIGURING", "label": "Stage HTML/CSS/JS files & web server vhost"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP 200 response before RUNNING"},
    ],
    "php": [
        {"stage": "VALIDATING", "label": "Validate PHP source structure"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install PHP runtime, extensions & Apache/Nginx"},
        {"stage": "CONFIGURING", "label": "Deploy PHP source, permissions & .env"},
        {"stage": "HEALTH_CHECKING", "label": "Verify HTTP PHP execution probe before RUNNING"},
    ],
    "flask": [
        {"stage": "VALIDATING", "label": "Validate Flask entry point & requirements.txt"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install Python 3, venv, pip deps & Gunicorn"},
        {"stage": "CONFIGURING", "label": "Configure systemd service, .env & Nginx proxy"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ],
    "django": [
        {"stage": "VALIDATING", "label": "Validate Django manage.py & requirements.txt"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install Python 3, venv, Django deps & Gunicorn"},
        {"stage": "CONFIGURING", "label": "Configure systemd, staticfiles, .env & Nginx proxy"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ],
    "nodejs": [
        {"stage": "VALIDATING", "label": "Validate package.json & Node.js entry point"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install Node.js LTS, npm deps & PM2"},
        {"stage": "CONFIGURING", "label": "Configure PM2 daemon, .env & Nginx reverse proxy"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ],
    "laravel": [
        {"stage": "VALIDATING", "label": "Validate artisan & composer.json"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install PHP, extensions, Composer & vendor deps"},
        {"stage": "CONFIGURING", "label": "Configure storage permissions, .env & Apache/Nginx"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ],
    "wordpress": [
        {"stage": "VALIDATING", "label": "Validate WordPress files & database env vars"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Install Apache/Nginx, PHP & WordPress core"},
        {"stage": "CONFIGURING", "label": "Configure wp-config database link & permissions"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ],
}


def build_pipeline_stages_for_stack(stack_type: str | None) -> list[dict[str, str]]:
    """Return discovered automated deployment stages for the detected stack."""
    if stack_type and stack_type in STACK_PIPELINE_STAGES:
        return STACK_PIPELINE_STAGES[stack_type]
    return [
        {"stage": "VALIDATING", "label": "Select application stack & verify entry configuration"},
        {"stage": "AUTHORIZING", "label": "Verify AWS IAM & S3 artifact authorization"},
        {"stage": "PROVISIONING", "label": "Provision Security Group, EBS & Ubuntu 24.04 EC2"},
        {"stage": "INSTALLING", "label": "Bootstrap Ubuntu 24.04 OS & selected runtime"},
        {"stage": "CONFIGURING", "label": "Deploy source archive, .env & web server"},
        {"stage": "HEALTH_CHECKING", "label": "Verify live HTTP endpoint probe before RUNNING"},
    ]


class UploadValidationError(Exception):
    """Raised when an uploaded archive fails format, integrity, or security checks."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _is_unsafe_zip_entry(filename: str) -> bool:
    """Detect path traversal, absolute paths, and Windows drive-letter escapes."""
    if not filename:
        return True
    normalized = filename.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("\\"):
        return True
    if len(normalized) >= 2 and normalized[1] == ":":
        return True
    parts = [p for p in normalized.split("/") if p]
    if ".." in parts:
        return True
    resolved = posixpath.normpath(normalized)
    return resolved.startswith("..") or resolved.startswith("/")


def _is_symlink_entry(info: zipfile.ZipInfo) -> bool:
    """Return True if ZipInfo POSIX mode indicates a symbolic link (S_IFLNK)."""
    unix_mode = info.external_attr >> 16
    return stat.S_ISLNK(unix_mode)


def _find_bloat_segment(filename: str) -> str | None:
    """Return matching non-source bloat folder segment if entry belongs to deps/VCS/cache."""
    parts = [p for p in filename.replace("\\", "/").split("/") if p]
    for seg in parts:
        if seg in PRUNABLE_BLOAT_DIRS:
            return seg
    return None


def scan_archive_for_malware(
    raw_bytes: bytes,
    zf: zipfile.ZipFile,
    scan_entries: list[zipfile.ZipInfo] | None = None,
) -> tuple[bool, str]:
    """Run malware signature checks and ClamAV scan (when clamscan is available)."""
    if EICAR_SIGNATURE in raw_bytes:
        return False, "Malware test signature (EICAR) detected in uploaded archive."

    for info in (scan_entries if scan_entries is not None else zf.infolist()):
        if info.is_dir():
            continue
        if info.file_size <= 2 * 1024 * 1024:
            content = zf.read(info.filename)
            if EICAR_SIGNATURE in content:
                return False, f"Malware signature detected inside archive member '{info.filename}'."

    clamscan_bin = shutil.which("clamscan")
    if clamscan_bin:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp.write(raw_bytes)
            tmp_path = tmp.name
        try:
            proc = subprocess.run(
                [clamscan_bin, "--no-summary", tmp_path],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 1:
                return False, f"ClamAV flagged archive as malicious: {proc.stdout.strip()}"
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return True, "Archive passed integrity and malware screening."


def inspect_zip_archive(raw_bytes: bytes, filename: str, max_bytes: int) -> dict[str, Any]:
    """Validate ZIP security, auto-prune dependency/VCS bloat, and repackage clean source ZIP."""
    safe_name = secure_filename(filename or "")
    allowed_exts = current_app.config.get("ALLOWED_ARCHIVE_EXTENSIONS", (".zip",))
    if not safe_name or not any(safe_name.lower().endswith(ext) for ext in allowed_exts):
        raise UploadValidationError(
            "INVALID_EXTENSION",
            f"Unsupported file format. Allowed formats: {', '.join(allowed_exts)}",
            422,
        )

    if len(raw_bytes) == 0:
        raise UploadValidationError("EMPTY_FILE", "Uploaded archive is empty.", 422)
    if len(raw_bytes) > max_bytes:
        raise UploadValidationError(
            "FILE_TOO_LARGE",
            f"Uploaded archive exceeds maximum limit of {max_bytes // (1024 * 1024)} MB.",
            413,
        )

    max_entries = int(current_app.config.get("MAX_ARCHIVE_ENTRIES", MAX_ARCHIVE_ENTRIES))
    max_raw_entries = int(current_app.config.get("MAX_RAW_ARCHIVE_ENTRIES", MAX_RAW_ARCHIVE_ENTRIES))

    buf = io.BytesIO(raw_bytes)
    if not zipfile.is_zipfile(buf):
        raise UploadValidationError("INVALID_ZIP", "File is not a valid ZIP archive.", 422)
    buf.seek(0)

    try:
        with zipfile.ZipFile(buf, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise UploadValidationError(
                    "CORRUPT_ZIP",
                    f"Corrupt ZIP entry detected: {bad_member}",
                    422,
                )

            entries = zf.infolist()
            raw_entry_count = len(entries)
            if raw_entry_count == 0:
                raise UploadValidationError("EMPTY_ZIP", "ZIP archive contains no entries.", 422)
            if raw_entry_count > max_raw_entries:
                raise UploadValidationError(
                    "ZIP_TOO_MANY_ENTRIES",
                    f"ZIP archive exceeds hard raw entry ceiling ({max_raw_entries}). Remove node_modules/.venv/.git before zipping.",
                    422,
                )

            total_uncompressed_kept = 0
            file_paths: list[str] = []
            kept_infos: list[zipfile.ZipInfo] = []
            pruned_entry_count = 0
            pruned_folders: set[str] = set()

            for info in entries:
                if _is_unsafe_zip_entry(info.filename):
                    raise UploadValidationError(
                        "PATH_TRAVERSAL_DETECTED",
                        f"Unsafe archive entry path rejected: {info.filename}",
                        400,
                    )
                if _is_symlink_entry(info):
                    raise UploadValidationError(
                        "SYMLINK_REJECTED",
                        f"Symbolic links are prohibited in uploaded archives: {info.filename}",
                        400,
                    )
                if info.compress_size > 0 and info.file_size > 1024 * 1024:
                    ratio = info.file_size / info.compress_size
                    if ratio > MAX_COMPRESSION_RATIO:
                        raise UploadValidationError(
                            "ZIP_BOMB_DETECTED",
                            f"Suspicious compression ratio ({ratio:.1f}:1) rejected for {info.filename}.",
                            400,
                        )

                bloat_seg = _find_bloat_segment(info.filename)
                if bloat_seg:
                    pruned_entry_count += 1
                    pruned_folders.add(bloat_seg)
                    continue

                total_uncompressed_kept += info.file_size
                if total_uncompressed_kept > MAX_UNCOMPRESSED_BYTES:
                    raise UploadValidationError(
                        "ZIP_BOMB_DETECTED",
                        "Archive uncompressed size exceeds safety ceiling.",
                        400,
                    )
                kept_infos.append(info)
                if not info.is_dir():
                    file_paths.append(info.filename.replace("\\", "/"))

            if not file_paths:
                raise UploadValidationError(
                    "EMPTY_SOURCE_ARCHIVE",
                    "Archive contained only ignored dependency/cache directories and no deployable source files.",
                    422,
                )
            if len(kept_infos) > max_entries:
                raise UploadValidationError(
                    "ZIP_TOO_MANY_ENTRIES",
                    f"Source file count ({len(kept_infos)}) exceeds max entry limit ({max_entries}) even after pruning {pruned_entry_count} dependency entries.",
                    422,
                )

            clean, scan_msg = scan_archive_for_malware(raw_bytes, zf, scan_entries=kept_infos)
            if not clean:
                raise UploadValidationError("MALWARE_DETECTED", scan_msg, 400)

            # Repackage clean source-only ZIP when bloat entries were automatically stripped
            if pruned_entry_count > 0:
                clean_buf = io.BytesIO()
                with zipfile.ZipFile(clean_buf, "w", compression=zipfile.ZIP_DEFLATED) as out_zf:
                    for info in kept_infos:
                        if info.is_dir():
                            continue
                        new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                        new_info.external_attr = info.external_attr
                        out_zf.writestr(new_info, zf.read(info.filename))
                cleaned_bytes = clean_buf.getvalue()
            else:
                cleaned_bytes = raw_bytes
    except zipfile.BadZipFile as exc:
        raise UploadValidationError("INVALID_ZIP", f"Invalid ZIP archive: {exc}", 422) from exc

    return {
        "safe_filename": safe_name,
        "cleaned_bytes": cleaned_bytes,
        "file_size_bytes": len(cleaned_bytes),
        "raw_file_size_bytes": len(raw_bytes),
        "sha256": hashlib.sha256(cleaned_bytes).hexdigest(),
        "raw_entry_count": raw_entry_count,
        "pruned_entry_count": pruned_entry_count,
        "pruned_folders": sorted(pruned_folders),
        "entry_count": len(file_paths),
        "file_paths": file_paths,
        "total_uncompressed_bytes": total_uncompressed_kept,
        "scan_message": scan_msg,
    }


def process_zip_upload(
    file_storage: FileStorage,
    user_id: int,
    application_id: int | None = None,
    aws_account_record_id: int | None = None,
) -> ApplicationArtifact:
    """Validate, auto-prune bloat, detect stack & stages, store in S3/local, and persist metadata."""
    raw_bytes = file_storage.read()
    max_mb = int(current_app.config.get("MAX_UPLOAD_MB", 50))
    inspection = inspect_zip_archive(
        raw_bytes,
        filename=file_storage.filename or "",
        max_bytes=max_mb * 1024 * 1024,
    )
    cleaned_bytes = inspection["cleaned_bytes"]
    detection = detect_application_from_zip(cleaned_bytes)
    pipeline_stages = build_pipeline_stages_for_stack(detection.get("detected_type"))

    if application_id is None:
        detected_stack = detection.get("detected_type") or "static_html"
        tpl = (
            DeploymentTemplate.query.filter_by(application_type=detected_stack).first()
            or DeploymentTemplate.query.first()
        )
        base_slug = Path(inspection["safe_filename"]).stem[:40] or "uploaded-app"
        unique_slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"
        app_obj = Application(
            app_name=unique_slug,
            source_type="zip_upload",
            repository_url=None,
            deployment_type=tpl.application_type,
            template_id=tpl.id,
            application_port=detection.get("suggested_port") or tpl.default_port,
            entry_point=detection.get("suggested_entry_point"),
            web_server=detection.get("suggested_web_server") or "nginx",
            created_by=user_id,
            current_status="Registered",
        )
        db.session.add(app_obj)
        db.session.flush()
        application_id = app_obj.id

    artifact_uuid = uuid.uuid4().hex
    s3_key = f"artifacts/user-{user_id}/app-{application_id}/{artifact_uuid}-{inspection['safe_filename']}"
    acct = db.session.get(AwsAccount, aws_account_record_id) if aws_account_record_id else None
    region = acct.default_region if acct else current_app.config.get("AWS_DEFAULT_REGION", "us-east-1")
    configured_bucket = (current_app.config.get("ARTIFACT_S3_BUCKET") or "").strip()
    is_dev_fallback = bool(
        current_app.config.get("TESTING")
        or current_app.config.get("DEBUG")
        or current_app.config.get("FLASK_ENV") == "development"
    )
    s3_version_id = None
    s3_warning: str | None = None
    bucket_name = ""
    uploaded_to_s3 = False

    try:
        bucket_name = resolve_artifact_bucket_for_account(
            acct,
            configured_bucket=configured_bucket,
            region=region,
            auto_provision=bool(acct),
        )
        if bucket_name:
            session = get_boto3_session_for_account(acct, region=region)
            upload_res = upload_artifact_bytes(
                session=session,
                bucket_name=bucket_name,
                key=s3_key,
                data=cleaned_bytes,
                sha256_hex=inspection["sha256"],
                region=region,
                retention_days=int(current_app.config.get("ARTIFACT_RETENTION_DAYS", 30)),
            )
            s3_version_id = upload_res.get("version_id")
            uploaded_to_s3 = True
    except AwsS3Error as exc:
        if not is_dev_fallback:
            raise
        s3_warning = exc.message

    if not uploaded_to_s3:
        if is_dev_fallback:
            # Local offline/restricted-IAM development fallback when S3 upload is unavailable
            local_dir = Path(current_app.instance_path) / "artifacts" / f"app-{application_id}"
            local_dir.mkdir(parents=True, exist_ok=True)
            local_path = local_dir / f"{artifact_uuid}-{inspection['safe_filename']}"
            local_path.write_bytes(cleaned_bytes)
            bucket_name = "local-dev-quarantine"
            s3_key = str(local_path)
        else:
            raise AwsS3Error(
                "S3_BUCKET_UNCONFIGURED",
                "ARTIFACT_S3_BUCKET must be configured in production.",
                500,
            )

    file_stats = {
        "raw_entry_count": inspection["raw_entry_count"],
        "pruned_entry_count": inspection["pruned_entry_count"],
        "pruned_folders": inspection["pruned_folders"],
        "source_file_count": inspection["entry_count"],
    }

    artifact = ApplicationArtifact(
        application_id=application_id,
        source_type="zip_upload",
        original_filename=inspection["safe_filename"],
        file_size_bytes=inspection["file_size_bytes"],
        sha256_checksum=inspection["sha256"],
        s3_bucket=bucket_name,
        s3_key=s3_key,
        s3_version_id=s3_version_id,
        scan_status="clean",
        validation_status="valid",
        detected_app_type=detection.get("detected_type"),
        detection_confidence=detection.get("confidence"),
        detection_details_json={
            "entry_count": inspection["entry_count"],
            "file_paths": inspection["file_paths"][:200],
            "total_uncompressed_bytes": inspection["total_uncompressed_bytes"],
            "file_stats": file_stats,
            "pipeline_stages": pipeline_stages,
            "detection": detection,
            "s3_warning": s3_warning,
        },
        uploaded_by=user_id,
    )
    db.session.add(artifact)
    log_activity(
        activity=(
            f"Uploaded verified ZIP artifact '{artifact.original_filename}' "
            f"({inspection['entry_count']} source files; pruned {inspection['pruned_entry_count']} bloat entries)"
        ),
        activity_type="upload",
        user_id=user_id,
        application_id=application_id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return artifact


def get_artifact_download_url(
    artifact: ApplicationArtifact, aws_account: AwsAccount | None = None
) -> str:
    """Create short-lived presigned URL for an S3-stored artifact."""
    if not artifact.s3_bucket or artifact.s3_bucket == "local-dev-quarantine":
        raise UploadValidationError(
            "NOT_IN_S3", "Artifact is stored in local development quarantine, not S3.", 400
        )
    region = aws_account.default_region if aws_account else current_app.config.get("AWS_DEFAULT_REGION", "us-east-1")
    session = get_boto3_session_for_account(aws_account, region=region)
    expiry = int(current_app.config.get("PRESIGNED_URL_EXPIRY_SECONDS", 900))
    return generate_presigned_download_url(
        session=session,
        bucket_name=artifact.s3_bucket,
        key=artifact.s3_key,
        region=region,
        expires_in=expiry,
    )
