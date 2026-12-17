"""Automated AWS EC2, Security Group, EBS, and IMDSv2 Provisioning Engine (Section 8)."""

from __future__ import annotations

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app

from ..extensions import db
from ..models import (
    Application,
    AwsAccount,
    Deployment,
    DeploymentConfiguration,
    EbsVolume,
    Ec2Instance,
    InstanceUptimeLog,
    ResourceTracking,
    SecurityGroup,
)
from ..models.base import utcnow
from .aws_ec2_service import AWSProvisioningError, validate_deployease_ownership
from .aws_iam_service import get_boto3_session_for_account
from .aws_ssm_service import wait_for_ssm_online
from .infra_catalog_service import SUPPORTED_OS_OPTIONS, get_instance_spec

logger = logging.getLogger(__name__)


def build_section8_tags(
    application: Application,
    deployment: Deployment,
    owner_id: int,
) -> list[dict[str, str]]:
    """Generate standardized Section 8 resource tags."""
    return [
        {"Key": "Project", "Value": "DeployEase"},
        {"Key": "ApplicationId", "Value": str(application.id)},
        {"Key": "DeploymentId", "Value": str(deployment.id)},
        {"Key": "OwnerId", "Value": str(owner_id)},
        {"Key": "Environment", "Value": application.environment_type.capitalize()},
        {"Key": "ManagedBy", "Value": "DeployEase"},
        {"Key": "Application", "Value": application.app_name},
    ]


def resolve_compatible_ami(
    session: boto3.Session,
    region: str,
    os_name: str = "Ubuntu 24.04 LTS",
    explicit_ami: str | None = None,
) -> str:
    """Resolve Ubuntu 24.04 LTS (or configured Ubuntu LTS) AMI via SSM or EC2 DescribeImages."""
    if explicit_ami:
        return explicit_ami.strip()

    ssm_param = next(
        (o["ssm_param"] for o in SUPPORTED_OS_OPTIONS if o["name"] == os_name),
        SUPPORTED_OS_OPTIONS[0]["ssm_param"],
    )
    try:
        ssm = session.client("ssm", region_name=region)
        return ssm.get_parameter(Name=ssm_param)["Parameter"]["Value"]
    except (ClientError, BotoCoreError):
        pass

    try:
        ec2 = session.client("ec2", region_name=region)
        patterns = (
            ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*", "ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
            if "24.04" in os_name
            else ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
        )
        for pattern in patterns:
            images = ec2.describe_images(
                Owners=["099720109477"],
                Filters=[
                    {"Name": "name", "Values": [pattern]},
                    {"Name": "state", "Values": ["available"]},
                ],
            ).get("Images", [])
            if images:
                images.sort(key=lambda img: img.get("CreationDate", ""), reverse=True)
                return images[0]["ImageId"]
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("AMI_LOOKUP_FAILED", f"AMI lookup failed: {exc}", 502) from exc

    raise AWSProvisioningError("AMI_NOT_FOUND", f"No compatible {os_name} AMI found in {region}.", 404)


def build_hardened_user_data() -> str:
    """Generate Ubuntu 24.04 LTS User Data bootstrap initializing restricted runtime paths and SSM."""
    return """#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

if ! id -u deployease >/dev/null 2>&1; then
  useradd --system --create-home --shell /bin/bash deployease || true
fi

mkdir -p /opt/deployease/apps /opt/deployease/runtime /var/log/deployease
chown -R deployease:deployease /opt/deployease /var/log/deployease
chmod 755 /opt/deployease

if ! command -v curl >/dev/null 2>&1 || ! command -v unzip >/dev/null 2>&1; then
  apt-get update -y -qq && apt-get install -y -qq curl unzip
fi

if ! systemctl is-active --quiet snap.amazon-ssm-agent.amazon-ssm-agent 2>/dev/null \
   && ! systemctl is-active --quiet amazon-ssm-agent 2>/dev/null; then
  if command -v snap >/dev/null 2>&1; then
    snap install amazon-ssm-agent --classic || true
    systemctl enable snap.amazon-ssm-agent.amazon-ssm-agent || true
    systemctl start snap.amazon-ssm-agent.amazon-ssm-agent || true
  fi
fi
"""


