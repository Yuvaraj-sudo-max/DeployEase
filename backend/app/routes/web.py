"""Web UI blueprint routes serving all 24 DeployEase pages."""

from __future__ import annotations

from flask import Blueprint, redirect, render_template, url_for
from flask_login import current_user, login_required

from ..middleware.rbac import admin_required

web_bp = Blueprint("web", __name__)


@web_bp.get("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard_page"))
    return redirect(url_for("web.login_page"))


# --- Authentication Pages (1-3) ---

@web_bp.get("/login")
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard_page"))
    return render_template("auth/login.html")


@web_bp.get("/register")
def register_page():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard_page"))
    return render_template("auth/register.html")


@web_bp.get("/reset-password")
def reset_password_page():
    return render_template("auth/reset_password.html")


# --- Core Platform Pages (4-21) ---

@web_bp.get("/dashboard")
@login_required
def dashboard_page():
    return render_template("dashboard/index.html")


@web_bp.get("/applications")
@login_required
def applications_page():
    return render_template("applications/list.html")


@web_bp.get("/applications/new")
@login_required
def add_application_page():
    return render_template("applications/create.html")


@web_bp.get("/applications/<int:app_id>")
@login_required
def application_detail_page(app_id: int):
    return render_template("applications/detail.html", app_id=app_id)


@web_bp.get("/github")
@login_required
def github_page():
    return render_template("applications/github.html")


@web_bp.get("/uploads")
@login_required
def uploads_page():
    return render_template("uploads/index.html")


@web_bp.get("/templates")
@login_required
def templates_page():
    return render_template("templates/list.html")


@web_bp.get("/deploy")
@login_required
def deploy_configure_page():
    return render_template("deployments/configure.html")


@web_bp.get("/deploy/new")
@login_required
def new_deployment_wizard_page():
    return render_template("deployments/new_deployment.html")


@web_bp.get("/deployments/<int:deployment_id>")
@web_bp.get("/deployments/<int:deployment_id>/progress")
@login_required
def deployment_progress_page(deployment_id: int):
    return render_template("deployments/progress.html", deployment_id=deployment_id)


@web_bp.get("/deployments/<int:deployment_id>/success")
@login_required
def deployment_success_page(deployment_id: int):
    return render_template("deployments/success.html", deployment_id=deployment_id)


@web_bp.get("/deployments")
@login_required
def deployment_history_page():
    return render_template("deployments/history.html")


@web_bp.get("/deployments/compare")
@login_required
def deployment_compare_page():
    return render_template("deployments/compare.html")


@web_bp.get("/rollbacks")
@login_required
def rollback_page():
    return render_template("deployments/rollback.html")


@web_bp.get("/env-vars")
@login_required
def env_vars_page():
    return render_template("applications/env_vars.html")


@web_bp.get("/monitoring")
@login_required
def monitoring_page():
    return render_template("monitoring/index.html")


@web_bp.get("/ec2")
@login_required
def ec2_management_page():
    return render_template("resources/ec2.html")


@web_bp.get("/resources")
@login_required
def aws_resources_page():
    return render_template("resources/index.html")


@web_bp.get("/aws-accounts")
@login_required
def aws_accounts_page():
    return render_template("aws/accounts.html")


@web_bp.get("/aws-login")
@login_required
def aws_login_page():
    return render_template("aws/login.html")


@web_bp.get("/costs")
@login_required
def cost_estimation_page():
    return render_template("costs/index.html")


@web_bp.get("/schedules")
@login_required
def schedules_page():
    return render_template("schedules/index.html")


@web_bp.get("/notifications")
@login_required
def notifications_page():
    return render_template("notifications/index.html")


# --- Administrator Pages (22-24) ---

@web_bp.get("/admin")
@admin_required
def admin_dashboard_page():
    return render_template("admin/dashboard.html")


@web_bp.get("/admin/activity-logs")
@admin_required
def admin_activity_logs_page():
    return render_template("admin/activity_logs.html")


@web_bp.get("/admin/users")
@admin_required
def admin_users_page():
    return render_template("admin/users.html")


@web_bp.get("/admin/settings")
@admin_required
def admin_settings_page():
    return render_template("admin/settings.html")
