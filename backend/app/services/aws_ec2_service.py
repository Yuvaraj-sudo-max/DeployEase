"""AWS EC2, Security Group, IAM, and Tagging integration via Boto3 (SRS Module 7 & 14)."""

from __future__ import annotations

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app

from ..extensions import db
from ..models import Application, AwsAccount, Deployment, Ec2Instance, InstanceUptimeLog, ResourceTracking
from ..models.base import utcnow
from .aws_iam_service import get_boto3_session_for_account

logger = logging.getLogger(__name__)


class AWSProvisioningError(Exception):
    """Domain error for AWS Boto3 operations."""

    def __init__(self, code: str, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _standard_tags(
    application: Application, owner_id: int, deployment_id: int | None = None
) -> list[dict[str, str]]:
    tags = [
        {"Key": "Project", "Value": "DeployEase"},
        {"Key": "Application", "Value": application.app_name},
        {"Key": "Environment", "Value": application.environment_type.capitalize()},
        {"Key": "Owner", "Value": str(owner_id)},
    ]
    if deployment_id is not None:
        tags.append({"Key": "DeploymentId", "Value": str(deployment_id)})
    return tags


def verify_aws_connection(region: str = "us-east-1") -> dict[str, Any]:
    """Verify AWS IAM credentials via STS GetCallerIdentity."""
    try:
        sts = boto3.client("sts", region_name=region)
        identity = sts.get_caller_identity()
        return {
            "account_id": identity.get("Account"),
            "arn": identity.get("Arn"),
            "region": region,
        }
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("AWS_AUTH_FAILED", f"AWS connection failed: {exc}", 502) from exc


def resolve_ubuntu_ami(region: str, explicit_ami: str | None = None) -> str:
    """Resolve an official Ubuntu 22.04 LTS AMI ID in the target region."""
    if explicit_ami:
        return explicit_ami.strip()

    try:
        ssm = boto3.client("ssm", region_name=region)
        param = ssm.get_parameter(
            Name="/aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp2/ami-id"
        )
        return param["Parameter"]["Value"]
    except (ClientError, BotoCoreError):
        pass

    try:
        ec2 = boto3.client("ec2", region_name=region)
        images = ec2.describe_images(
            Owners=["099720109477"],
            Filters=[
                {"Name": "name", "Values": ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]},
                {"Name": "state", "Values": ["available"]},
            ],
        ).get("Images", [])
        if images:
            images.sort(key=lambda img: img.get("CreationDate", ""), reverse=True)
            return images[0]["ImageId"]
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("AMI_LOOKUP_FAILED", f"Could not resolve Ubuntu AMI: {exc}", 502) from exc

    raise AWSProvisioningError("AMI_NOT_FOUND", f"No Ubuntu LTS AMI found in {region}.", 404)


