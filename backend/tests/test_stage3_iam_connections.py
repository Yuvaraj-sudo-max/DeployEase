"""Stage 3 tests: AWS IAM policy validation, cross-account AssumeRole with ExternalId, and UI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import boto3
from botocore.exceptions import ClientError
from moto import mock_aws

from app.models import AwsAccount, AwsRoleConnection


def _login(client, email: str):
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "StrongPass!123"},
        ).status_code
        == 200
    )


def test_iam_policy_documents_least_privilege():
    iam_dir = Path(__file__).resolve().parents[2] / "infrastructure" / "iam"
    expected_files = (
        "deployease-control-plane-policy.json",
        "deployease-cross-account-policy.json",
        "deployease-target-instance-role.json",
    )
    for fname in expected_files:
        doc = json.loads((iam_dir / fname).read_text(encoding="utf-8"))
        assert doc["Version"] == "2012-10-17"
        for stmt in doc["Statement"]:
            actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
            assert "*" not in actions
            assert "iam:*" not in actions
            assert "AdministratorAccess" not in json.dumps(stmt)


@mock_aws
def test_cross_account_assume_role_external_id_and_rbac(client, make_user):
    dev1 = make_user(email="iamdev1@example.com")
    dev2 = make_user(email="iamdev2@example.com")

    _login(client, dev1.email)
    assert client.get("/aws-accounts").status_code == 200

    # Invalid ARN account mismatch rejected
    bad_arn = client.post(
        "/api/v1/aws-accounts",
        json={
            "account_name": "Bad Mismatch",
            "aws_account_id": "123456789012",
            "connection_type": "cross_account_role",
            "role_arn": "arn:aws:iam::999999999999:role/DeployEaseCrossAccountRole",
        },
    )
    assert bad_arn.status_code == 422

    # Create IAM role in moto with ExternalId condition
    sts = boto3.client("sts", region_name="us-east-1")
    account_id = sts.get_caller_identity()["Account"]
    ext_id = "de-verified-ext-9876"

    iam = boto3.client("iam", region_name="us-east-1")
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": "sts:AssumeRole",
                "Condition": {"StringEquals": {"sts:ExternalId": ext_id}},
            }
        ],
    }
    role_arn = iam.create_role(
        RoleName="DeployEaseCrossAccountRole",
        AssumeRolePolicyDocument=json.dumps(trust),
    )["Role"]["Arn"]

    # Create connection with WRONG external ID -> AWS STS rejects AssumeRole
    wrong_conn = client.post(
        "/api/v1/aws-accounts",
        json={
            "account_name": "Wrong ExtID",
            "aws_account_id": account_id,
            "connection_type": "cross_account_role",
            "role_arn": role_arn,
            "external_id": "wrong-external-id",
        },
    )
    assert wrong_conn.status_code == 201
    wrong_id = wrong_conn.get_json()["data"]["account"]["id"]
    with patch(
        "app.services.aws_iam_service.get_boto3_session_for_account",
        side_effect=ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "ExternalId mismatch"}},
            "AssumeRole",
        ),
    ):
        fail_verify = client.post(f"/api/v1/aws-accounts/{wrong_id}/verify")
    assert fail_verify.status_code == 403

    # Create connection with matching External ID -> STS AssumeRole succeeds
    good_conn = client.post(
        "/api/v1/aws-accounts",
        json={
            "account_name": "Customer Prod AWS",
            "aws_account_id": account_id,
            "connection_type": "cross_account_role",
            "default_region": "us-east-1",
            "role_arn": role_arn,
            "external_id": ext_id,
        },
    )
    assert good_conn.status_code == 201
    good_id = good_conn.get_json()["data"]["account"]["id"]
    ok_verify = client.post(f"/api/v1/aws-accounts/{good_id}/verify")
    assert ok_verify.status_code == 200
    vdata = ok_verify.get_json()["data"]
    assert vdata["account"]["status"] == "active"
    assert vdata["verification"]["verified_permissions"]["sts"] is True
    assert vdata["verification"]["verified_permissions"]["ec2_describe"] is True

    # Cross-user access blocked
    client.post("/api/v1/auth/logout")
    _login(client, dev2.email)
    assert client.post(f"/api/v1/aws-accounts/{good_id}/verify").status_code == 403
    assert client.delete(f"/api/v1/aws-accounts/{good_id}").status_code == 403

    assert AwsAccount.query.count() == 2
    assert AwsRoleConnection.query.filter_by(connection_status="connected").count() == 1
