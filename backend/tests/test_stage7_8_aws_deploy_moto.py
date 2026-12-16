"""Stages 7 & 8 tests: Moto AWS EC2/SG/IMDSv2 provisioning and async deployment worker."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from app.extensions import db
from app.models import Application, BackgroundJob, Deployment, DeploymentTemplate, ResourceTracking
from app.services.aws_ec2_service import (
    AWSProvisioningError,
    create_security_group,
    launch_ec2_instance,
    validate_deployease_ownership,
)
from worker import WorkerRunner


@mock_aws
def test_aws_ec2_provisioning_tags_imdsv2_and_ssh_guard(app, make_user):
    dev = make_user(email="awsdev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="aws-flask-app",
        repository_url="https://github.com/acme/flask-app",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        environment_type="testing",
        application_port=5000,
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        storage_gb=20,
        repository_branch="main",
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.commit()

    # Reject 0.0.0.0/0 SSH
    with pytest.raises(AWSProvisioningError) as exc_info:
        create_security_group(app_obj, "us-east-1", dev.id, dep.id, ssh_cidr="0.0.0.0/0")
    assert exc_info.value.code == "INSECURE_SSH_CIDR"

    sg_id = create_security_group(app_obj, "us-east-1", dev.id, dep.id, ssh_cidr="203.0.113.5/32")
    assert sg_id.startswith("sg-")

    ec2 = boto3.client("ec2", region_name="us-east-1")
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]

    launched = launch_ec2_instance(app_obj, dep, dev.id, sg_id, ami_id)
    instance_id = launched["instance_id"]
    assert instance_id.startswith("i-")

    # Verify IMDSv2 and standard tags in moto EC2
    inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    assert inst["MetadataOptions"]["HttpTokens"] == "required"
    tag_map = {t["Key"]: t["Value"] for t in inst["Tags"]}
    assert tag_map["Project"] == "DeployEase"
    assert tag_map["Application"] == "aws-flask-app"
    assert tag_map["Environment"] == "Testing"

    # Self-protection guard blocks operation if resource matches CONTROL_PLANE_INSTANCE_ID
    app.config["CONTROL_PLANE_INSTANCE_ID"] = instance_id
    with pytest.raises(AWSProvisioningError) as self_err:
        validate_deployease_ownership(instance_id, app_obj.id)
    assert self_err.value.code == "SELF_PROTECTION_BLOCKED"


@mock_aws
def test_end_to_end_async_deployment_worker_lifecycle(client, app, make_user):
    dev = make_user(email="deploydev@example.com")
    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="e2e-flask",
        repository_url="https://github.com/acme/e2e-flask",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        application_port=5000,
        entry_point="app:app",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.commit()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]

    client.post("/api/v1/auth/login", json={"email": dev.email, "password": "StrongPass!123"})
    resp = client.post(
        f"/api/v1/applications/{app_obj.id}/deploy",
        json={
            "region": "us-east-1",
            "instance_type": "t3.micro",
            "storage_gb": 20,
            "ami_id": ami_id,
            "idempotency_key": "deploy-key-1",
        },
    )
    assert resp.status_code == 202
    dep_id = resp.get_json()["data"]["deployment_id"]

    # Duplicate deploy blocked while PENDING
    dup = client.post(
        f"/api/v1/applications/{app_obj.id}/deploy",
        json={"region": "us-east-1", "instance_type": "t3.micro", "idempotency_key": "deploy-key-2"},
    )
    assert dup.status_code == 409

    healthy_http = MagicMock(status_code=200)
    with (
        patch("app.services.validation_service.validate_repository_access", return_value={"private": False}),
        patch("app.services.validation_service.get_branch_commit", return_value={"sha": "deadbeef1234", "message": "init"}),
        patch("app.services.validation_service.list_repo_root_files", return_value={"app.py", "requirements.txt"}),
        patch("app.services.deployment_service.get_branch_commit", return_value={"sha": "deadbeef1234", "message": "init"}),
        patch("app.services.deployment_service.execute_remote_commands", return_value={"status": "Success", "exit_code": 0, "stdout": "Deployed OK", "stderr": ""}),
        patch("app.services.monitoring_service.requests.get", return_value=healthy_http),
    ):
        runner = WorkerRunner(app=app, worker_id="test-worker")
        assert runner.process_one_job() is True

    dep = db.session.get(Deployment, dep_id)
    assert dep.deployment_status == "RUNNING"
    assert dep.commit_id == "deadbeef1234"
    assert dep.instance_id.startswith("i-")
    assert ResourceTracking.query.filter_by(application_id=app_obj.id).count() == 2
    assert BackgroundJob.query.filter_by(deployment_id=dep_id).first().status == "COMPLETED"
