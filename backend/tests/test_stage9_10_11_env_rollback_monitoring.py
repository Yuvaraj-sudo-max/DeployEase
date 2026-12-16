"""Stages 9, 10, 11 tests: env config masking/snapshots, comparison, rollback, logs, monitoring."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from app.extensions import db
from app.models import (
    Application,
    Deployment,
    DeploymentLog,
    DeploymentTemplate,
    RollbackRecord,
)
from app.services.deployment_service import append_deployment_log
from app.services.env_config_service import snapshot_env_for_deployment
from app.services.monitoring_service import run_single_health_check
from worker import WorkerRunner


def _login(client, email: str):
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "StrongPass!123"}).status_code == 200


def test_env_masking_comparison_and_one_click_rollback(client, app, make_user):
    dev = make_user(email="rbdev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="nodejs").first()
    app_obj = Application(
        app_name="rb-node-app",
        repository_url="https://github.com/acme/node-app",
        branch_name="main",
        deployment_type="nodejs",
        template_id=tpl.id,
        application_port=3000,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    _login(client, dev.email)

    # Save sensitive env var and confirm it is masked in GET
    save_env = client.post(
        f"/api/v1/applications/{app_obj.id}/env",
        json={"variable_name": "DB_PASSWORD", "variable_value": "TopSecret999", "is_sensitive": True},
    )
    assert save_env.status_code == 200
    env_list = client.get(f"/api/v1/applications/{app_obj.id}/env").get_json()["data"]["variables"]
    assert env_list[0]["value"] == "********"
    assert "TopSecret999" not in str(env_list)

    # Create Deployment 1 (v1) and snapshot env
    d1 = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        instance_id="i-00112233",
        public_ip="54.1.2.3",
        repository_branch="main",
        commit_id="aaa111",
        deployment_status="RUNNING",
        deployed_by=dev.id,
    )
    db.session.add(d1)
    db.session.flush()
    snapshot_env_for_deployment(app_obj.id, d1.id)

    # Update env var for Deployment 2
    client.post(
        f"/api/v1/applications/{app_obj.id}/env",
        json={"variable_name": "DB_PASSWORD", "variable_value": "BrokenPass000", "is_sensitive": True},
    )
    d2 = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.small",
        instance_id="i-00112233",
        public_ip="54.1.2.3",
        repository_branch="main",
        commit_id="bbb222",
        deployment_status="FAILED",
        deployed_by=dev.id,
    )
    db.session.add(d2)
    db.session.flush()
    snapshot_env_for_deployment(app_obj.id, d2.id)
    app_obj.active_deployment_id = d2.id
    db.session.commit()

    # Compare d1 vs d2
    cmp_resp = client.get(f"/api/v1/deployments/compare?left_id={d1.id}&right_id={d2.id}")
    assert cmp_resp.status_code == 200
    cmp_data = cmp_resp.get_json()["data"]
    assert cmp_data["config_changes"][0]["change_type"] == "modified"

    # Trigger rollback to d1
    rb_resp = client.post(
        f"/api/v1/applications/{app_obj.id}/rollback",
        json={"target_deployment_id": d1.id, "confirm": True},
    )
    assert rb_resp.status_code == 202
    rb_id = rb_resp.get_json()["data"]["rollback_id"]

    with (
        patch("app.services.rollback_service.execute_remote_commands", return_value={"status": "Success", "exit_code": 0, "stdout": "Restored", "stderr": ""}),
        patch("app.services.monitoring_service.requests.get", return_value=MagicMock(status_code=200)),
    ):
        runner = WorkerRunner(app=app, worker_id="rb-worker")
        assert runner.process_one_job() is True

    rb = db.session.get(RollbackRecord, rb_id)
    assert rb.rollback_status == "Rollback Successful"
    assert db.session.get(Deployment, d1.id).deployment_status == "ROLLED_BACK"


def test_logs_redaction_download_and_health_monitoring(client, make_user):
    dev = make_user(email="mondev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="php").first()
    app_obj = Application(
        app_name="mon-php",
        repository_url="https://github.com/acme/php-app",
        branch_name="main",
        deployment_type="php",
        template_id=tpl.id,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()
    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        public_ip="54.2.3.4",
        repository_branch="main",
        deployment_status="RUNNING",
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.commit()

    append_deployment_log(dep.id, "Secret token ghp_abcd1234567890efgh leaked test", "INFO", "DEPLOY", ["MyRawPass"])

    # Unreachable endpoint marked Unhealthy
    with patch("app.services.monitoring_service.requests.get", side_effect=requests.ConnectionError("Connection refused")):
        probe = run_single_health_check(app_obj, dep)
    assert probe.health_status == "Unhealthy"

    _login(client, dev.email)
    dl = client.get(f"/api/v1/deployments/{dep.id}/logs/download")
    assert dl.status_code == 200
    assert b"ghp_abcd1234567890efgh" not in dl.data
