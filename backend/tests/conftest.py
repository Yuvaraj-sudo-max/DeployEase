"""Shared pytest fixtures for DeployEase test suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import create_app
from app.extensions import db as _db
from app.models import User
from app.services.seed_service import seed_default_pricing, seed_default_templates


@pytest.fixture()
def app():
    """Create a fresh application instance and database per test."""
    application = create_app("testing")
    with application.app_context():
        _db.create_all()
        seed_default_templates()
        seed_default_pricing()
        yield application
        _db.session.remove()
        _db.drop_all()


@pytest.fixture()
def client(app):
    """Flask test client."""
    return app.test_client()


@pytest.fixture()
def make_user(app):
    """Factory fixture to create verified test users."""

    def _create(
        name: str = "Test Developer",
        email: str = "dev@deployease.local",
        password: str = "StrongPass!123",
        role: str = "developer",
        is_active: bool = True,
    ) -> User:
        user = User(name=name, email=email, role=role, is_active=is_active)
        user.set_password(password)
        _db.session.add(user)
        _db.session.commit()
        return user

    return _create
