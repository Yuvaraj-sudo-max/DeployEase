"""Audit activity logging service (SRS Module 18)."""

from __future__ import annotations

from typing import Any

from flask import has_request_context, request

from ..extensions import db
from ..models import ActivityLog


def log_activity(
    activity: str,
    activity_type: str,
    user_id: int | None = None,
    application_id: int | None = None,
    status: str = "SUCCESS",
    metadata: dict[str, Any] | None = None,
    commit: bool = True,
) -> ActivityLog:
    """Persist a structured user or platform audit activity record."""
    ip_address = None
    if has_request_context():
        forwarded = request.headers.get("X-Forwarded-For", "")
        ip_address = forwarded.split(",")[0].strip() if forwarded else request.remote_addr

    entry = ActivityLog(
        user_id=user_id,
        activity=activity[:255],
        activity_type=activity_type[:64],
        application_id=application_id,
        activity_status=status,
        ip_address=ip_address,
        metadata_json=metadata,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry
