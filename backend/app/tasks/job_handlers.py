"""Background job dispatch router for worker.py."""

from __future__ import annotations

from ..models import BackgroundJob


def dispatch_background_job(job: BackgroundJob) -> None:
    """Route background job execution to the appropriate Stage 8/10/13 service."""
    if job.job_type in ("DEPLOY", "REDEPLOY"):
        from ..services.deployment_engine import execute_deployment_pipeline

        execute_deployment_pipeline(job)
    elif job.job_type == "ROLLBACK":
        from ..services.rollback_service import execute_rollback_job

        execute_rollback_job(job)
    elif job.job_type == "DESTROY":
        from ..services.destruction_service import execute_destruction_job

        execute_destruction_job(job)
    else:
        raise ValueError(f"Unsupported background job type: {job.job_type}")
