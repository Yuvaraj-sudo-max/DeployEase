"""Application HTTP health monitoring service (SRS Module 13)."""

from __future__ import annotations

import time

import requests

from ..extensions import db
from ..models import Application, Deployment, HealthMonitoring
from ..models.base import utcnow
from .notification_service import create_notification


def run_single_health_check(
    application: Application,
    deployment: Deployment,
    target_url: str | None = None,
    timeout_seconds: int = 8,
) -> HealthMonitoring:
    """Perform HTTP GET probe against deployed app and persist health record."""
    url = target_url
    if not url and deployment.public_ip:
        path = application.health_check_path or "/"
        url = f"http://{deployment.public_ip}{path}"

    if not url:
        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status="Unknown",
            error_detail="No public IP or target URL available.",
            checked_at=utcnow(),
        )
        db.session.add(record)
        db.session.commit()
        return record

    previous = (
        HealthMonitoring.query.filter_by(application_id=application.id)
        .order_by(HealthMonitoring.checked_at.desc())
        .first()
    )

    started = time.monotonic()
    try:
        resp = requests.get(url, timeout=timeout_seconds, allow_redirects=True)
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        is_healthy = 200 <= resp.status_code < 400
        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status="Healthy" if is_healthy else "Unhealthy",
            response_status=resp.status_code,
            response_time=elapsed_ms,
            error_detail=None if is_healthy else f"HTTP {resp.status_code}",
            checked_at=utcnow(),
        )
    except requests.RequestException as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status="Unhealthy",
            response_status=None,
            response_time=elapsed_ms,
            error_detail=str(exc)[:490],
            checked_at=utcnow(),
        )

    db.session.add(record)
    db.session.commit()

    # Alert owner if health transitioned into Unhealthy
    if record.health_status == "Unhealthy" and (
        not previous or previous.health_status != "Unhealthy"
    ):
        create_notification(
            user_id=application.created_by,
            title=f"Health Check Alert: {application.app_name}",
            message=f"Application is Unhealthy ({record.error_detail or record.response_status}).",
            notification_type="warning",
            application_id=application.id,
            deployment_id=deployment.id,
        )

    return record
