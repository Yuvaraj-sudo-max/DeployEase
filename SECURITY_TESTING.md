# DeployEase — Security Testing Plan & Verification

| Test Area | Verification Method | Expected Behavior | Automated Test |
| :--- | :--- | :--- | :--- |
| **Authentication Bypass** | Unauthenticated GET/POST on `/api/v1/*` and `/dashboard` | Returns `401` (API) or `302` redirect (UI) | `test_stage2_auth_rbac.py`, `test_stage3_ui_dashboard.py` |
| **Authorization / IDOR** | Developer B accesses/deploys/destroys Developer A's app | Returns `403 ACCESS_DENIED` | `test_stage16_security.py` |
| **Privilege Escalation** | Developer accesses `/api/v1/admin/*` or `/templates/<id>/status` | Returns `403 FORBIDDEN` | `test_stage2_auth_rbac.py`, `test_stage4_5_6...py` |
| **CSRF Protection** | Mutating POST without `X-CSRFToken` when CSRF enabled | Returns `400 CSRF_ERROR` | `test_stage16_security.py` |
| **SQL Injection** | SQLi payloads in email / filter parameters | Rejected by Pydantic & SQLAlchemy parameterization | `test_stage16_security.py` |
| **SSRF Protection** | `file://`, `http://`, `169.254.169.254` passed to GitHub validator | Rejected with `422 INVALID_GITHUB_URL` | `test_stage4_5_6...py` |
| **Secret Exposure** | Inspect GET `/env`, `/github/connect`, `/logs/download` | Masked as `********` or `[REDACTED_GITHUB_TOKEN]` | `test_stage1_foundation.py`, `test_stage9_10_11...py` |
| **Static AWS Key Prevention** | Attempt to save `AWS_ACCESS_KEY_ID` via Admin Settings API | Blocked with `400 FORBIDDEN_SETTING` | `test_stage16_security.py` |
| **Insecure SSH Rule** | Attempt SG creation with `0.0.0.0/0` on TCP/22 | Blocked with `400 INSECURE_SSH_CIDR` | `test_stage7_8_aws_deploy_moto.py` |
| **Self-Termination Guard** | Attempt ownership check on `CONTROL_PLANE_INSTANCE_ID` | Blocked with `403 SELF_PROTECTION_BLOCKED` | `test_stage7_8_aws_deploy_moto.py` |
