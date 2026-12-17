"""Stage 14 tests: S3 ZIP rollback restoration, EBS retention destruction, shared SG & control-plane guards."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import (
    Application,
    ApplicationArtifact,
    Deployment,
    DeploymentLog,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    ResourceTracking,
    SecurityGroup,
)
from app.services.env_config_service import snapshot_env_for_deployment
from worker import WorkerRunner


@mock_aws
def test_stage14_zip_rollback_with_s3_fallback_and_redaction(client, app, make_user):
    dev = make_user(email="stage14rb@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    tpl = DeploymentTemplate.query.filter_by(application_type="django").first()
    app_obj = Application(
        app_name="stage14-zip-django",
        source_type="zip_upload",
        deployment_type="django",
        template_id=tpl.id,
        application_port=8000,
        web_server="nginx",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    assert (
        client.post(
            f"/api/v1/applications/{app_obj.id}/env",
            json={"variable_name": "SECRET_KEY", "variable_value": "DjangoRollSecret123", "is_sensitive": True},
        ).status_code
        == 200
    )

    # Seed S3 bucket & artifact for d1
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="deployease-test-rb")
    s3.put_object(Bucket="deployease-test-rb", Key="artifacts/s14/v1.zip", Body=b"PK\x03\x04")

    d1 = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.small",
        instance_id="i-0s14rb111",
        public_ip="54.22.33.44",
        deployment_status="RUNNING",
        progress_pct=100,
        deployed_by=dev.id,
    )
    db.session.add(d1)
    db.session.flush()
    snapshot_env_for_deployment(app_obj.id, d1.id)
    db.session.add(
        ApplicationArtifact(
            application_id=app_obj.id,
            deployment_id=d1.id,
            original_filename="v1.zip",
            file_size_bytes=512,
            sha256_checksum="b" * 64,
            s3_bucket="deployease-test-rb",
            s3_key="artifacts/s14/v1.zip",
            scan_status="clean",
            validation_status="valid",
            uploaded_by=dev.id,
        )
    )

    d2 = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.small",
        instance_id="i-0s14rb111",
        public_ip="54.22.33.44",
        deployment_status="FAILED",
        deployed_by=dev.id,
    )
    db.session.add(d2)
    db.session.flush()
    app_obj.active_deployment_id = d2.id
    db.session.commit()

    rb_req = client.post(
        f"/api/v1/applications/{app_obj.id}/rollback",
        json={"target_deployment_id": d1.id, "confirm": True},
    )
    assert rb_req.status_code == 202

    captured: list[str] = []

    def _capture_rb(instance_id, region, commands):
        captured.extend(commands)
        return {"status": "Success", "exit_code": 0, "stdout": "Rollback OK", "stderr": ""}

    healthy = MagicMock(status_code=200)
    with (
        patch("app.services.rollback_service.execute_remote_commands", side_effect=_capture_rb),
        patch("app.services.monitoring_service.requests.get", return_value=healthy),
    ):
        runner = WorkerRunner(app=app, worker_id="s14-rb-worker")
        assert runner.process_one_job() is True

    assert db.session.get(Deployment, d1.id).deployment_status == "ROLLED_BACK"
    assert db.session.get(Deployment, d1.id).progress_pct == 100
    joined = "\n".join(captured)
    assert "SOURCE_TYPE=zip_upload" in joined
    assert "ARTIFACT_URL=" in joined
    assert "systemctl restart deployease-stage14-zip-django" in joined

    logs = "\n".join(l.log_content for l in DeploymentLog.query.filter_by(deployment_id=d1.id).all())
    assert "DjangoRollSecret123" not in logs


@mock_aws
def test_stage14_safe_destruction_ebs_retention_and_control_plane_guard(client, app, make_user):
    dev = make_user(email="stage14dest@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    tpl = DeploymentTemplate.query.filter_by(application_type="flask").first()
    app_obj = Application(
        app_name="stage14-prod-app",
        source_type="github",
        repository_url="https://github.com/acme/s14prod",
        branch_name="main",
        deployment_type="flask",
        template_id=tpl.id,
        environment_type="production",
        current_status="Running",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    vpc_id = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    sg_own = ec2.create_security_group(GroupName="s14-own-sg", Description="own", VpcId=vpc_id)["GroupId"]
    sg_shared = ec2.create_security_group(GroupName="s14-shared-sg", Description="shared", VpcId=vpc_id)["GroupId"]
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]
    iid = ec2.run_instances(ImageId=ami_id, InstanceType="t3.micro", MinCount=1, MaxCount=1, SecurityGroupIds=[sg_own])["Instances"][0]["InstanceId"]

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.micro",
        instance_id=iid,
        security_group_id=sg_own,
        deployment_status="RUNNING",
        progress_pct=100,
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()
    app_obj.active_deployment_id = dep.id

    ec2_rec = Ec2Instance(
        application_id=app_obj.id,
        deployment_id=dep.id,
        instance_id=iid,
        region="us-east-1",
        instance_type="t3.micro",
        state="running",
    )
    db.session.add(ec2_rec)
    db.session.flush()

    vol_del = EbsVolume(
        application_id=app_obj.id,
        deployment_id=dep.id,
        ec2_instance_record_id=ec2_rec.id,
        volume_id="vol-del-1",
        size_gb=20,
        volume_type="gp3",
        retention_policy="delete",
        status="in-use",
    )
    vol_ret = EbsVolume(
        application_id=app_obj.id,
        deployment_id=dep.id,
        ec2_instance_record_id=ec2_rec.id,
        volume_id="vol-ret-1",
        size_gb=40,
        volume_type="gp3",
        retention_policy="retain",
        status="in-use",
    )
    sg_rec = SecurityGroup(
        application_id=app_obj.id,
        deployment_id=dep.id,
        group_id=sg_own,
        group_name="s14-own-sg",
        vpc_id=vpc_id,
        region="us-east-1",
        is_shared=False,
        status="active",
    )
    db.session.add_all(
        [
            vol_del,
            vol_ret,
            sg_rec,
            ResourceTracking(
                application_id=app_obj.id,
                deployment_id=dep.id,
                resource_id=iid,
                resource_type="ec2_instance",
                region="us-east-1",
                instance_type="t3.micro",
                resource_status="running",
                owner_id=dev.id,
            ),
            ResourceTracking(
                application_id=app_obj.id,
                deployment_id=dep.id,
                resource_id=sg_own,
                resource_type="security_group",
                region="us-east-1",
                resource_status="active",
                is_shared=False,
                owner_id=dev.id,
            ),
            ResourceTracking(
                application_id=app_obj.id,
                deployment_id=dep.id,
                resource_id=sg_shared,
                resource_type="security_group",
                region="us-east-1",
                resource_status="active",
                is_shared=True,
                owner_id=dev.id,
            ),
        ]
    )
    db.session.commit()

    # 1. Preview returns EC2, SGs, and EBS retention info
    prev = client.get(f"/api/v1/applications/{app_obj.id}/destroy/preview").get_json()["data"]
    assert prev["requires_typed_name"] is True
    assert any(r["resource_type"] == "ebs_volume" for r in prev["resources"])

    # 2. Control-plane instance protection blocks destruction cleanly
    app.config["CONTROL_PLANE_INSTANCE_ID"] = iid
    blocked = client.post(
        f"/api/v1/applications/{app_obj.id}/destroy",
        json={"confirm": True, "confirm_app_name": "stage14-prod-app"},
    )
    assert blocked.status_code == 403
    app.config["CONTROL_PLANE_INSTANCE_ID"] = ""

    # 3. Real destruction executes, obeys EBS retention & skips shared SG, preserves Deployment history
    dest = client.post(
        f"/api/v1/applications/{app_obj.id}/destroy",
        json={"confirm": True, "confirm_app_name": "stage14-prod-app"},
    )
    assert dest.status_code == 200
    body = dest.get_json()["data"]
    assert iid in body["terminated_instances"]
    assert sg_own in body["deleted_security_groups"]
    assert sg_shared in body["skipped_security_groups"]
    assert "vol-del-1" in body["deleted_ebs_volumes"]
    assert "vol-ret-1" in body["retained_ebs_volumes"]
    assert body["history_preserved"] is True

    assert db.session.get(Ec2Instance, ec2_rec.id).state == "terminated"
    assert db.session.get(EbsVolume, vol_del.id).status == "deleted"
    assert db.session.get(EbsVolume, vol_ret.id).status == "retained"
    assert db.session.get(SecurityGroup, sg_rec.id).status == "deleted"
    assert db.session.get(Deployment, dep.id) is not None
