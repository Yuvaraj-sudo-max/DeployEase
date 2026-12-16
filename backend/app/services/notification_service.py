"""Notification creation and management service (SRS Module 12)."""

from __future__ import annotations

from ..extensions import db
from ..models import Notification


def create_notification(
    user_id: int,
    title: str,
    message: str,
    notification_type: str = "info",
    application_id: int | None = None,
    deployment_id: int | None = None,
    commit: bool = True,
) -> Notification:
    """Create a dashboard notification for a user."""
    notif = Notification(
        user_id=user_id,
        application_id=application_id,
        deployment_id=deployment_id,
        title=title[:200],
        message=message,
        notification_type=notification_type,
        is_read=False,
    )
    db.session.add(notif)
    if commit:
        db.session.commit()
    return notif
