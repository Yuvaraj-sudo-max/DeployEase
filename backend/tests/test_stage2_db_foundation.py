"""Stage 2 tests: expanded Section 18 database schema, models, and 7-stack seeds."""

from __future__ import annotations

from decimal import Decimal

from app.extensions import db
from app.models import (
    Application,
    ApplicationArtifact,
    AwsAccount,
    AwsRoleConnection,
    CostEstimate,
    Deployment,
    DeploymentConfiguration,
    DeploymentTemplate,
    EbsVolume,
    Ec2Instance,
    EnvironmentVariable,
    HealthMonitoring,
    SecurityGroup,
)


def test_section18_aws_and_artifact_models(app, make_user):
    dev = make_user(email="stage2db@example.com")
    static_tpl = DeploymentTemplate.query.filter_by(application_type="static_html").first()
    django_tpl = DeploymentTemplate.query.filter_by(application_type="django").first()
    assert static_tpl is not None
    assert django_tpl is not None

    acct = AwsAccount(
        user_id=dev.id,
        account_name="Sandbox AWS",
        aws_account_id="123456789012",
        connection_type="cross_account_role",
        default_region="ap-south-1",
        status="active",
    )
    db.session.add(acct)
    db.session.flush()

    role_conn = AwsRoleConnection(
        aws_account_record_id=acct.id,
        role_arn="arn:aws:iam::123456789012:role/DeployEaseCrossAccountRole",
        external_id="ext-uuid-1234",
        connection_status="connected",
    )
    db.session.add(role_conn)

    # ZIP-uploaded static app without GitHub repository_url
    zip_app = Application(
        app_name="zip-static-site",
        app_version="1.2.0",
        source_type="zip_upload",
        repository_url=None,
        deployment_type="static_html",
        template_id=static_tpl.id,
        web_server="nginx",
        aws_account_record_id=acct.id,
        created_by=dev.id,
    )
    db.session.add(zip_app)
    db.session.flush()

    artifact = ApplicationArtifact(
        application_id=zip_app.id,
        source_type="zip_upload",
        original_filename="site.zip",
        file_size_bytes=4096,
        sha256_checksum="a" * 64,
        s3_bucket="deployease-artifacts-private",
        s3_key="artifacts/1/site.zip",
        scan_status="clean",
        validation_status="valid",
        detected_app_type="static_html",
        detection_confidence="high",
        uploaded_by=dev.id,
    )
    db.session.add(artifact)

    dep = Deployment(
        application_id=zip_app.id,
        template_id=static_tpl.id,
        aws_account_record_id=acct.id,
        region="ap-south-1",
        instance_type="t3.micro",
        progress_pct=45,
        deployment_status="INITIALIZING",
        deployed_by=dev.id,
    )
    db.session.add(dep)
    db.session.flush()

    dep_cfg = DeploymentConfiguration(
        application_id=zip_app.id,
        deployment_id=dep.id,
        aws_account_record_id=acct.id,
        region="ap-south-1",
        os_name="Ubuntu 24.04 LTS",
        resource_profile="development",
        instance_type="t3.micro",
        vcpu=2,
        ram_gib=1.0,
        ebs_size_gb=20,
        ebs_encrypted=True,
        http_enabled=True,
        ssh_enabled=False,
        web_server="nginx",
    )
    ec2_row = Ec2Instance(
        application_id=zip_app.id,
        deployment_id=dep.id,
        aws_account_record_id=acct.id,
        instance_id="i-0abc123def456",
        region="ap-south-1",
        instance_type="t3.micro",
        vcpu=2,
        ram_gib=1.0,
        state="running",
        ssm_status="Online",
    )
    sg_row = SecurityGroup(
        application_id=zip_app.id,
        deployment_id=dep.id,
        group_id="sg-0abc123",
        group_name="deployease-zip-static-site",
        region="ap-south-1",
    )
    db.session.add_all([dep_cfg, ec2_row, sg_row])
    db.session.flush()

    ebs_row = EbsVolume(
        application_id=zip_app.id,
        deployment_id=dep.id,
        ec2_instance_record_id=ec2_row.id,
        volume_id="vol-0abc123",
        size_gb=20,
        volume_type="gp3",
        encrypted=True,
    )
    cost_row = CostEstimate(
        application_id=zip_app.id,
        deployment_id=dep.id,
        region="ap-south-1",
        instance_type="t3.micro",
        ec2_hourly_usd=Decimal("0.01120"),
        ebs_hourly_usd=Decimal("0.00220"),
        total_hourly_usd=Decimal("0.01340"),
        estimated_daily_usd=Decimal("0.3216"),
        estimated_monthly_usd=Decimal("9.78"),
    )
    hc = HealthMonitoring(
        application_id=zip_app.id,
        deployment_id=dep.id,
        health_status="Degraded",
        response_status=200,
        response_time=950.5,
    )
    db.session.add_all([ebs_row, cost_row, hc])
    db.session.commit()

    assert EnvironmentVariable.__tablename__ == "environment_configurations"
    assert AwsAccount.query.count() == 1
    assert AwsRoleConnection.query.count() == 1
    assert ApplicationArtifact.query.count() == 1
    assert DeploymentConfiguration.query.count() == 1
    assert Ec2Instance.query.count() == 1
    assert SecurityGroup.query.count() == 1
    assert EbsVolume.query.count() == 1
    assert CostEstimate.query.count() == 1
