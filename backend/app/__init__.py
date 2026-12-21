"""Flask application factory for DeployEase."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, redirect, request, url_for

from .config import CONFIG_MAP, ProductionConfig
from .extensions import csrf, db, limiter, login_manager, migrate
from .middleware.errors import register_error_handlers
from .utils.logging import configure_logging
from .utils.responses import api_error


def create_app(
    config_name: str | None = None, config_overrides: dict | None = None
) -> Flask:
    """Create and configure the DeployEase Flask application."""
    if "PYTEST_CURRENT_TEST" not in os.environ:
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")

    env_name = config_name or os.environ.get("FLASK_ENV", "development")
    config_cls = CONFIG_MAP.get(env_name, CONFIG_MAP["development"])
    if config_cls is ProductionConfig:
        ProductionConfig.validate_production_secrets()

    base_dir = Path(__file__).resolve().parent
    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
    )
    app.config.from_object(config_cls)
    if not app.config.get("TESTING"):
        # Refresh runtime environment values loaded by load_dotenv()
        for env_key in (
            "SECRET_KEY",
            "DEPLOYEASE_MASTER_KEY",
            "AWS_DEFAULT_REGION",
            "ARTIFACT_S3_BUCKET",
            "WORKLOAD_IAM_INSTANCE_PROFILE",
            "CONTROL_PLANE_INSTANCE_ID",
        ):
            if os.environ.get(env_key):
                app.config[env_key] = os.environ[env_key]
        if os.environ.get("DATABASE_URL"):
            app.config["SQLALCHEMY_DATABASE_URI"] = os.environ["DATABASE_URL"]
    if config_overrides:
        app.config.update(config_overrides)

    configure_logging(
        app_name=app.config.get("APP_NAME", "deployease"),
        log_level=app.config.get("LOG_LEVEL", "INFO"),
        log_dir=None if app.config.get("TESTING") else "logs",
    )

    # Initialize extensions
    db.init_app(app)
    migrate.init_app(app, db, directory=str(base_dir.parent / "migrations"))
    login_manager.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    # Import models so SQLAlchemy / Alembic registers all tables
    from . import models  # noqa: F401
    from .models import User

    @login_manager.user_loader
    def load_user(user_id: str) -> User | None:
        try:
            user = db.session.get(User, int(user_id))
            return user if user and user.is_active else None
        except (TypeError, ValueError):
            return None

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return api_error("UNAUTHORIZED", "Authentication is required.", 401)
        return redirect(url_for("web.login_page", next=request.path))

    register_error_handlers(app)

    # Register blueprints
    from .routes.admin import admin_api_bp
    from .routes.applications import apps_api_bp
    from .routes.auth import auth_api_bp
    from .routes.aws_accounts import aws_accounts_api_bp
    from .routes.dashboard import dashboard_api_bp
    from .routes.deployments import deployments_api_bp
    from .routes.env_config import env_api_bp
    from .routes.github import github_api_bp
    from .routes.health import health_api_bp
    from .routes.infrastructure import infra_api_bp
    from .routes.operations import ops_api_bp
    from .routes.templates import templates_api_bp
    from .routes.uploads import uploads_api_bp
    from .routes.web import web_bp

    app.register_blueprint(health_api_bp)
    app.register_blueprint(auth_api_bp)
    app.register_blueprint(aws_accounts_api_bp)
    app.register_blueprint(uploads_api_bp)
    app.register_blueprint(infra_api_bp)
    app.register_blueprint(admin_api_bp)
    app.register_blueprint(dashboard_api_bp)
    app.register_blueprint(apps_api_bp)
    app.register_blueprint(github_api_bp)
    app.register_blueprint(templates_api_bp)
    app.register_blueprint(env_api_bp)
    app.register_blueprint(deployments_api_bp)
    app.register_blueprint(ops_api_bp)
    app.register_blueprint(web_bp)

    # Register CLI commands for seeding & admin bootstrap
    _register_cli(app)

    return app


def _register_cli(app: Flask) -> None:
    """Register Flask CLI commands for seeding templates, pricing, and admin bootstrap."""
    import click

    @app.cli.command("seed-defaults")
    def seed_defaults_cmd() -> None:
        """Seed predefined deployment templates and regional EC2 pricing."""
        from .services.seed_service import seed_default_pricing, seed_default_templates

        seed_default_templates()
        seed_default_pricing()
        click.echo("Seeded default deployment templates and EC2 pricing.")

    @app.cli.command("create-admin")
    @click.option("--name", required=True)
    @click.option("--email", required=True)
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_admin_cmd(name: str, email: str, password: str) -> None:
        """Create an initial Administrator account securely via CLI."""
        from .models import User
        from .schemas.auth_schema import validate_password_strength

        validate_password_strength(password)
        normalized = email.strip().lower()
        if User.query.filter_by(email=normalized).first():
            raise click.ClickException(f"User {normalized} already exists.")
        admin = User(name=name.strip(), email=normalized, role="admin", is_active=True)
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        click.echo(f"Created administrator account: {normalized}")
