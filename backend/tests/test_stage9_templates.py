"""Stage 9 tests: verify all 7 stack deployment templates compose bootstrap scripts safely."""

from __future__ import annotations

from pathlib import Path

from app.models import DeploymentTemplate

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "deployment" / "templates"

ALL_STACKS = (
    "static_html",
    "php",
    "flask",
    "django",
    "nodejs",
    "laravel",
    "wordpress",
)


def test_all_seven_stack_templates_exist_and_compose_bootstrap(app):
    for stack in ALL_STACKS:
        script_path = TEMPLATES_DIR / stack / "deploy.sh"
        assert script_path.exists(), f"Missing template script for {stack}"
        text = script_path.read_text(encoding="utf-8")
        assert text.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in text
        assert "ubuntu_24_setup.sh" in text
        assert "configure_application.sh" in text
        assert "health_check.sh" in text
        assert "AKIA" not in text

        tpl = DeploymentTemplate.query.filter_by(application_type=stack).first()
        assert tpl is not None
        assert tpl.script_path == f"deployment/templates/{stack}/deploy.sh"


def test_templates_do_not_assume_db_creds_or_entry_points():
    flask_sh = (TEMPLATES_DIR / "flask" / "deploy.sh").read_text(encoding="utf-8")
    django_sh = (TEMPLATES_DIR / "django" / "deploy.sh").read_text(encoding="utf-8")
    wp_sh = (TEMPLATES_DIR / "wordpress" / "deploy.sh").read_text(encoding="utf-8")

    assert "ENTRY_POINT must be configured explicitly" in flask_sh
    assert "APP_PORT must be configured explicitly" in flask_sh
    assert "ENTRY_POINT WSGI module must be configured explicitly" in django_sh
    assert "requires explicit DATABASE_URL or DB_HOST" in django_sh
    assert "WORDPRESS_DB_NAME must be explicitly configured" in wp_sh
    assert "WORDPRESS_DB_PASSWORD must be explicitly configured" in wp_sh
