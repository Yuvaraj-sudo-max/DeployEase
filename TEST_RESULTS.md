# DeployEase — Executed Test Results

**Command Executed:**
```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```
**Observed Result:** **23 passed in 24.32s** (0 failed, 0 skipped). (Earlier coverage run on 22 tests recorded **85% total backend statement coverage**.)

**Live Server & Migration Smoke Verification:**
* `flask db upgrade` applied migration `86341d7cc64c_initial_deployease_schema.py` cleanly.
* `flask seed-defaults` seeded all 5 deployment templates and 14 regional EC2 pricing rows.
* Real WSGI/Flask server (`127.0.0.1:5055`) served `/api/v1/health` (`200`), `/login` with CSRF token (`200`), `/api/v1/auth/register` (`201`), `/api/v1/auth/login` (`200`), `/api/v1/dashboard/summary` (`200`), `/api/v1/templates` (`200`, 5 templates), and `/static/css/deployease.css` (`200`).

## Test Scope & Environment Notes
* **Database Backend:** `TestingConfig` (`sqlite:///:memory:`) and SQLite migration verification. Live MySQL 8 integration was not executed in this environment (`mysql` CLI not installed and Docker daemon not running locally).
* **AWS SDK Verification:** `moto` (`@mock_aws`) verified real Boto3 EC2, VPC, Security Group, IMDSv2, STS, and tagging behavior. Live AWS account provisioning and SSM Run Command execution were not executed because no authorized AWS test account credentials are present in this environment.
* **GitHub & Remote Execution:** Tested with mocked HTTP responses / mocked Paramiko SSH and SSM invocation outputs.

## Executed Test Cases

| Test File | Test Case | Status |
| :--- | :--- | :--- |
| `test_stage1_foundation.py` | `test_health_endpoint` | PASSED |
| `test_stage1_foundation.py` | `test_default_seeds_created` | PASSED |
| `test_stage1_foundation.py` | `test_secret_encryption_and_redaction` | PASSED |
| `test_stage1_foundation.py` | `test_worker_stale_job_recovery` | PASSED |
| `test_stage2_auth_rbac.py` | `test_register_login_logout_flow` | PASSED |
| `test_stage2_auth_rbac.py` | `test_password_reset_single_use` | PASSED |
| `test_stage2_auth_rbac.py` | `test_rbac_admin_vs_developer_enforcement` | PASSED |
| `test_stage2_auth_rbac.py` | `test_local_domain_email_and_validation_error_summary` | PASSED |
| `test_stage3_ui_dashboard.py` | `test_all_24_pages_render_with_proper_rbac` | PASSED |
| `test_stage3_ui_dashboard.py` | `test_dashboard_summary_metrics_and_date_filters` | PASSED |
| `test_stage4_5_6_github_templates_validation.py` | `test_github_url_validation_and_encrypted_pat` | PASSED |
| `test_stage4_5_6_github_templates_validation.py` | `test_template_admin_management_and_validation_gate` | PASSED |
| `test_stage7_8_aws_deploy_moto.py` | `test_aws_ec2_provisioning_tags_imdsv2_and_ssh_guard` | PASSED |
| `test_stage7_8_aws_deploy_moto.py` | `test_end_to_end_async_deployment_worker_lifecycle` | PASSED |
| `test_stage9_10_11_env_rollback_monitoring.py` | `test_env_masking_comparison_and_one_click_rollback` | PASSED |
| `test_stage9_10_11_env_rollback_monitoring.py` | `test_logs_redaction_download_and_health_monitoring` | PASSED |
| `test_stage12_13_cost_scheduler_destroy.py` | `test_cost_scheduler_resources_and_safe_destruction` | PASSED |
| `test_stage14_15_admin_migrations_ssh.py` | `test_admin_permission_grant_and_template_edit` | PASSED |
| `test_stage14_15_admin_migrations_ssh.py` | `test_ssh_fallback_execution` | PASSED |
| `test_stage16_api_coverage.py` | `test_full_api_routes_applications_deployments_ops_and_admin` | PASSED |
| `test_stage16_security.py` | `test_cross_user_idor_and_unauthorized_destruction_blocked` | PASSED |
| `test_stage16_security.py` | `test_sql_injection_and_xss_payload_safety` | PASSED |
| `test_stage16_security.py` | `test_csrf_enforced_when_enabled` | PASSED |