def create_configured_security_group(
    session: boto3.Session,
    application: Application,
    deployment: Deployment,
    owner_id: int,
    config: DeploymentConfiguration,
) -> SecurityGroup:
    """Create Security Group strictly enforcing DeploymentConfiguration rules (no 0.0.0.0/0 SSH)."""
    if config.ssh_enabled:
        cidr = (config.authorized_ssh_cidr or "").strip()
        if not cidr or cidr == "0.0.0.0/0":
            raise AWSProvisioningError(
                "INSECURE_SSH_CIDR",
                "SSH requires an explicit authorized IP CIDR and never 0.0.0.0/0.",
                400,
            )

    ec2 = session.client("ec2", region_name=config.region)
    tags = build_section8_tags(application, deployment, owner_id)
    sg_name = f"deployease-{application.app_name}-{deployment.id}"
    description = f"DeployEase SG for {application.app_name} ({application.environment_type})"

    try:
        vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}]).get("Vpcs", [])
        if not vpcs:
            vpcs = ec2.describe_vpcs().get("Vpcs", [])
        if not vpcs:
            raise AWSProvisioningError("NO_VPC_FOUND", f"No VPC available in {config.region}.", 400)
        vpc_id = vpcs[0]["VpcId"]

        sg_id = ec2.create_security_group(
            GroupName=sg_name[:255],
            Description=description[:255],
            VpcId=vpc_id,
            TagSpecifications=[{"ResourceType": "security-group", "Tags": tags}],
        )["GroupId"]

        ingress_rules: list[dict[str, Any]] = []
        if config.http_enabled:
            ingress_rules.append(
                {
                    "IpProtocol": "tcp",
                    "FromPort": 80,
                    "ToPort": 80,
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTP"}],
                }
            )
        if config.https_enabled:
            ingress_rules.append(
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "HTTPS"}],
                }
            )
        if config.ssh_enabled and config.authorized_ssh_cidr:
            ingress_rules.append(
                {
                    "IpProtocol": "tcp",
                    "FromPort": 22,
                    "ToPort": 22,
                    "IpRanges": [{"CidrIp": config.authorized_ssh_cidr.strip(), "Description": "Authorized SSH"}],
                }
            )
        for port in config.custom_ports_json or []:
            p = int(port)
            ingress_rules.append(
                {
                    "IpProtocol": "tcp",
                    "FromPort": p,
                    "ToPort": p,
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": f"Custom port {p}"}],
                }
            )

        if ingress_rules:
            ec2.authorize_security_group_ingress(GroupId=sg_id, IpPermissions=ingress_rules)

        sg_record = SecurityGroup(
            application_id=application.id,
            deployment_id=deployment.id,
            group_id=sg_id,
            group_name=sg_name,
            vpc_id=vpc_id,
            region=config.region,
            ingress_rules_json=ingress_rules,
            is_shared=False,
            status="active",
        )
        db.session.add(sg_record)
        db.session.add(
            ResourceTracking(
                application_id=application.id,
                deployment_id=deployment.id,
                resource_id=sg_id,
                resource_type="security_group",
                region=config.region,
                resource_status="active",
                tags_json={t["Key"]: t["Value"] for t in tags},
                owner_id=owner_id,
                is_shared=False,
            )
        )
        db.session.commit()
        return sg_record
    except AWSProvisioningError:
        raise
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("SG_CREATE_FAILED", f"Security Group creation failed: {exc}", 502) from exc


