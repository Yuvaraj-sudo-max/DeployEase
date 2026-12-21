"""Cryptographic helpers for encrypting sensitive secrets and redacting logs."""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Iterable

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

MASKED_VALUE = "********"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ghp_[A-Za-z0-9_]{10,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"gho_[A-Za-z0-9_]{10,}"),
    re.compile(r"(https?://)([^:@\s]+):([^@\s]+)@"),
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)([^\s,;]+)"),
    re.compile(r"(?i)(password|secret|token|api_key|aws_secret_access_key|aws_session_token)\s*[:=]\s*([^\s,;'\"]+)"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
)


def _get_fernet() -> Fernet:
    """Resolve the active Fernet cipher from application configuration."""
    is_non_prod = bool(
        current_app.config.get("TESTING")
        or current_app.config.get("DEBUG")
        or current_app.config.get("FLASK_ENV") == "development"
    )
    configured = current_app.config.get("DEPLOYEASE_MASTER_KEY", "")
    if configured:
        try:
            return Fernet(configured.encode("utf-8"))
        except Exception as exc:
            # Allow arbitrary passphrase-like key in dev/test by deriving 32 bytes
            if is_non_prod:
                digest = hashlib.sha256(configured.encode("utf-8")).digest()
                return Fernet(base64.urlsafe_b64encode(digest))
            raise RuntimeError("Invalid DEPLOYEASE_MASTER_KEY format.") from exc

    if is_non_prod:
        secret = current_app.config.get("SECRET_KEY", "dev-fallback")
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    raise RuntimeError("DEPLOYEASE_MASTER_KEY is not configured.")


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string for database persistence."""
    if plaintext is None:
        raise ValueError("Cannot encrypt None.")
    token = _get_fernet().encrypt(plaintext.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a persisted secret string."""
    try:
        plain = _get_fernet().decrypt(ciphertext.encode("utf-8"))
        return plain.decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt secret with current master key.") from exc


def hash_token(raw_token: str) -> str:
    """Return a SHA-256 hex digest for single-use reset or idempotency tokens."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def mask_secret() -> str:
    """Return a constant masked placeholder for sensitive values."""
    return MASKED_VALUE


def redact_secrets(text: str, extra_secrets: Iterable[str] | None = None) -> str:
    """Scrub tokens, credentials, and explicit secret values from log text."""
    if not text:
        return text
    sanitized = text
    for secret in extra_secrets or ():
        if secret and len(secret) >= 4:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _SECRET_PATTERNS[0].sub("[REDACTED_GITHUB_TOKEN]", sanitized)
    sanitized = _SECRET_PATTERNS[1].sub("[REDACTED_GITHUB_PAT]", sanitized)
    sanitized = _SECRET_PATTERNS[2].sub("[REDACTED_GITHUB_OAUTH]", sanitized)
    sanitized = _SECRET_PATTERNS[3].sub(r"\1[REDACTED_CREDS]@", sanitized)
    sanitized = _SECRET_PATTERNS[4].sub(r"\1[REDACTED]", sanitized)
    sanitized = _SECRET_PATTERNS[5].sub(r"\1=[REDACTED]", sanitized)
    sanitized = _SECRET_PATTERNS[6].sub("[REDACTED_AWS_ACCESS_KEY]", sanitized)
    return sanitized
