"""Application HTTP health monitoring service (SRS Module 13)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import requests
from botocore.exceptions import BotoCoreError, ClientError

from ..extensions import db
from ..models import Application, AwsAccount, Deployment, HealthMonitoring
from ..models.base import utcnow
from .aws_iam_service import get_boto3_session_for_account
from .notification_service import create_notification

DEGRADED_LATENCY_MS = 2000.0


def run_single_health_check(
    application: Application,
    deployment: Deployment,
    target_url: str | None = None,
    timeout_seconds: int = 8,
    degraded_threshold_ms: float = DEGRADED_LATENCY_MS,
) -> HealthMonitoring:
    """Perform HTTP GET probe against deployed app and persist health record."""
    url = target_url
    if not url and deployment.public_ip:
        path = application.health_check_path or "/"
        url = f"http://{deployment.public_ip}{path}"

    if not url:
        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status="Unknown",
            error_detail="No public IP or target URL available.",
            checked_at=utcnow(),
        )
        db.session.add(record)
        db.session.commit()
        return record

    previous = (
        HealthMonitoring.query.filter_by(application_id=application.id)
        .order_by(HealthMonitoring.checked_at.desc())
        .first()
    )

    started = time.monotonic()
    try:
        resp = requests.get(url, timeout=timeout_seconds, allow_redirects=True)
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        is_ok_code = 200 <= resp.status_code < 400
        if not is_ok_code:
            status_val = "Unhealthy"
            detail = f"HTTP {resp.status_code}"
        elif elapsed_ms > degraded_threshold_ms:
            status_val = "Degraded"
            detail = f"Slow response ({elapsed_ms} ms > {degraded_threshold_ms} ms threshold)"
        else:
            status_val = "Healthy"
            detail = None

        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status=status_val,
            response_status=resp.status_code,
            response_time=elapsed_ms,
            error_detail=detail,
            checked_at=utcnow(),
        )
    except requests.RequestException as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        record = HealthMonitoring(
            application_id=application.id,
            deployment_id=deployment.id,
            health_status="Unhealthy",
            response_status=None,
            response_time=elapsed_ms,
            error_detail=str(exc)[:490],
            checked_at=utcnow(),
        )

    db.session.add(record)
    db.session.commit()

    # Alert owner if health transitioned into Unhealthy or Degraded
    if record.health_status in ("Unhealthy", "Degraded") and (
        not previous or previous.health_status != record.health_status
    ):
        create_notification(
            user_id=application.created_by,
            title=f"Health Check Alert: {application.app_name}",
            message=f"Application is {record.health_status} ({record.error_detail or record.response_status}).",
            notification_type="warning" if record.health_status == "Degraded" else "error",
            application_id=application.id,
            deployment_id=deployment.id,
        )

    return record


def get_ec2_cloudwatch_metrics(
    application: Application,
    deployment: Deployment | None,
    lookback_minutes: int = 30,
) -> dict[str, Any]:
    """Fetch recent CloudWatch EC2 CPUUtilization & StatusCheckFailed metrics via authorized session."""
    if not deployment or not deployment.instance_id:
        return {"available": False, "reason": "No active EC2 instance attached.", "metrics": {}}

    aws_acct = (
        db.session.get(AwsAccount, deployment.aws_account_record_id or application.aws_account_record_id)
        if (deployment.aws_account_record_id or application.aws_account_record_id)
        else None
    )
    end_time = utcnow()
    start_time = end_time - timedelta(minutes=lookback_minutes)

    try:
        session = get_boto3_session_for_account(aws_acct, region=deployment.region)
        cw = session.client("cloudwatch", region_name=deployment.region)
        metrics_out: dict[str, Any] = {}
        for metric_name, stat, unit in (
            ("CPUUtilization", "Average", "Percent"),
            ("NetworkIn", "Sum", "Bytes"),
            ("StatusCheckFailed", "Maximum", "Count"),
        ):
            resp = cw.get_metric_statistics(
                Namespace="AWS/EC2",
                MetricName=metric_name,
                Dimensions=[{"Name": "InstanceId", "Value": deployment.instance_id}],
                StartTime=start_time,
                EndTime=end_time,
                Period=300,
                Statistics=[stat],
                Unit=unit,
            )
            dps = sorted(resp.get("Datapoints", []), key=lambda x: x["Timestamp"])
            latest_val = dps[-1].get(stat) if dps else None
            metrics_out[metric_name] = {
                "latest": round(float(latest_val), 3) if latest_val is not None else None,
                "unit": unit,
                "datapoints": len(dps),
            }
        return {
            "available": True,
            "instance_id": deployment.instance_id,
            "region": deployment.region,
            "metrics": metrics_out,
        }
    except (ClientError, BotoCoreError, Exception) as exc:
        return {
            "available": False,
            "instance_id": deployment.instance_id,
            "region": deployment.region,
            "reason": str(exc)[:300],
            "metrics": {},
        }
