"""Development and initial setup seeding for templates and regional EC2 pricing."""

from __future__ import annotations

from decimal import Decimal

from ..extensions import db
from ..models import DeploymentTemplate, InstancePricing


DEFAULT_TEMPLATES = [
    {
        "template_name": "Static HTML/CSS/JS (Nginx)",
        "application_type": "static_html",
        "description": "Installs Nginx or Apache, serves static HTML/CSS/JS assets cleanly, and verifies index.html.",
        "script_path": "deployment/templates/static_html/deploy.sh",
        "default_port": 80,
        "version": "1.0.0",
        "config_schema_json": {
            "document_root": {"type": "string", "default": "."},
            "web_server": {"type": "string", "default": "nginx"},
        },
    },
    {
        "template_name": "PHP (Apache + MySQL Client)",
        "application_type": "php",
        "description": "Installs Apache, PHP 8.x, required PHP extensions, MySQL client, and Git.",
        "script_path": "deployment/templates/php/deploy.sh",
        "default_port": 80,
        "version": "1.0.0",
        "config_schema_json": {
            "document_root": {"type": "string", "default": "."},
            "php_version": {"type": "string", "default": "8.3"},
        },
    },
    {
        "template_name": "Laravel (Apache + Composer)",
        "application_type": "laravel",
        "description": "Installs PHP, Composer, Apache, dependencies, .env setup, storage permissions, and artisan optimizations.",
        "script_path": "deployment/templates/laravel/deploy.sh",
        "default_port": 80,
        "version": "1.0.0",
        "config_schema_json": {
            "run_migrations": {"type": "boolean", "default": False},
            "php_version": {"type": "string", "default": "8.3"},
        },
    },
    {
        "template_name": "Python Flask (Nginx + Gunicorn + systemd)",
        "application_type": "flask",
        "description": "Installs Python 3, venv, requirements.txt, Gunicorn systemd service, and Nginx reverse proxy.",
        "script_path": "deployment/templates/flask/deploy.sh",
        "default_port": 5000,
        "version": "1.0.0",
        "config_schema_json": {
            "wsgi_entry": {"type": "string", "default": "app:app"},
            "workers": {"type": "integer", "default": 2},
        },
    },
    {
        "template_name": "Python Django (Nginx + Gunicorn + systemd)",
        "application_type": "django",
        "description": "Installs Python 3, venv, requirements, static collection, Gunicorn systemd service, and Nginx.",
        "script_path": "deployment/templates/django/deploy.sh",
        "default_port": 8000,
        "version": "1.0.0",
        "config_schema_json": {
            "wsgi_module": {"type": "string", "default": "config.wsgi:application"},
            "run_migrations": {"type": "boolean", "default": False},
        },
    },
    {
        "template_name": "Node.js (Nginx + PM2)",
        "application_type": "nodejs",
        "description": "Installs Node.js LTS, npm dependencies, PM2 process manager, and Nginx reverse proxy.",
        "script_path": "deployment/templates/nodejs/deploy.sh",
        "default_port": 3000,
        "version": "1.0.0",
        "config_schema_json": {
            "start_script": {"type": "string", "default": "npm start"},
            "node_major": {"type": "integer", "default": 20},
        },
    },
    {
        "template_name": "WordPress (Apache + PHP + MySQL)",
        "application_type": "wordpress",
        "description": "Installs Apache, PHP extensions, WordPress core, wp-config integration, and secure directory permissions.",
        "script_path": "deployment/templates/wordpress/deploy.sh",
        "default_port": 80,
        "version": "1.0.0",
        "config_schema_json": {
            "db_mode": {"type": "string", "default": "external_env"},
        },
    },
]

DEFAULT_PRICING = [
    ("us-east-1", "t2.micro", Decimal("0.01160")),
    ("us-east-1", "t3.micro", Decimal("0.01040")),
    ("us-east-1", "t3.small", Decimal("0.02080")),
    ("us-east-1", "t3.medium", Decimal("0.04160")),
    ("us-east-1", "t3.large", Decimal("0.08320")),
    ("us-west-2", "t3.micro", Decimal("0.01040")),
    ("us-west-2", "t3.small", Decimal("0.02080")),
    ("us-west-2", "t3.medium", Decimal("0.04160")),
    ("ap-south-1", "t3.micro", Decimal("0.01120")),
    ("ap-south-1", "t3.small", Decimal("0.02240")),
    ("ap-south-1", "t3.medium", Decimal("0.04480")),
    ("ap-south-2", "t3.micro", Decimal("0.01120")),
    ("ap-south-2", "t3.small", Decimal("0.02240")),
    ("ap-south-2", "t3.medium", Decimal("0.04480")),
    ("ap-southeast-1", "t3.micro", Decimal("0.01320")),
    ("ap-southeast-1", "t3.small", Decimal("0.02640")),
    ("ap-southeast-1", "t3.medium", Decimal("0.05280")),
    ("eu-west-1", "t3.micro", Decimal("0.01140")),
    ("eu-west-1", "t3.small", Decimal("0.02280")),
    ("eu-west-1", "t3.medium", Decimal("0.04560")),
]


def seed_default_templates() -> int:
    """Insert missing default deployment templates idempotently."""
    added = 0
    for item in DEFAULT_TEMPLATES:
        exists = DeploymentTemplate.query.filter_by(
            template_name=item["template_name"]
        ).first()
        if not exists:
            db.session.add(DeploymentTemplate(**item))
            added += 1
    if added:
        db.session.commit()
    return added


def seed_default_pricing() -> int:
    """Insert missing regional EC2 hourly pricing entries idempotently."""
    added = 0
    for region, instance_type, rate in DEFAULT_PRICING:
        exists = InstancePricing.query.filter_by(
            region=region, instance_type=instance_type
        ).first()
        if not exists:
            db.session.add(
                InstancePricing(
                    region=region,
                    instance_type=instance_type,
                    hourly_rate_usd=rate,
                )
            )
            added += 1
    if added:
        db.session.commit()
    return added
