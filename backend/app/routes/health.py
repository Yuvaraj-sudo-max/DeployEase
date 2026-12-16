"""System health and control-plane diagnostics routes."""

from __future__ import annotations

from flask import Blueprint
from sqlalchemy import text

from ..extensions import db
from ..utils.responses import api_error, api_success

health_api_bp = Blueprint("health_api", __name__, url_prefix="/api/v1")


@health_api_bp.get("/health")
def health_check():
    """Verify Flask app and database connectivity."""
    try:
        db.session.execute(text("SELECT 1"))
        return api_success({"service": "deployease-control-plane", "database": "connected"})
    except Exception as exc:
        return api_error("DB_UNAVAILABLE", f"Database check failed: {exc}", 503)
