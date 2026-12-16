"""Standardized JSON response helpers for DeployEase REST APIs."""

from __future__ import annotations

from typing import Any

from flask import Response, jsonify


def api_success(
    data: Any = None,
    meta: dict[str, Any] | None = None,
    status_code: int = 200,
) -> tuple[Response, int]:
    """Return a consistent success JSON envelope."""
    payload: dict[str, Any] = {"status": "success", "data": data}
    if meta is not None:
        payload["meta"] = meta
    return jsonify(payload), status_code


def api_error(
    code: str,
    message: str,
    status_code: int = 400,
    details: dict[str, Any] | None = None,
) -> tuple[Response, int]:
    """Return a consistent error JSON envelope."""
    error_body: dict[str, Any] = {"code": code, "message": message}
    if details:
        error_body["details"] = details
    return jsonify({"status": "error", "error": error_body}), status_code