def create_security_group(
    application: Application,
    region: str,
    owner_id: int,
    deployment_id: int,
    ssh_cidr: str | None = None,
) -> str:
    """Create a least-privilege Security Group for the application."""
    effective_ssh_cidr = (ssh_cidr or current_app.config.get("ALLOWED_SSH_CIDR") or "").strip()
    if effective_ssh_cidr == "0.0.0.0/0":
        raise AWSProvisioningError(
            "INSECURE_SSH_CIDR",
            "SSH access to 0.0.0.0/0 is strictly prohibited.",
            400,
        )

    ec2 = boto3.client("ec2", region_name=region)
    sg_name = f"deployease-{application.app_name}-{deployment_id}"
    description = f"DeployEase SG for {application.app_name} ({application.environment_type})"
    tags = _standard_tags(application, owner_id, deployment_id)

    try:
        vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}]).get("Vpcs", [])
        if not vpcs:
            vpcs = ec2.describe_vpcs().get("Vpcs", [])
        if not vpcs:
            raise AWSProvisioningError("NO_VPC_FOUND", f"No VPC available in {region}.", 400)
        vpc_id = vpcs[0]["VpcId"]

        sg_resp = ec2.create_security_group(
            GroupName=sg_name[:255],
            Description=description[:255],
            VpcId=vpc_id,
            TagSpecifications=[{"ResourceType": "security-group", "Tags": tags}],
        )
        sg_id = sg_resp["GroupId"]

        ingress_rules = [
            {
                "IpProtocol": "tcp",
                "FromPort": 80,
                "ToPort": 80,
                "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTP public web traffic"}],
            },
            {
                "IpProtocol": "tcp",
                "FromPort": 443,
                "ToPort": 443,
                "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTPS web traffic"}],
            },
        ]

        if effective_ssh_cidr:
            ingress_rules.append(
                {
                    "IpProtocol": "tcp",
                    "FromPort": 22,
                    "ToPort": 22,
                    "IpRanges": [{"CidrIp": effective_ssh_cidr, "Description": "Authorized admin SSH"}],
                }
            )

        ec2.authorize_security_group_ingress(GroupId=sg_id, IpPermissions=ingress_rules)

        db.session.add(
            ResourceTracking(
                application_id=application.id,
                deployment_id=deployment_id,
                resource_id=sg_id,
                resource_type="security_group",
                region=region,
                resource_status="active",
                tags_json={t["Key"]: t["Value"] for t in tags},
                owner_id=owner_id,
                is_shared=False,
            )
        )
        db.session.commit()
        return sg_id
    except AWSProvisioningError:
        raise
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("SG_CREATE_FAILED", f"Security Group creation failed: {exc}", 502) from exc


def build_initial_user_data() -> str:
    """Generate hardened initial cloud-init User Data script for Ubuntu LTS."""
    return """#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
mkdir -p /opt/deployease/apps
if ! command -v curl >/dev/null 2>&1; then
  apt-get update -y -qq && apt-get install -y -qq curl
fi
if ! systemctl is-active --quiet snap.amazon-ssm-agent.amazon-ssm-agent 2>/dev/null && ! systemctl is-active --quiet amazon-ssm-agent 2>/dev/null; then
  if command -v snap >/dev/null 2>&1; then
    snap install amazon-ssm-agent --classic || true
    systemctl enable snap.amazon-ssm-agent.amazon-ssm-agent || true
    systemctl start snap.amazon-ssm-agent.amazon-ssm-agent || true
  fi
fi
"""


def launch_ec2_instance(
    application: Application,
    deployment: Deployment,
    owner_id: int,
    security_group_id: str,
    ami_id: str,
) -> dict[str, str]:
    """Launch an IMDSv2-enforced EC2 instance with standardized DeployEase tags."""
    ec2 = boto3.client("ec2", region_name=deployment.region)
    tags = _standard_tags(application, owner_id, deployment.id)
    tags.append({"Key": "Name", "Value": f"deployease-{application.app_name}-{deployment.id}"})

    params: dict[str, Any] = {
        "ImageId": ami_id,
        "InstanceType": deployment.instance_type,
        "MinCount": 1,
        "MaxCount": 1,
        "SecurityGroupIds": [security_group_id],
        "UserData": build_initial_user_data(),
        "MetadataOptions": {
            "HttpTokens": "required",
            "HttpEndpoint": "enabled",
            "HttpPutResponseHopLimit": 1,
        },
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/sda1",
                "Ebs": {
                    "VolumeSize": deployment.storage_gb,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                },
            }
        ],
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": tags},
            {"ResourceType": "volume", "Tags": tags},
        ],
    }

    workload_profile = current_app.config.get("WORKLOAD_IAM_INSTANCE_PROFILE", "").strip()
    if workload_profile:
        try:
            iam = boto3.client("iam", region_name=deployment.region)
            iam.get_instance_profile(InstanceProfileName=workload_profile)
            params["IamInstanceProfile"] = {"Name": workload_profile}
        except (ClientError, BotoCoreError):
            logger.warning(
                "Workload IAM instance profile '%s' not found; launching without instance profile.",
                workload_profile,
            )

    try:
        resp = ec2.run_instances(**params)
        instance = resp["Instances"][0]
        instance_id = instance["InstanceId"]

        waiter = ec2.get_waiter("instance_running")
        waiter.wait(InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 36})

        desc = ec2.describe_instances(InstanceIds=[instance_id])
        running_inst = desc["Reservations"][0]["Instances"][0]
        public_ip = running_inst.get("PublicIpAddress", "")

        db.session.add(
            ResourceTracking(
                application_id=application.id,
                deployment_id=deployment.id,
                resource_id=instance_id,
                resource_type="ec2_instance",
                region=deployment.region,
                instance_type=deployment.instance_type,
                resource_status="running",
                tags_json={t["Key"]: t["Value"] for t in tags},
                owner_id=owner_id,
                is_shared=False,
            )
        )
        db.session.add(
            InstanceUptimeLog(
                application_id=application.id,
                instance_id=instance_id,
                started_at=utcnow(),
            )
        )
        db.session.commit()
        return {"instance_id": instance_id, "public_ip": public_ip, "state": "running"}
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("EC2_LAUNCH_FAILED", f"EC2 launch failed: {exc}", 502) from exc


