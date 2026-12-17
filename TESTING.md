# DeployEase — Testing Strategy & Suite Guide

## 1. Test Categories (Stages 1–16 & Section 21)

DeployEase uses **Pytest**, **Flask test client**, **SQLAlchemy**, and **Moto (`@mock_aws`)** to verify end-to-end orchestration, AWS integration logic, security boundaries, and UI rendering:

1. **Stage 1 Foundation (`test_stage1_foundation.py`):** Application factory, `/api/v1/health`, default 7-stack template & regional pricing seeding, Fernet encryption & log secret redaction, worker stale-job recovery.
2. **Stage 2 Auth, RBAC & Schema (`test_stage2_auth_rbac.py`, `test_stage2_db_foundation.py`):** Registration, duplicate email rejection, login/logout, single-use password reset tokens, Administrator vs. Developer RBAC, and expanded AWS/IAM/EBS/S3 relational tables.
3. **Stage 3 IAM & UI (`test_stage3_iam_connections.py`, `test_stage3_ui_dashboard.py`):** Least-privilege IAM policy verification, cross-account STS AssumeRole with ExternalId, all UI routes with RBAC, and Chart.js dashboard KPIs.
4. **Stages 4–6 S3 Uploads, Stack Detection & Infra Wizard (`test_stage4_s3_uploads.py`, `test_stage5_application_detector.py`, `test_stage6_infra_wizard.py`, `test_stage4_5_6_github_templates_validation.py`):** Private SSE-S3 upload, presigned URL generation, archive path-traversal/symlink/EICAR blocking, 7-stack detector, RAM compatibility alternatives, and cost guardrails.
5. **Stages 7–10 Provisioning, Bootstrap, Templates & Engine (`test_stage7_provisioning_engine.py`, `test_stage7_8_aws_deploy_moto.py`, `test_stage8_bootstrap_scripts.py`, `test_stage9_templates.py`, `test_stage10_deployment_engine.py`):** IMDSv2 EC2 + EBS + Security Group provisioning, SSM command transport, 10 Ubuntu 24.04 bootstrap scripts, 7 stack templates, and the 23-step `deployment_engine` (all 16 states, derived `progress_pct`, health-check gate, and cancellation).
6. **Stages 11–15 Monitoring, EC2/Resource Sync, Costs, Schedules, Rollback, Destruction & Admin (`test_stage11_live_monitoring.py`, `test_stage12_ec2_resource_management.py`, `test_stage13_cost_and_scheduling.py`, `test_stage14_rollback_destruction.py`, `test_stage15_admin_dashboard.py`):** Live progress checklist, Application Success summary, Degraded health & CloudWatch metrics, EC2/Service separation, EC2+EBS cost estimates & limits, schedule editing, S3 ZIP fallback rollback, EBS retention on destruction, and Admin overview metrics.
7. **Stage 16 Security & Section 21 E2E Matrix (`test_stage16_security.py`, `test_stage16_api_coverage.py`, `test_stage16_section21_suite.py`):** Tests 1–17 full Static HTML lifecycle through destruction + control-plane survival, malicious ZIP/IAM/provisioning/bootstrap/health failures, duplicate deployment 409 lock, SSRF, command injection, SQLi, CSRF, IDOR, and security HTTP headers.

## 2. Running the Suite

```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```

### Live MySQL & Live AWS Verification
* **MySQL Integration:** Set `TEST_DATABASE_URL=mysql+pymysql://...` before running `pytest` to run the entire suite against a live MySQL 8 instance.
* **Live AWS Account Acceptance:** Requires an authorized AWS account/IAM role with EC2, S3, STS, CloudWatch, and SSM permissions outside the offline sandbox.
