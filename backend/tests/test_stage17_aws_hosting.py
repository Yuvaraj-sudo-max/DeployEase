"""Stage 17 tests: AWS EC2 Ubuntu 24.04 control-plane hosting scripts & deployment docs validation."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AWS_DEPLOY_DIR = REPO_ROOT / "deployment" / "aws"


def test_stage17_control_plane_scripts_exist_and_follow_hardening_rules():
    expected = (
        "install_dependencies.sh",
        "setup_database.sh",
        "configure_gunicorn.sh",
        "configure_systemd.sh",
        "configure_nginx.sh",
        "deploy.sh",
        "health_check.sh",
    )
    for name in expected:
        script = AWS_DEPLOY_DIR / name
        assert script.exists(), f"Missing Stage 17 script: {name}"
        text = script.read_text(encoding="utf-8")
        assert "set -euo pipefail" in text, f"{name} must enable strict bash flags"

    nginx_txt = (AWS_DEPLOY_DIR / "configure_nginx.sh").read_text(encoding="utf-8")
    assert "60M" in nginx_txt
    assert "certbot" in nginx_txt

    systemd_txt = (AWS_DEPLOY_DIR / "configure_systemd.sh").read_text(encoding="utf-8")
    assert "deployease-web.service" in systemd_txt
    assert "deployease-worker.service" in systemd_txt
    assert "User=deployease" in systemd_txt
    assert "/etc/logrotate.d/deployease" in systemd_txt

    deploy_txt = (AWS_DEPLOY_DIR / "deploy.sh").read_text(encoding="utf-8")
    assert "CONTROL_PLANE_INSTANCE_ID" in deploy_txt
    assert "169.254.169.254/latest/api/token" in deploy_txt
    assert "flask\" db upgrade" in deploy_txt or "flask db upgrade" in deploy_txt


def test_stage17_aws_deployment_doc_references_iam_s3_and_scripts():
    doc = (REPO_ROOT / "AWS_DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "Ubuntu 24.04 LTS" in doc
    assert "deployease-control-plane-policy.json" in doc
    assert "deployease-target-instance-role.json" in doc
    assert "artifact_bucket_policy.json" in doc
    assert "CONTROL_PLANE_INSTANCE_ID" in doc
