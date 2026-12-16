"""Stage 17 Automated Control-Plane EC2 Provisioner (Boto3).

Provisions IAM roles/instance profiles, a hardened Security Group, and an Ubuntu 22.04
LTS EC2 control-plane instance using the standard AWS SDK credential chain
(~/.aws/credentials, IAM SSO, or environment variables). Never hardcodes AWS keys.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT_DIR = Path(__file__).resolve().parent.parent


def _ensure_iam_role_and_profile(
    iam,
    role_name: str,
    profile_name: str,
    policy_name: str,
    policy_doc_path: Path,
) -> None:
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "ec2.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    try:
        iam.get_role(RoleName=role_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            iam.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=json.dumps(trust_policy),
                Description=f"DeployEase role: {role_name}",
            )
            print(f"Created IAM role: {role_name}")
        else:
            raise

    policy_doc = policy_doc_path.read_text(encoding="utf-8")
    iam.put_role_policy(
        RoleName=role_name, PolicyName=policy_name, PolicyDocument=policy_doc
    )

    try:
        profile = iam.get_instance_profile(InstanceProfileName=profile_name)
        roles = [r["RoleName"] for r in profile["InstanceProfile"].get("Roles", [])]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            iam.create_instance_profile(InstanceProfileName=profile_name)
            print(f"Created IAM instance profile: {profile_name}")
            roles = []
        else:
            raise

    if role_name not in roles:
        iam.add_role_to_instance_profile(
            InstanceProfileName=profile_name, RoleName=role_name
        )
        time.sleep(8)


def _build_control_plane_user_data(repo_url: str, branch: str, region: str) -> str:
    repo_b64 = base64.b64encode(repo_url.encode("utf-8")).decode("ascii")
    branch_b64 = base64.b64encode(branch.encode("utf-8")).decode("ascii")
    return f"""#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

apt-get update -y -qq
apt-get install -y -qq python3 python3-pip python3-venv mysql-server nginx git curl logrotate openssl

systemctl enable mysql nginx
systemctl start mysql nginx

REPO_URL=$(echo '{repo_b64}' | base64 -d)
BRANCH=$(echo '{branch_b64}' | base64 -d)

mkdir -p /opt/deployease /etc/deployease /var/log/deployease
chmod 750 /etc/deployease

if [ ! -d /opt/deployease/platform/.git ]; then
  git clone --branch "$BRANCH" "$REPO_URL" /opt/deployease/platform
fi

DB_PASS=$(openssl rand -hex 20)
SECRET_KEY=$(openssl rand -hex 32)
MASTER_KEY=$(python3 -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())")

