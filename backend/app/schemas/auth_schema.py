"""Pydantic request validation schemas for authentication and user management."""

from __future__ import annotations

import re
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator


def _validate_dev_safe_email(value: str) -> str:
    """Validate email syntax while allowing local dev domains (.local, .test)."""
    cleaned = (value or "").strip().lower()
    if not cleaned:
        raise ValueError("Email address is required.")
    candidate = f"{cleaned[:-6]}.test" if cleaned.endswith(".local") else cleaned
    try:
        info = validate_email(candidate, check_deliverability=False, test_environment=True)
        if cleaned.endswith(".local"):
            return f"{info.local_part}@{info.domain[:-5]}.local"
        return info.normalized
    except EmailNotValidError as exc:
        raise ValueError(str(exc)) from exc


SafeEmail = Annotated[str, AfterValidator(_validate_dev_safe_email)]


def validate_password_strength(password: str) -> str:
    """Enforce strong password complexity rules."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if not re.search(r"[A-Z]", password):
        raise ValueError("Password must contain at least one uppercase letter.")
    if not re.search(r"[a-z]", password):
        raise ValueError("Password must contain at least one lowercase letter.")
    if not re.search(r"\d", password):
        raise ValueError("Password must contain at least one digit.")
    if not re.search(r"[^A-Za-z0-9]", password):
        raise ValueError("Password must contain at least one special character.")
    return password


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: SafeEmail
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Name must be at least 2 characters.")
        return cleaned

    @field_validator("password")
    @classmethod
    def strong_password(cls, v: str) -> str:
        return validate_password_strength(v)

    @model_validator(mode="after")
    def passwords_match(self) -> "RegisterRequest":
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm_password do not match.")
        return self


class LoginRequest(BaseModel):
    email: SafeEmail
    password: str = Field(..., min_length=1, max_length=128)
    remember: bool = False


class PasswordResetRequest(BaseModel):
    email: SafeEmail


class PasswordResetConfirm(BaseModel):
    token: str = Field(..., min_length=16, max_length=256)
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def strong_password(cls, v: str) -> str:
        return validate_password_strength(v)

    @model_validator(mode="after")
    def passwords_match(self) -> "PasswordResetConfirm":
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm_password do not match.")
        return self


class AdminUserUpdateRequest(BaseModel):
    role: str | None = Field(default=None, pattern="^(admin|developer)$")
    is_active: bool | None = None
