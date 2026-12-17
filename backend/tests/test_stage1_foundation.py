"""Stage 1 tests: application factory, health endpoint, crypto, and worker locking."""

from __future__ import annotations

from datetime import timedelta

from app.extensions import db
from app.models import Application, BackgroundJob, DeploymentTemplate
from app.models.base import utcnow
from app.utils.crypto import decrypt_secret, encrypt_secret, redact_secrets
from worker import WorkerRunner


def test_health_endpoint(client):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "success"
    assert body["data"]["database"] == "connected"


def test_default_seeds_created(app):
    templates = DeploymentTemplate.query.all()
    assert len(templates) == 7
    types = {t.application_type for t in templates}
    assert types == {
        "static_html",
        "php",
        "laravel",
        "flask",
        "django",
        "nodejs",
        "wordpress",
    }


def test_secret_encryption_and_redaction(app):
    encrypted = encrypt_secret("super-secret-db-password")
    assert encrypted != "super-secret-db-password"
    assert decrypt_secret(encrypted) == "super-secret-db-password"

    sample_log = (
        "Cloning https://x-access-token:ghp_1234567890abcdef@github.com/org/repo.git "
        "with token=github_pat_9876543210xyz"
    )
    redacted = redact_secrets(sample_log)
    assert "ghp_1234567890abcdef" not in redacted
    assert "github_pat_9876543210xyz" not in redacted


def test_worker_stale_job_recovery(app, make_user):
    dev = make_user()
    template = DeploymentTemplate.query.first()
    application = Application(
        app_name="sample-worker-app",
        repository_url="https://github.com/example/repo",
        branch_name="main",
        deployment_type=template.application_type,
        template_id=template.id,
        created_by=dev.id,
    )
    db.session.add(application)
    db.session.flush()

    stale_job = BackgroundJob(
        job_type="DEPLOY",
        application_id=application.id,
        payload_json={"test": True},
        status="RUNNING",
        attempts=1,
        max_attempts=2,
        locked_by="crashed-worker",
        locked_until=utcnow() - timedelta(minutes=10),
    )
    db.session.add(stale_job)
    db.session.commit()

    runner = WorkerRunner(app=app, worker_id="test-worker")
    recovered = runner.recover_stale_jobs()
    assert recovered == 1

    refreshed = db.session.get(BackgroundJob, stale_job.id)
    assert refreshed.status == "QUEUED"
    assert refreshed.locked_by is None