def validate_deployease_ownership(resource_id: str, application_id: int) -> ResourceTracking:
    """Verify resource belongs to DeployEase and the target application and is not the control plane."""
    control_plane_id = (current_app.config.get("CONTROL_PLANE_INSTANCE_ID") or "").strip()
    if control_plane_id and resource_id == control_plane_id:
        raise AWSProvisioningError(
            "SELF_PROTECTION_BLOCKED",
            "Refusing operation against the DeployEase control-plane instance.",
            403,
        )

    record = ResourceTracking.query.filter_by(
        resource_id=resource_id, application_id=application_id
    ).first()
    if not record:
        raise AWSProvisioningError(
            "OWNERSHIP_DENIED",
            f"Resource {resource_id} is not tracked under DeployEase ownership for this application.",
            403,
        )
    return record


def _resolve_ec2_client(region: str, application: Application | None = None):
    """Return an EC2 Boto3 client authorized for the application's AWS account (or default role)."""
    aws_acct = None
    if application:
        acct_id = application.aws_account_record_id
        if not acct_id and application.active_deployment_id:
            dep = db.session.get(Deployment, application.active_deployment_id)
            if dep:
                acct_id = dep.aws_account_record_id
        if acct_id:
            aws_acct = db.session.get(AwsAccount, acct_id)
    session = get_boto3_session_for_account(aws_acct, region=region)
    return session.client("ec2", region_name=region)


def get_instance_live_status(
    instance_id: str, region: str, application: Application | None = None
) -> dict[str, Any]:
    """Retrieve live EC2 instance state and public IP."""
    ec2 = _resolve_ec2_client(region, application)
    try:
        desc = ec2.describe_instances(InstanceIds=[instance_id])
        reservations = desc.get("Reservations", [])
        if not reservations or not reservations[0].get("Instances"):
            return {"instance_id": instance_id, "state": "unknown", "public_ip": None}
        inst = reservations[0]["Instances"][0]
        return {
            "instance_id": instance_id,
            "state": inst.get("State", {}).get("Name", "unknown"),
            "public_ip": inst.get("PublicIpAddress"),
            "private_ip": inst.get("PrivateIpAddress"),
            "instance_type": inst.get("InstanceType"),
        }
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("EC2_DESCRIBE_FAILED", f"Failed to inspect instance: {exc}", 502) from exc


