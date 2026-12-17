# DeployEase — Executed Test Results

**Command Executed:**
```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```
**Observed Result:** **54 passed in 98.99s (0:01:38)** (`0 failed, 0 skipped, 0 warnings`).

**Migration & Local Verification Notes:**
* Latest Alembic migration `3333a6d1e45b_stage_2_expanded_aws_iam_s3_ec2_ebs_.py` applied cleanly (`flask db upgrade`) and seeded all 7 stack deployment templates + regional EC2 pricing rows (`flask seed-defaults`).
* All SQLAlchemy 2.0 `Session.get()` migration warnings have been resolved (`0 warnings`).

## Test Scope & Environment Notes
* **Database Backend:** `TestingConfig` (`sqlite:///:memory:`). Live MySQL 8 integration should be verified in target Linux/AWS deployment or by setting `TEST_DATABASE_URL`.
* **AWS SDK Verification:** `moto` (`@mock_aws`) verified real Boto3 EC2, VPC, Security Group, EBS, IMDSv2, S3 (bucket encryption/versioning/presigned URLs), STS `AssumeRole`, CloudWatch `GetMetricStatistics`, and resource tagging behavior.
* **GitHub & Remote Execution:** Tested with mocked HTTP responses / mocked Paramiko SSH and SSM command invocation outputs because no live AWS account credentials or external network access exist in this sandbox.

## Executed Test Suite Breakdown (54/54 Passed)

| Test File | Case Count | Status |
| :--- | :---: | :--- |
| `test_stage1_foundation.py` | 4 | PASSED |
| `test_stage2_auth_rbac.py` | 4 | PASSED |
| `test_stage2_db_foundation.py` | 1 | PASSED |
| `test_stage3_iam_connections.py` | 2 | PASSED |
| `test_stage3_ui_dashboard.py` | 2 | PASSED |
| `test_stage4_5_6_github_templates_validation.py` | 2 | PASSED |
| `test_stage4_s3_uploads.py` | 1 | PASSED |
| `test_stage5_application_detector.py` | 3 | PASSED |
| `test_stage6_infra_wizard.py` | 2 | PASSED |
| `test_stage7_8_aws_deploy_moto.py` | 2 | PASSED |
| `test_stage7_provisioning_engine.py` | 2 | PASSED |
| `test_stage8_bootstrap_scripts.py` | 2 | PASSED |
| `test_stage9_10_11_env_rollback_monitoring.py` | 2 | PASSED |
| `test_stage9_templates.py` | 2 | PASSED |
| `test_stage10_deployment_engine.py` | 3 | PASSED |
| `test_stage11_live_monitoring.py` | 2 | PASSED |
| `test_stage12_13_cost_scheduler_destroy.py` | 1 | PASSED |
| `test_stage12_ec2_resource_management.py` | 1 | PASSED |
| `test_stage13_cost_and_scheduling.py` | 1 | PASSED |
| `test_stage14_15_admin_migrations_ssh.py` | 2 | PASSED |
| `test_stage14_rollback_destruction.py` | 2 | PASSED |
| `test_stage15_admin_dashboard.py` | 1 | PASSED |
| `test_stage16_api_coverage.py` | 1 | PASSED |
| `test_stage16_security.py` | 3 | PASSED |
| `test_stage16_section21_suite.py` | 3 | PASSED |
| `test_stage17_aws_hosting.py` | 2 | PASSED |
| `test_stage18_acceptance.py` | 1 | PASSED |
