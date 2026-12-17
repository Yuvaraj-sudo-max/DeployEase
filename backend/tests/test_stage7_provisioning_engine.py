"""Stage 7 tests: Automated EC2 provisioning engine, Section 8 tags, EBS, SG, IMDSv2, and SSM."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import (
    Application,
    AwsAccount,
    AwsRoleConnection,
    Deployment,
    DeploymentConfiguration,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    SecurityGroup,
)
from app.services.aws_provisioning_service import (
    provision_deployment_infrastructure,
    sync_ec2_record_action,
)
from app.services.aws_ssm_service import run_shell_commands


@mock_aws
def test_provision_deployment_infrastructure_cross_account_tags_ebs_imdsv2(app, make_user):
    dev = make_user(email="provdev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()

    sts = boto3.client("sts", region_name="us-east-1")
    acct_id = sts.get_caller_identity()["Account"]
    iam = boto3.client("iam", region_name="us-east-1")
    role_arn = iam.create_role(
        RoleName="DeployEaseCrossAccountRole",
        AssumeRolePolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"AWS": f"arn:aws:iam::{acct_id}:root"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        ),
    )["Role"]["Arn"]

    acct = AwsAccount(
        user_id=dev.id,
        account_name="Cross Account",
        aws_account_id=acct_id,
        connection_type="cross_account_role",
        default_region="us-east-1",
        status="active",
    )
    db.session.add(acct)
    db.session.flush()
    db.session.add(
        AwsRoleConnection(
            aws_account_record_id=acct.id,
            role_arn=role_arn,
            external_id="ext-stage7",
            connection_status="connected",
        )
    )

    app_obj = Application(
        app_name="stage7-flask",
        source_type="zip_upload",
        deployment_type="flask",
        template_id=tpl.id,
        environment_type="production",
        aws_account_record_id=acct.id,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        aws_account_record_id=acct.id,
        region="us-east-1",
        instance_type="t3.small",
        storage_gb=30,
        ami_id=ami_id,
        deployment_status="PROVISIONING",
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()

    cfg = DeploymentConfiguration(
        application_id=app_obj.id,
        deployment_id=dep.id,
        aws_account_record_id=acct.id,
        region="us-east-1",
        os_name="Ubuntu 24.04 LTS",
        ami_id=ami_id,
        resource_profile="standard",
        instance_type="t3.small",
        vcpu=2,
        ram_gib=2.0,
        ebs_size_gb=30,
        ebs_volume_type="gp3",
        ebs_encrypted=True,
        ebs_delete_on_termination=True,
        http_enabled=True,
        https_enabled=True,
        ssh_enabled=False,
        custom_ports_json=[5000],
    )
    db.session.add(cfg)
    db.session.commit()

    res = provision_deployment_infrastructure(
        application=app_obj,
        deployment=dep,
        config=cfg,
        owner_id=dev.id,
        wait_for_ssm=False,
    )
    instance_id = res["instance_id"]
    assert instance_id.startswith("i-")
    assert res["security_group_id"].startswith("sg-")
    assert res["volume_id"].startswith("vol-")

    # Verify AWS EC2 tags & IMDSv2
    inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    assert inst["MetadataOptions"]["HttpTokens"] == "required"
    tag_map = {t["Key"]: t["Value"] for t in inst["Tags"]}
    assert tag_map["Project"] == "DeployEase"
    assert tag_map["ApplicationId"] == str(app_obj.id)
    assert tag_map["DeploymentId"] == str(dep.id)
    assert tag_map["OwnerId"] == str(dev.id)
    assert tag_map["Environment"] == "Production"
    assert tag_map["ManagedBy"] == "DeployEase"

    # Verify DB inventory records
    ec2_rec = Ec2Instance.query.filter_by(instance_id=instance_id).first()
    sg_rec = SecurityGroup.query.filter_by(group_id=res["security_group_id"]).first()
    ebs_rec = EbsVolume.query.filter_by(volume_id=res["volume_id"]).first()
    assert ec2_rec.ram_gib == 2.0
    assert sg_rec is not None
    assert ebs_rec.encrypted is True
    assert ebs_rec.size_gb == 30

    # Verify start/stop/terminate ownership actions
    stopped = sync_ec2_record_action(app_obj, instance_id, "stop")
    assert stopped["state"] == "stopped"
    started = sync_ec2_record_action(app_obj, instance_id, "start")
    assert started["state"] == "running"
    terminated = sync_ec2_record_action(app_obj, instance_id, "terminate")
    assert terminated["state"] == "terminated"


def test_aws_ssm_service_command_execution():
    mock_ssm = MagicMock()
    mock_ssm.describe_instance_information.return_value = {
        "InstanceInformationList": [{"InstanceId": "i-1234", "PingStatus": "Online"}]
    }
    mock_ssm.send_command.return_value = {"Command": {"CommandId": "cmd-abc"}}
    mock_ssm.get_command_invocation.return_value = {
        "Status": "Success",
        "ResponseCode": 0,
        "StandardOutputContent": "Ubuntu 24.04 configured",
        "StandardErrorContent": "",
    }
    mock_session = MagicMock()
    mock_session.client.return_value = mock_ssm

    with patch("app.services.aws_ssm_service.time.sleep", return_value=None):
        out = run_shell_commands(mock_session, "i-1234", "us-east-1", ["echo ok"])

    assert out["transport"] == "ssm"
    assert out["status"] == "Success"
    assert out["exit_code"] == 0
    assert "Ubuntu 24.04" in out["stdout"]