def control_ec2_instance(
    application: Application, instance_id: str, region: str, action: str
) -> dict[str, Any]:
    """Start, stop, reboot, or terminate an authorized DeployEase EC2 instance."""
    record = validate_deployease_ownership(instance_id, application.id)
    ec2 = _resolve_ec2_client(region, application)
    ec2_rec = Ec2Instance.query.filter_by(instance_id=instance_id, application_id=application.id).first()

    try:
        if action == "start":
            ec2.start_instances(InstanceIds=[instance_id])
            ec2.get_waiter("instance_running").wait(
                InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 24}
            )
            live = get_instance_live_status(instance_id, region, application=application)
            record.resource_status = "running"
            if ec2_rec:
                ec2_rec.state = "running"
                ec2_rec.public_ip = live.get("public_ip")
                ec2_rec.private_ip = live.get("private_ip")
            # Start new uptime interval if none open
            open_uptime = InstanceUptimeLog.query.filter_by(
                instance_id=instance_id, stopped_at=None
            ).first()
            if not open_uptime:
                db.session.add(
                    InstanceUptimeLog(
                        application_id=application.id,
                        instance_id=instance_id,
                        started_at=utcnow(),
                    )
                )
            # Refresh IP on active deployment
            if application.active_deployment_id and live.get("public_ip"):
                dep = db.session.get(Deployment, application.active_deployment_id)
                if dep:
                    dep.public_ip = live["public_ip"]
                    port = application.application_port or 80
                    dep.application_url = (
                        f"http://{live['public_ip']}/"
                        if port in (80, 443) or application.deployment_type in ("flask", "nodejs", "php", "laravel", "wordpress", "django")
                        else f"http://{live['public_ip']}:{port}/"
                    )
            db.session.commit()
            return live

        if action == "stop":
            ec2.stop_instances(InstanceIds=[instance_id])
            record.resource_status = "stopped"
            if ec2_rec:
                ec2_rec.state = "stopped"
            open_uptime = InstanceUptimeLog.query.filter_by(
                instance_id=instance_id, stopped_at=None
            ).first()
            if open_uptime:
                open_uptime.stopped_at = utcnow()
            db.session.commit()
            return {"instance_id": instance_id, "state": "stopping", "public_ip": None}

        if action == "reboot":
            ec2.reboot_instances(InstanceIds=[instance_id])
            live = get_instance_live_status(instance_id, region, application=application)
            record.resource_status = live.get("state", "running")
            if ec2_rec:
                ec2_rec.state = live.get("state", "running")
            db.session.commit()
            return live

        if action == "terminate":
            ec2.terminate_instances(InstanceIds=[instance_id])
            ec2.get_waiter("instance_terminated").wait(
                InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 24}
            )
            record.resource_status = "terminated"
            record.terminated_at = utcnow()
            if ec2_rec:
                ec2_rec.state = "terminated"
                ec2_rec.terminated_at = utcnow()
            open_uptime = InstanceUptimeLog.query.filter_by(
                instance_id=instance_id, stopped_at=None
            ).first()
            if open_uptime:
                open_uptime.stopped_at = utcnow()
            db.session.commit()
            return {"instance_id": instance_id, "state": "terminated", "public_ip": None}

        raise AWSProvisioningError("INVALID_EC2_ACTION", f"Unsupported EC2 action '{action}'.", 400)
    except AWSProvisioningError:
        raise
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("EC2_ACTION_FAILED", f"EC2 {action} failed: {exc}", 502) from exc


def delete_security_group_if_unused(
    application: Application, sg_id: str, region: str
) -> bool:
    """Delete a platform-created Security Group only if not shared or attached."""
    record = validate_deployease_ownership(sg_id, application.id)
    if record.is_shared:
        return False

    other_active = ResourceTracking.query.filter(
        ResourceTracking.resource_id == sg_id,
        ResourceTracking.application_id != application.id,
        ResourceTracking.resource_status != "deleted",
    ).count()
    if other_active > 0:
        return False

    from ..models import SecurityGroup

    ec2 = _resolve_ec2_client(region, application)
    try:
        ec2.delete_security_group(GroupId=sg_id)
        record.resource_status = "deleted"
        record.terminated_at = utcnow()
        sg_rec = SecurityGroup.query.filter_by(group_id=sg_id, application_id=application.id).first()
        if sg_rec:
            sg_rec.status = "deleted"
            sg_rec.deleted_at = utcnow()
        db.session.commit()
        return True
    except ClientError as exc:
        if "DependencyViolation" in str(exc):
            return False
        raise AWSProvisioningError("SG_DELETE_FAILED", f"Security Group deletion failed: {exc}", 502) from exc
