"""Remote command execution on target EC2 instances (SSM primary + Paramiko SSH fallback)."""

from __future__ import annotations

import io
import time
from typing import Any

import boto3
import paramiko
from botocore.exceptions import BotoCoreError, ClientError


class RemoteExecutionError(Exception):
    """Raised when remote execution on target EC2 fails."""


def execute_remote_commands(
    instance_id: str,
    region: str,
    commands: list[str],
    timeout_seconds: int = 600,
    ssh_host: str | None = None,
    ssh_username: str = "ubuntu",
    ssh_private_key_pem: str | None = None,
) -> dict[str, Any]:
    """Run shell commands via AWS SSM Run Command, or secured SSH fallback if configured."""
    if ssh_host and ssh_private_key_pem:
        return execute_remote_commands_ssh(
            host=ssh_host,
            username=ssh_username,
            private_key_pem=ssh_private_key_pem,
            commands=commands,
            timeout_seconds=timeout_seconds,
        )

    ssm = boto3.client("ssm", region_name=region)

    deadline = time.monotonic() + min(120, timeout_seconds)
    online = False
    while time.monotonic() < deadline:
        try:
            info = ssm.describe_instance_information(
                Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]
            ).get("InstanceInformationList", [])
            if info and info[0].get("PingStatus") == "Online":
                online = True
                break
        except (ClientError, BotoCoreError):
            pass
        time.sleep(5)

    if not online:
        raise RemoteExecutionError(
            f"SSM agent on instance {instance_id} did not come online within timeout."
        )

    try:
        resp = ssm.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": commands, "executionTimeout": [str(timeout_seconds)]},
            TimeoutSeconds=timeout_seconds,
        )
        command_id = resp["Command"]["CommandId"]

        poll_deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < poll_deadline:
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
        raise RemoteExecutionError(f"SSM command {command_id} timed out.")
    except (ClientError, BotoCoreError) as exc:
        raise RemoteExecutionError(f"SSM send_command failed: {exc}") from exc


def execute_remote_commands_ssh(
    host: str,
    username: str,
    private_key_pem: str,
    commands: list[str],
    timeout_seconds: int = 600,
    port: int = 22,
) -> dict[str, Any]:
    """Explicitly secured Paramiko SSH fallback for instances without SSM."""
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        pkey = paramiko.Ed25519Key.from_private_key(io.StringIO(private_key_pem))
    except paramiko.SSHException:
        pkey = paramiko.RSAKey.from_private_key(io.StringIO(private_key_pem))

    script = "\n".join(commands)
    try:
        client.connect(
            hostname=host,
            port=port,
            username=username,
            pkey=pkey,
            timeout=15,
            banner_timeout=15,
        )
        _stdin, stdout, stderr = client.exec_command(
            f"sudo bash -s <<'DEPLOYEASE_EOF'\n{script}\nDEPLOYEASE_EOF",
            timeout=timeout_seconds,
        )
        exit_code = stdout.channel.recv_exit_status()
        out_text = stdout.read().decode("utf-8", errors="replace")
        err_text = stderr.read().decode("utf-8", errors="replace")
        return {
            "transport": "ssh",
            "command_id": "ssh-exec",
            "status": "Success" if exit_code == 0 else "Failed",
            "exit_code": exit_code,
            "stdout": out_text,
            "stderr": err_text,
        }
    except Exception as exc:
        raise RemoteExecutionError(f"SSH remote execution failed: {exc}") from exc
    finally:
        client.close()
