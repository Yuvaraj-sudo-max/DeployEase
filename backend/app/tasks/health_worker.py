"""Background health monitoring loop for running applications."""

from __future__ import annotations

from ..extensions import db
from ..models import Application, Deployment, HealthMonitoring
from ..models.base import utcnow
from ..services.monitoring_service import run_single_health_check


def run_due_health_checks() -> int:
    """Check running applications whose configured monitoring interval has elapsed."""
    now = utcnow()
    running_apps = Application.query.filter_by(
        current_status="Running", is_deleted=False
    ).all()
    checked = 0
    for app in running_apps:
        if not app.active_deployment_id:
            continue
        dep = db.session.get(Deployment, app.active_deployment_id)
        if not dep or not dep.public_ip:
            continue
        last = (
            HealthMonitoring.query.filter_by(application_id=app.id)
            .order_by(HealthMonitoring.checked_at.desc())
            .first()
        )
        interval = max(30, app.health_check_interval_sec or 60)
        if last and (now - last.checked_at).total_seconds() < interval:
            continue
        run_single_health_check(app, dep)
        checked += 1
    return checked
