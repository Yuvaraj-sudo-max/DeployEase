# DeployEase — Security Testing Plan & Verification

| Test Area | Verification Method | Expected Behavior | Automated Test |
| :--- | :--- | :--- | :--- |
| **Authentication Bypass** | Unauthenticated GET/POST on `/api/v1/*` and `/dashboard` | Returns `401` (API) or `302` redirect (UI) | `test_stage2_auth_rbac.py`, `test_stage3_ui_dashboard.py` |
| **Authorization / IDOR** | Developer B accesses/deploys/destroys Developer A's app | Returns `403 ACCESS_DENIED` | `test_stage16_security.py` |
| **Privilege Escalation** | Developer accesses `/admin`, `/api/v1/admin/*`, or `/templates/<id>/status` | Returns `403 FORBIDDEN` | `test_stage2_auth_rbac.py`, `test_stage15_admin_dashboard.py` |
| **CSRF Protection** | Mutating POST without `X-CSRFToken` when CSRF enabled | Returns `400 CSRF_ERROR` | `test_stage16_security.py` |
| **SQL Injection** | SQLi payloads in email / filter parameters | Rejected by Pydantic & SQLAlchemy parameterization | `test_stage16_security.py` |
| **Command Injection** | Shell metacharacters (`app; rm -rf /`) in `app_name` / env names | Rejected with `422 VALIDATION_ERROR` + `shlex.quote` defense in depth | `test_stage16_section21_suite.py` |
| **SSRF Protection** | `http://169.254.169.254/...` metadata URLs passed to GitHub validator | Rejected with `422 INVALID_GITHUB_URL` | `test_stage16_section21_suite.py`, `test_stage4_5_6...py` |
| **Malicious ZIP Archives** | Path traversal (`../../etc/passwd`), unsafe symlinks, EICAR malware | Rejected (`400`) prior to S3 upload | `test_stage4_s3_uploads.py`, `test_stage16_section21_suite.py` |
| **Secret Exposure** | Inspect `/env`, `/github/connect`, `/logs`, `/logs/download` | Masked as `********` or redacted `[REDACTED_*]` | `test_stage1_foundation.py`, `test_stage10_deployment_engine.py`, `test_stage14_rollback_destruction.py` |
| **Static AWS Key Prevention** | Attempt to save `AWS_ACCESS_KEY_ID` via Admin Settings API | Blocked with `400 FORBIDDEN_SETTING` | `test_stage16_security.py` |
| **Insecure SSH Rule** | Attempt SG creation with `0.0.0.0/0` on TCP/22 | Blocked with `400 INSECURE_SSH_CIDR` | `test_stage7_8_aws_deploy_moto.py`, `test_stage7_provisioning_engine.py` |
| **Self-Termination Guard** | Attempt ownership/destruction check on `CONTROL_PLANE_INSTANCE_ID` | Blocked with `403 SELF_PROTECTION_BLOCKED` | `test_stage7_8_aws_deploy_moto.py`, `test_stage14_rollback_destruction.py` |
| **HTTP Security Headers** | Inspect API responses for `nosniff`, `SAMEORIGIN`, `CSP` | Present on every response | `test_stage16_section21_suite.py` |
