"""Stage 12 tests: EC2 resource management, cross-table sync, service vs EC2 separation, and full inventory."""

from __future__ import annotations

from unittest.mock import patch

import boto3
from moto import mock_aws

from app.extensions import db
from app.models import (
    Application,
    ApplicationArtifact,
    Deployment,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    ResourceTracking,
)


@mock_aws
def test_stage12_ec2_controls_inventory_sync_and_service_separation(client, make_user):
    dev = make_user(email="stage12dev@example.com")
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": dev.email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )

    tpl = DeploymentTemplate.query.filter_by(application_type="django").first()
    app_obj = Application(
        app_name="stage12-django",
        source_type="zip_upload",
        deployment_type="django",
        template_id=tpl.id,
        application_port=8000,
        web_server="nginx",
        current_status="Running",
        created_by=dev.id,
    )
    db.session.add(app_obj)
    db.session.flush()

    ec2 = boto3.client("ec2", region_name="us-east-1")
    vpc_id = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    sg_id = ec2.create_security_group(GroupName="stage12-sg", Description="s12", VpcId=vpc_id)["GroupId"]
    ami_id = ec2.describe_images()["Images"][0]["ImageId"]
    inst = ec2.run_instances(
        ImageId=ami_id,
        InstanceType="t3.small",
        MinCount=1,
        MaxCount=1,
        SecurityGroupIds=[sg_id],
    )["Instances"][0]
    iid = inst["InstanceId"]

    dep = Deployment(
        application_id=app_obj.id,
        template_id=tpl.id,
        region="us-east-1",
        instance_type="t3.small",
        instance_id=iid,
        security_group_id=sg_id,
        public_ip=inst.get("PublicIpAddress"),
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
        instance_type="t3.small",
        public_ip=inst.get("PublicIpAddress"),
        private_ip=inst.get("PrivateIpAddress"),
        state="running",
        ssm_status="Online",
    )
    db.session.add(ec2_rec)
    db.session.flush()

    db.session.add(
        EbsVolume(
            application_id=app_obj.id,
            deployment_id=dep.id,
            ec2_instance_record_id=ec2_rec.id,
            volume_id="vol-stage12test",
            size_gb=30,
            volume_type="gp3",
            encrypted=True,
            status="in-use",
        )
    )
    db.session.add(
        ApplicationArtifact(
            application_id=app_obj.id,
            deployment_id=dep.id,
            original_filename="django.zip",
            file_size_bytes=2048,
            sha256_checksum="a" * 64,
            s3_bucket="deployease-test-artifacts",
            s3_key="artifacts/stage12/django.zip",
            scan_status="clean",
            validation_status="valid",
            uploaded_by=dev.id,
        )
    )
    db.session.add(
        ResourceTracking(
            application_id=app_obj.id,
            deployment_id=dep.id,
            resource_id=iid,
            resource_type="ec2_instance",
            region="us-east-1",
            instance_type="t3.small",
            resource_status="running",
            owner_id=dev.id,
        )
    )
    db.session.add(
        ResourceTracking(
            application_id=app_obj.id,
            deployment_id=dep.id,
            resource_id=sg_id,
            resource_type="security_group",
            region="us-east-1",
            resource_status="active",
            owner_id=dev.id,
        )
    )
    db.session.commit()

    # 1. Stop application service WITHOUT stopping EC2 instance
    with patch(
        "app.routes.applications.execute_remote_commands",
        return_value={"status": "Success", "exit_code": 0, "stdout": "stopped", "stderr": ""},
    ) as mock_exec:
        svc_stop = client.post(f"/api/v1/applications/{app_obj.id}/service/stop")
        assert svc_stop.status_code == 200
        assert "systemctl stop deployease-stage12-django" in mock_exec.call_args[0][2][1]

    apps_data = client.get("/api/v1/applications").get_json()["data"]["applications"]
    row = next(a for a in apps_data if a["id"] == app_obj.id)
    assert row["app_service_status"] == "Stopped"
    assert row["ec2_state"] == "running"

    # 2. Stop & Start EC2 instance synchronizes Ec2Instance + ResourceTracking
    stop_ec2 = client.post(f"/api/v1/applications/{app_obj.id}/ec2/stop")
    assert stop_ec2.status_code == 200
    assert db.session.get(Ec2Instance, ec2_rec.id).state == "stopped"

    start_ec2 = client.post(f"/api/v1/applications/{app_obj.id}/ec2/start")
    assert start_ec2.status_code == 200
    assert db.session.get(Ec2Instance, ec2_rec.id).state == "running"

    # 3. Full resource inventory returns EC2, SG, EBS, and S3 artifact
    res_list = client.get("/api/v1/resources").get_json()["data"]["resources"]
    types = {r["resource_type"] for r in res_list}
    assert {"ec2_instance", "security_group", "ebs_volume", "s3_artifact"}.issubset(types)

    # 4. Sync endpoint refreshes live EC2 state cleanly
    sync_resp = client.post("/api/v1/resources/sync")
    assert sync_resp.status_code == 200
    assert sync_resp.get_json()["data"]["synced_count"] >= 1
