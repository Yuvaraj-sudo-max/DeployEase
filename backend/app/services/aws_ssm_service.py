"""AWS Systems Manager (SSM) readiness check and remote command service (Section 8 & 22)."""

from __future__ import annotations

import time
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError


class AwsSsmError(Exception):
    """Raised when AWS Systems Manager registration or command execution fails."""


def wait_for_ssm_online(
    session: boto3.Session,
    instance_id: str,
    region: str,
    timeout_seconds: int = 180,
    poll_interval: int = 5,
) -> bool:
    """Wait for an EC2 instance to register online with AWS Systems Manager."""
    ssm = session.client("ssm", region_name=region)
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            info = ssm.describe_instance_information(
                Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]
            ).get("InstanceInformationList", [])
            if info and info[0].get("PingStatus") == "Online":
                return True
        except (ClientError, BotoCoreError):
            pass
        time.sleep(poll_interval)
    return False


def run_shell_commands(
    session: boto3.Session,
    instance_id: str,
    region: str,
    commands: list[str],
    timeout_seconds: int = 600,
    wait_online_seconds: int = 120,
) -> dict[str, Any]:
    """Execute commands on a target EC2 instance via SSM AWS-RunShellScript."""
    if wait_online_seconds > 0:
        online = wait_for_ssm_online(
            session, instance_id, region, timeout_seconds=wait_online_seconds
        )
        if not online:
            raise AwsSsmError(
                f"SSM agent on instance {instance_id} did not come online within {wait_online_seconds}s."
            )

    ssm = session.client("ssm", region_name=region)
    try:
        resp = ssm.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": commands, "executionTimeout": [str(timeout_seconds)]},
            TimeoutSeconds=timeout_seconds,
        )
        command_id = resp["Command"]["CommandId"]

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            time.sleep(3)
            inv = ssm.get_command_invocation(
                CommandId=command_id, InstanceId=instance_id
            )
            status = inv.get("Status")
            if status in ("Success", "Failed", "Cancelled", "TimedOut"):
                return {
                    "transport": "ssm",
                    "command_id": command_id,
                    "status": status,
                    "exit_code": inv.get("ResponseCode", -1),
                    "stdout": inv.get("StandardOutputContent", ""),
                    "stderr": inv.get("StandardErrorContent", ""),
                }
        raise AwsSsmError(f"SSM command {command_id} timed out after {timeout_seconds}s.")
    except (ClientError, BotoCoreError) as exc:
        raise AwsSsmError(f"SSM command execution failed: {exc}") from exc