def provision_deployment_infrastructure(
    application: Application,
    deployment: Deployment,
    config: DeploymentConfiguration,
    owner_id: int,
    wait_for_ssm: bool = False,
) -> dict[str, Any]:
    """Full Section 8 provisioning: IAM session -> AMI -> SG -> IMDSv2 EC2 + EBS -> DB inventory."""
    aws_acct = (
        db.session.get(AwsAccount, config.aws_account_record_id)
        if config.aws_account_record_id
        else None
    )
    session = get_boto3_session_for_account(aws_acct, region=config.region)

    # 1. Verify active STS identity & EC2 region access
    try:
        sts = session.client("sts", region_name=config.region)
        sts.get_caller_identity()
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("AWS_AUTH_FAILED", f"AWS authorization failed: {exc}", 403) from exc

    # 2. Resolve AMI and Security Group
    ami_id = resolve_compatible_ami(
        session, config.region, os_name=config.os_name, explicit_ami=config.ami_id or deployment.ami_id
    )
    config.ami_id = ami_id
    deployment.ami_id = ami_id

    sg_record = create_configured_security_group(
        session, application, deployment, owner_id, config
    )
    deployment.security_group_id = sg_record.group_id

    # 3. Launch IMDSv2-enforced EC2 with EBS encryption & standardized tags
    ec2 = session.client("ec2", region_name=config.region)
    tags = build_section8_tags(application, deployment, owner_id)
    inst_tags = tags + [{"Key": "Name", "Value": f"deployease-{application.app_name}-{deployment.id}"}]

    run_params: dict[str, Any] = {
        "ImageId": ami_id,
        "InstanceType": config.instance_type,
        "MinCount": 1,
        "MaxCount": 1,
        "SecurityGroupIds": [sg_record.group_id],
        "UserData": build_hardened_user_data(),
        "MetadataOptions": {
            "HttpTokens": "required",
            "HttpEndpoint": "enabled",
            "HttpPutResponseHopLimit": 1,
        },
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/sda1",
                "Ebs": {
                    "VolumeSize": config.ebs_size_gb,
                    "VolumeType": config.ebs_volume_type,
                    "Encrypted": config.ebs_encrypted,
                    "DeleteOnTermination": config.ebs_delete_on_termination,
                },
            }
        ],
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": inst_tags},
            {"ResourceType": "volume", "Tags": tags},
        ],
    }

    profile_name = (current_app.config.get("WORKLOAD_IAM_INSTANCE_PROFILE") or "").strip()
    attached_profile = None
    if profile_name:
        try:
            iam = session.client("iam", region_name=config.region)
            iam.get_instance_profile(InstanceProfileName=profile_name)
            run_params["IamInstanceProfile"] = {"Name": profile_name}
            attached_profile = profile_name
        except (ClientError, BotoCoreError):
            logger.warning("Instance profile '%s' unavailable; continuing without IAM profile.", profile_name)

    try:
        resp = ec2.run_instances(**run_params)
        instance_id = resp["Instances"][0]["InstanceId"]

        ec2.get_waiter("instance_running").wait(
            InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 36}
        )
        desc = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
        public_ip = desc.get("PublicIpAddress")
        private_ip = desc.get("PrivateIpAddress")

        volume_id = None
        bdms = desc.get("BlockDeviceMappings", [])
        if bdms and "Ebs" in bdms[0]:
            volume_id = bdms[0]["Ebs"].get("VolumeId")

        spec = get_instance_spec(config.instance_type) or {}
        ssm_status = "Pending"
        if wait_for_ssm:
            is_online = wait_for_ssm_online(session, instance_id, config.region, timeout_seconds=180)
            ssm_status = "Online" if is_online else "Timeout"

        ec2_rec = Ec2Instance(
            application_id=application.id,
            deployment_id=deployment.id,
            aws_account_record_id=config.aws_account_record_id,
            instance_id=instance_id,
            region=config.region,
            instance_type=config.instance_type,
            vcpu=spec.get("vcpu", config.vcpu),
            ram_gib=spec.get("ram_gib", config.ram_gib),
            ami_id=ami_id,
            public_ip=public_ip,
            private_ip=private_ip,
            state="running",
            ssm_status=ssm_status,
            instance_profile_name=attached_profile,
            tags_json={t["Key"]: t["Value"] for t in inst_tags},
        )
        db.session.add(ec2_rec)
        db.session.flush()

        ebs_rec = EbsVolume(
            application_id=application.id,
            deployment_id=deployment.id,
            ec2_instance_record_id=ec2_rec.id,
            volume_id=volume_id,
            size_gb=config.ebs_size_gb,
            volume_type=config.ebs_volume_type,
            encrypted=config.ebs_encrypted,
            delete_on_termination=config.ebs_delete_on_termination,
            retention_policy="delete" if config.ebs_delete_on_termination else "retain",
            status="in-use",
        )
        db.session.add(ebs_rec)
        db.session.add(
            ResourceTracking(
                application_id=application.id,
                deployment_id=deployment.id,
                resource_id=instance_id,
                resource_type="ec2_instance",
                region=config.region,
                instance_type=config.instance_type,
                resource_status="running",
                tags_json={t["Key"]: t["Value"] for t in inst_tags},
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

        deployment.instance_id = instance_id
        deployment.public_ip = public_ip
        db.session.commit()

        return {
            "instance_id": instance_id,
            "public_ip": public_ip,
            "private_ip": private_ip,
            "security_group_id": sg_record.group_id,
            "volume_id": volume_id,
            "ami_id": ami_id,
            "ssm_status": ssm_status,
        }
    except (ClientError, BotoCoreError) as exc:
        raise AWSProvisioningError("EC2_PROVISION_FAILED", f"EC2 provisioning failed: {exc}", 502) from exc


def sync_ec2_record_action(
    application: Application,
    instance_id: str,
    action: str,
) -> dict[str, Any]:
    """Execute start/stop/reboot/terminate on an authorized Ec2Instance using its AWS account session."""
    validate_deployease_ownership(instance_id, application.id)
    ec2_rec = Ec2Instance.query.filter_by(
        instance_id=instance_id, application_id=application.id
    ).first()
    if not ec2_rec:
        raise AWSProvisioningError("NOT_FOUND", "EC2 instance inventory record not found.", 404)

    aws_acct = (
        db.session.get(AwsAccount, ec2_rec.aws_account_record_id)
        if ec2_rec.aws_account_record_id
        else None
    )
    session = get_boto3_session_for_account(aws_acct, region=ec2_rec.region)
    ec2 = session.client("ec2", region_name=ec2_rec.region)

    if action == "start":
        ec2.start_instances(InstanceIds=[instance_id])
        ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
        desc = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
        ec2_rec.state = "running"
        ec2_rec.public_ip = desc.get("PublicIpAddress")
        ec2_rec.private_ip = desc.get("PrivateIpAddress")
    elif action == "stop":
        ec2.stop_instances(InstanceIds=[instance_id])
        ec2_rec.state = "stopped"
    elif action == "reboot":
        ec2.reboot_instances(InstanceIds=[instance_id])
        ec2_rec.state = "running"
    elif action == "terminate":
        ec2.terminate_instances(InstanceIds=[instance_id])
        ec2.get_waiter("instance_terminated").wait(InstanceIds=[instance_id])
        ec2_rec.state = "terminated"
        ec2_rec.terminated_at = utcnow()
    else:
        raise AWSProvisioningError("INVALID_ACTION", f"Unsupported EC2 action '{action}'.", 400)

    db.session.commit()
    return {
        "instance_id": ec2_rec.instance_id,
        "state": ec2_rec.state,
        "public_ip": ec2_rec.public_ip,
        "private_ip": ec2_rec.private_ip,
    }
