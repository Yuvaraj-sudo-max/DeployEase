"""Background worker and scheduler process for DeployEase.

Claims queued jobs from MySQL (`background_jobs`) with lease locking,
recovers stale locks after worker restarts, runs periodic health probes,
and executes scheduled EC2 operations.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import time
from datetime import timedelta

from app import create_app
from app.extensions import db
from app.models import BackgroundJob
from app.models.base import utcnow

logger = logging.getLogger("deployease.worker")


class WorkerRunner:
    """Crash-safe database-backed worker loop."""

    def __init__(self, app=None, worker_id: str | None = None) -> None:
        self.app = app or create_app(os.environ.get("FLASK_ENV", "development"))
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.running = True

    def stop(self, *_args) -> None:
        """Handle graceful shutdown signals."""
        logger.info("Shutdown signal received for worker %s", self.worker_id)
        self.running = False

    def recover_stale_jobs(self) -> int:
        """Re-queue jobs whose lease expired due to a prior worker crash."""
        now = utcnow()
        stale_jobs = BackgroundJob.query.filter(
            BackgroundJob.status == "RUNNING",
            BackgroundJob.locked_until.isnot(None),
            BackgroundJob.locked_until < now,
        ).all()
        recovered = 0
        for job in stale_jobs:
            if job.attempts >= job.max_attempts:
                job.status = "FAILED"
                job.last_error = "Exceeded max attempts after worker lease expiration."
            else:
                job.status = "QUEUED"
                job.locked_by = None
                job.locked_until = None
            recovered += 1
        if recovered:
            db.session.commit()
            logger.warning("Recovered %d stale background job(s)", recovered)
        return recovered

    def claim_next_job(self) -> BackgroundJob | None:
        """Claim one queued job atomically using row-level locking."""
        now = utcnow()
        lease_seconds = self.app.config.get("JOB_LEASE_SECONDS", 300)
        query = (
            BackgroundJob.query.filter(BackgroundJob.status == "QUEUED")
            .order_by(BackgroundJob.id.asc())
        )
        # Use SKIP LOCKED on dialects that support it (MySQL 8+)
        if db.engine.dialect.name == "mysql":
            query = query.with_for_update(skip_locked=True)

        job = query.first()
        if not job:
            return None

        job.status = "RUNNING"
        job.attempts += 1
        job.locked_by = self.worker_id
        job.locked_until = now + timedelta(seconds=lease_seconds)
        db.session.commit()
        return job

    def process_one_job(self) -> bool:
        """Claim and execute a single queued job if available."""
        job = self.claim_next_job()
        if not job:
            return False

        logger.info("Executing job id=%s type=%s app_id=%s", job.id, job.job_type, job.application_id)
        try:
            self._dispatch(job)
            job.status = "COMPLETED"
            job.locked_by = None
            job.locked_until = None
            db.session.commit()
        except Exception as exc:
            logger.exception("Job id=%s failed: %s", job.id, exc)
            db.session.rollback()
            refreshed = db.session.get(BackgroundJob, job.id)
            if refreshed:
                refreshed.last_error = str(exc)
                refreshed.locked_by = None
                refreshed.locked_until = None
                refreshed.status = "FAILED"
                db.session.commit()
        return True

    def _dispatch(self, job: BackgroundJob) -> None:
        """Route claimed job to its domain task handler."""
        from app.tasks.job_handlers import dispatch_background_job

        dispatch_background_job(job)

    def run_forever(self) -> None:
        """Main worker loop."""
        poll_interval = self.app.config.get("WORKER_POLL_INTERVAL", 3)
        logger.info("DeployEase worker %s started (poll=%ss)", self.worker_id, poll_interval)
        last_periodic = 0.0
        with self.app.app_context():
            from app.services.scheduler_service import process_due_schedules
            from app.tasks.health_worker import run_due_health_checks

            while self.running:
                try:
                    self.recover_stale_jobs()
                    processed = self.process_one_job()

                    now_mono = time.monotonic()
                    if now_mono - last_periodic >= 30.0:
                        run_due_health_checks()
                        process_due_schedules()
                        last_periodic = now_mono

                    if not processed:
                        time.sleep(poll_interval)
                except Exception as exc:
                    logger.exception("Worker loop error: %s", exc)
                    time.sleep(poll_interval)


if __name__ == "__main__":
    runner = WorkerRunner()
    signal.signal(signal.SIGINT, runner.stop)
    signal.signal(signal.SIGTERM, runner.stop)
    runner.run_forever()
