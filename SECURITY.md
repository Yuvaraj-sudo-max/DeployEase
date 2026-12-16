# DeployEase — Security Architecture & Controls

## 1. Security Objectives (SRS NFR 5.2 & Master Rules)

DeployEase manages cloud infrastructure, source code credentials, and application secrets. Security controls are built into every layer so that neither platform users nor compromised workload instances can escalate privileges or expose secrets.

---

## 2. Authentication & Session Security

* **Password Hashing:** Passwords use `werkzeug.security` **scrypt** (or Argon2id) with per-user cryptographic salts. Minimum password policy enforced at registration/reset (length >= 10, uppercase, lowercase, digit, special character).
* **Session Hardening:**
  * `SESSION_COOKIE_HTTPONLY = True`
  * `SESSION_COOKIE_SAMESITE = 'Lax'`
  * `SESSION_COOKIE_SECURE = True` in production (`HTTPS`)
  * Flask-Login `session_protection = 'strong'`
* **Login Rate Limiting:** `Flask-Limiter` enforces strict per-IP and per-account thresholds on `/login`, `/register`, and `/password-reset/*` to mitigate brute-force attacks.
* **Password Reset:** Generates cryptographically random 32-byte URL-safe tokens, stores only their **SHA-256 hash** in `password_reset_tokens` with short TTL (30 minutes) and single-use invalidation.

---

## 3. Authorization & RBAC

* **Two Primary Roles:** `admin` and `developer` enforced server-side via `@login_required`, `@admin_required`, and `@app_access_required(level)` decorators.
* **Resource Ownership Enforcement:** Developers can only view, deploy, configure, control, roll back, or destroy applications they created or were explicitly granted access to via `application_permissions`.
* **Admin-Only Surfaces:** User/role management, template CRUD, platform settings, and full audit log inspection (`activity_logs`) are strictly restricted to `admin`.

---

## 4. Secret & Credential Management

* **Zero Static AWS Keys:** DeployEase authenticates via **AWS IAM Instance Profile / Role** attached to the control-plane EC2 host (and standard AWS SDK credential chain in local authorized dev environments). AWS access keys are **never** stored in code, config files, frontend payloads, or MySQL.
* **Encryption at Rest:**
  * `environment_configurations.encrypted_value`, `deployment_env_snapshots.encrypted_value`, and `github_connections.encrypted_token` are encrypted before DB persistence using **Fernet (AES-128-CBC + HMAC-SHA256)** keyed from `DEPLOYEASE_MASTER_KEY` (or AWS KMS envelope encryption in production).
* **Write-Only Secrets Policy:** Sensitive environment variable values and GitHub tokens are **never** returned in API GET responses, HTML templates, or error messages.
* **Log Redaction:** A central log sanitizer scrubs known secret values, `Authorization` headers, and GitHub token patterns (`ghp_...`, `github_pat_...`, `https://x-access-token:...`) before writing to `deployment_logs` or Python log files.

---

## 5. Application & Input Security

* **SQL Injection Prevention:** All DB access uses parameterized SQLAlchemy ORM queries; raw string-interpolated SQL is prohibited.
* **XSS Prevention:** Jinja2 auto-escaping enabled globally; strict Content-Security-Policy (CSP) headers; dynamic DOM updates in JS use `textContent` / safe DOM builders rather than unsanitized `innerHTML`.
* **CSRF Protection:** `Flask-WTF` `CSRFProtect` validates tokens on all browser form submissions and AJAX mutating API calls.
* **Command Injection Prevention:**
  * User inputs (`app_name`, `branch_name`, `entry_point`, `application_port`, `variable_name`) are validated against strict allowlist regexes.
  * Target host operations invoke parameterized template scripts with escaped/env-passed values rather than concatenating unvalidated user strings into shell commands.
  * Arbitrary repository scripts (e.g., untrusted install hooks) are **never** executed on the DeployEase control-plane server.
* **SSRF Prevention:**
  * GitHub URLs are strictly validated to `https://github.com/<owner>/<repo>` (blocking `file://`, `http://169.254.169.254`, and internal RFC1918 addresses).
  * Health check URLs are constructed exclusively from platform-tracked EC2 `public_ip` + validated `application_port` + sanitized `health_check_path`.

---

## 6. AWS Infrastructure Security

* **Role Separation:**
  * `DeployEase-ControlPlane-Role`: Least-privilege permissions scoped to `ec2:*` (with tag conditions where supported), `ssm:SendCommand`, `iam:PassRole` (restricted strictly to the workload role), and `sts:GetCallerIdentity`.
  * `DeployEase-Workload-Role`: Attached to deployed app EC2 instances with only `AmazonSSMManagedInstanceCore` (zero EC2/IAM/control-plane permissions).
* **IMDSv2 Enforcement:** All provisioned EC2 instances enforce `HttpTokens='required'` (IMDSv2) to prevent SSRF credential theft from hosted apps.
* **Network Hardening:**
  * Security Groups **never** allow `0.0.0.0/0` on SSH port `22`.
  * When SSM is active, port `22` is omitted altogether; when SSH fallback is explicitly enabled, port `22` is restricted to the configured authorized CIDR (`/32`).
* **Ownership & Self-Termination Guard:**
  * Every created AWS resource carries `Project=DeployEase`, `Application`, `Environment`, `Owner`, `DeploymentId`.
  * Destruction refuses to terminate any EC2 instance or delete any Security Group lacking `Project=DeployEase` ownership or matching the control-plane instance ID, and refuses to delete Security Groups still referenced by another active instance/app.
  * Production destruction requires typing the exact `app_name` as confirmation.
