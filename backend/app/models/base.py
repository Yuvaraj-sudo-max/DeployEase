"""Shared SQLAlchemy model helpers."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Return a naive UTC datetime compatible with MySQL DATETIME and SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
