"""Centralized Flask API error handlers and security response headers."""

from __future__ import annotations

import logging

from flask import Flask, Response, render_template, request
from flask_wtf.csrf import CSRFError
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from ..utils.responses import api_error

logger = logging.getLogger(__name__)


def _wants_json() -> bool:
    """Determine if the incoming request expects a JSON API response."""
    return request.path.startswith("/api/") or (
        request.accept_mimetypes.best == "application/json"
    )


def register_error_handlers(app: Flask) -> None:
    """Attach global error handlers and defensive HTTP security headers."""

    @app.after_request
    def apply_security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net; "
            "img-src 'self' data:; "
            "connect-src 'self';",
        )
        return response

    @app.errorhandler(CSRFError)
    def handle_csrf_error(exc: CSRFError):
        if _wants_json():
            return api_error("CSRF_ERROR", exc.description or "Invalid CSRF token.", 400)
        return render_template("errors/error.html", code=400, message="Session expired or invalid CSRF token."), 400

    @app.errorhandler(ValidationError)
    def handle_pydantic_validation(exc: ValidationError):
        fields = exc.errors(include_url=False, include_context=False)
        readable = []
        for err in fields:
            loc = ".".join(str(p) for p in err.get("loc", []))
            msg = err.get("msg", "Invalid value")
            readable.append(f"{loc}: {msg}" if loc else msg)
        summary = "; ".join(readable) if readable else "Request validation failed."
        return api_error(
            "VALIDATION_ERROR",
            summary,
            422,
            details={"fields": fields},
        )

    @app.errorhandler(HTTPException)
    def handle_http_exception(exc: HTTPException):
        code = exc.code or 500
        if _wants_json():
            return api_error(
                exc.name.upper().replace(" ", "_"),
                exc.description or "Request error.",
                code,
            )
        return render_template("errors/error.html", code=code, message=exc.description), code

    @app.errorhandler(Exception)
    def handle_unexpected_exception(exc: Exception):
        logger.exception("Unhandled server exception: %s", exc)
        if _wants_json():
            return api_error("INTERNAL_ERROR", "An unexpected internal error occurred.", 500)
        return render_template("errors/error.html", code=500, message="Internal server error."), 500