INSTANCE_ID=$(curl -s -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60" | xargs -I{{}} curl -s -H "X-aws-ec2-metadata-token: {{}}" http://169.254.169.254/latest/meta-data/instance-id)

DB_PASS="$DB_PASS" bash /opt/deployease/platform/deployment/aws/setup_database.sh
bash /opt/deployease/platform/deployment/aws/configure_gunicorn.sh

cat > /etc/deployease/deployease.env <<ENVEOF
FLASK_ENV=production
SECRET_KEY=$SECRET_KEY
DEPLOYEASE_MASTER_KEY=$MASTER_KEY
DATABASE_URL=mysql+pymysql://deployease_user:$DB_PASS@127.0.0.1:3306/deployease
AWS_DEFAULT_REGION={region}
WORKLOAD_IAM_INSTANCE_PROFILE=DeployEase-Workload-Profile
CONTROL_PLANE_INSTANCE_ID=$INSTANCE_ID
SESSION_COOKIE_SECURE=False
ENVEOF
chmod 600 /etc/deployease/deployease.env

bash /opt/deployease/platform/deployment/aws/configure_systemd.sh
bash /opt/deployease/platform/deployment/aws/configure_nginx.sh
bash /opt/deployease/platform/deployment/aws/deploy.sh
bash /opt/deployease/platform/deployment/aws/health_check.sh
"""


def provision_control_plane(
    region: str,
    instance_type: str,
    ssh_cidr: str,
    repo_url: str,
    branch: str,
    key_name: str | None = None,
) -> dict[str, str]:
    if ssh_cidr.strip() == "0.0.0.0/0":
        raise ValueError("SSH CIDR 0.0.0.0/0 is prohibited. Use your /32 IP.")

    sts = boto3.client("sts", region_name=region)
    identity = sts.get_caller_identity()
    print(f"Authenticated AWS Account: {identity['Account']} ({identity['Arn']})")

    iam = boto3.client("iam", region_name=region)
    _ensure_iam_role_and_profile(
        iam,
        role_name="DeployEase-Workload-Role",
        profile_name="DeployEase-Workload-Profile",
        policy_name="DeployEaseWorkloadPolicy",
        policy_doc_path=ROOT_DIR / "infrastructure" / "iam" / "workload_policy.json",
    )
    _ensure_iam_role_and_profile(
        iam,
        role_name="DeployEase-ControlPlane-Role",
        profile_name="DeployEase-ControlPlane-Profile",
        policy_name="DeployEaseControlPlanePolicy",
        policy_doc_path=ROOT_DIR / "infrastructure" / "iam" / "control_plane_policy.json",
    )

    ec2 = boto3.client("ec2", region_name=region)
    ssm = boto3.client("ssm", region_name=region)
    ami_id = ssm.get_parameter(
        Name="/aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp2/ami-id"
    )["Parameter"]["Value"]

    vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}]).get("Vpcs", [])
    if not vpcs:
        vpcs = ec2.describe_vpcs().get("Vpcs", [])
    vpc_id = vpcs[0]["VpcId"]

    sg_name = f"deployease-control-plane-sg-{int(time.time())}"
    sg_id = ec2.create_security_group(
        GroupName=sg_name,
        Description="DeployEase Control Plane Security Group",
        VpcId=vpc_id,
        TagSpecifications=[
            {
                "ResourceType": "security-group",
                "Tags": [
                    {"Key": "Project", "Value": "DeployEase"},
                    {"Key": "Role", "Value": "ControlPlane"},
                ],
            }
        ],
    )["GroupId"]

    ec2.authorize_security_group_ingress(
        GroupId=sg_id,
        IpPermissions=[
            {"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
            {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": ssh_cidr}]},
        ],
    )

    run_params = {
        "ImageId": ami_id,
        "InstanceType": instance_type,
        "MinCount": 1,
        "MaxCount": 1,
        "SecurityGroupIds": [sg_id],
        "IamInstanceProfile": {"Name": "DeployEase-ControlPlane-Profile"},
        "UserData": _build_control_plane_user_data(repo_url, branch, region),
        "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
        "BlockDeviceMappings": [
            {"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 30, "VolumeType": "gp3"}}
        ],
        "TagSpecifications": [
            {
                "ResourceType": "instance",
                "Tags": [
                    {"Key": "Name", "Value": "DeployEase-ControlPlane"},
                    {"Key": "Project", "Value": "DeployEase"},
                    {"Key": "Role", "Value": "ControlPlane"},
                ],
            }
        ],
    }
    if key_name:
        run_params["KeyName"] = key_name

    instance_id = ec2.run_instances(**run_params)["Instances"][0]["InstanceId"]
    print(f"Launching EC2 Control Plane {instance_id}...")
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    public_ip = inst.get("PublicIpAddress", "")
    return {"instance_id": instance_id, "security_group_id": sg_id, "public_ip": public_ip}


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision DeployEase Control Plane on AWS EC2")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--instance-type", default="t3.small")
    parser.add_argument("--ssh-cidr", required=True, help="Your /32 IP CIDR (never 0.0.0.0/0)")
    parser.add_argument("--repo-url", required=True, help="GitHub HTTPS URL containing DeployEase")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--key-name", default=None)
    args = parser.parse_args()

    result = provision_control_plane(
        region=args.region,
        instance_type=args.instance_type,
        ssh_cidr=args.ssh_cidr,
        repo_url=args.repo_url,
        branch=args.branch,
        key_name=args.key_name,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
