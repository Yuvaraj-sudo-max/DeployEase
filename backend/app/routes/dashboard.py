"""Dashboard and analytics REST API blueprint (SRS Module 2)."""

from __future__ import annotations

from flask import Blueprint, request
from flask_login import current_user, login_required

from ..services.dashboard_service import get_dashboard_summary
from ..utils.responses import api_error, api_success

dashboard_api_bp = Blueprint("dashboard_api", __name__, url_prefix="/api/v1/dashboard")


@dashboard_api_bp.get("/summary")
@login_required
def dashboard_summary():
    """Return aggregated dashboard overview, health summary, and charts."""
    range_key = request.args.get("range", "30d")
    start = request.args.get("start")
    end = request.args.get("end")
    try:
        data = get_dashboard_summary(
            current_user, range_key=range_key, start_str=start, end_str=end
        )
    except ValueError as exc:
        return api_error("INVALID_DATE_RANGE", f"Invalid custom date format: {exc}", 422)
    return api_success(data)


@dashboard_api_bp.get("/charts")
@login_required
def dashboard_charts():
    """Return Chart.js datasets for deployment trends and app distribution."""
    range_key = request.args.get("range", "30d")
    start = request.args.get("start")
    end = request.args.get("end")
    data = get_dashboard_summary(
        current_user, range_key=range_key, start_str=start, end_str=end
    )
    return api_success(data["charts"])
