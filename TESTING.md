# DeployEase — Testing Strategy & Suite Guide

## 1. Test Categories (Stage 16)

DeployEase uses **Pytest**, **Flask test client**, **SQLAlchemy**, and **Moto (`@mock_aws`)** to verify functionality across all 19 SRS modules without simulating live production AWS calls:

1. **Stage 1 Foundation (`test_stage1_foundation.py`):** Application factory, `/api/v1/health`, default template/pricing seeding, Fernet encryption & log secret redaction, worker stale-job recovery.
2. **Stage 2 Auth & RBAC (`test_stage2_auth_rbac.py`):** Registration, duplicate email rejection, login/logout, single-use password reset tokens, Administrator vs. Developer RBAC, account disabling, audit logging.
3. **Stage 3 UI & Dashboard (`test_stage3_ui_dashboard.py`):** All 24 Jinja2 pages (HTTP 200 for authorized roles, 302 redirect when unauthenticated, 403 for Developer on Admin pages), dashboard KPIs, and `today` / `30d` date range filters.
4. **Stages 4–6 GitHub, Templates & Validation (`test_stage4_5_6_github_templates_validation.py`):** GitHub HTTPS URL allowlisting & SSRF rejection, encrypted PAT storage, Admin template enable/disable RBAC, and pre-deployment validation blocking missing application entry files.
5. **Stages 7–8 AWS Provisioning & Deployment Worker (`test_stage7_8_aws_deploy_moto.py`):** Moto EC2 + Security Group provisioning, IMDSv2 enforcement, `Project=DeployEase` tagging, `0.0.0.0/0` SSH rejection, control-plane self-termination guard, duplicate-deploy 409 lock, and full worker lifecycle (`PENDING` → `RUNNING`).
6. **Stages 9–11 Env Config, Comparison, Rollback & Monitoring (`test_stage9_10_11_env_rollback_monitoring.py`):** Sensitive env masking (`********`), deployment comparison diff, one-click rollback restoring env snapshots + health check verification, log download redaction, and HTTP health probe failure detection.
7. **Stages 12–13 Cost, Scheduling & Destruction (`test_stage12_13_cost_scheduler_destroy.py`):** Regional cost calculation (`rate × hours`), budget exceedance warnings, timezone-aware schedules with production shutdown authorization & duplicate-slot prevention, and safe Environment Destruction preserving deployment history.
8. **Stage 16 Security Suite (`test_stage16_security.py`):** Cross-user IDOR blocking, SQL injection validation rejection, static AWS key blocking in Admin settings, and CSRF token enforcement.

## 2. Running the Suite

```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```

### Live MySQL & Live AWS Verification
* **MySQL Integration:** Set `TEST_DATABASE_URL=mysql+pymysql://...` before running `pytest` to run the entire suite against a live MySQL 8 instance.
* **Live AWS Account Acceptance:** Requires an authorized AWS account/IAM role with EC2 & SSM permissions outside the offline sandbox.
