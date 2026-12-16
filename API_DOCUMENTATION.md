# DeployEase — REST API Documentation

All API endpoints live under `/api/v1/` and return JSON with standard envelope shapes:

* **Success:** `{ "status": "success", "data": { ... }, "meta": { ... } }`
* **Error:** `{ "status": "error", "error": { "code": "ERROR_CODE", "message": "...", "details": { ... } } }`

All state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) require an authenticated session cookie (Flask-Login) and a valid CSRF token (`X-CSRFToken`), except public authentication endpoints (`login`, `register`, `password-reset/*`) which still enforce CSRF and rate limiting.

---

## 1. Authentication & RBAC (Module 1)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/auth/register` | Public | Register a new Developer account (`name`, `email`, `password`, `confirm_password`). |
| `POST` | `/api/v1/auth/login` | Public | Authenticate user and establish secure session cookie. Rate-limited. |
| `POST` | `/api/v1/auth/logout` | Auth | Invalidate current session and log logout event. |
| `POST` | `/api/v1/auth/password-reset/request` | Public | Generate time-limited reset token. |
| `POST` | `/api/v1/auth/password-reset/confirm` | Public | Validate reset token and update password hash. |
| `GET` | `/api/v1/auth/me` | Auth | Return authenticated user profile and role. |

## 2. Dashboard & Analytics (Module 2)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/dashboard/summary` | Auth | Query params: `range=today|7d|30d|custom&start=...&end=...`. Returns app/deployment counts, success rate, EC2 running/stopped counts, resource count, cost overview, health overview, and recent activities. |
| `GET` | `/api/v1/dashboard/charts` | Auth | Returns time-series deployment trend data and resource distribution datasets for Chart.js. |
| `GET` | `/api/v1/health` | Public | Control-plane health check (`db: ok`). |

## 3. Applications (Module 3)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/applications` | Auth | List applications (Admin: all; Developer: owned or permitted). Supports `search`, `status`, `type`, `page`, `per_page`. |
| `POST` | `/api/v1/applications` | Auth | Register new application (`app_name`, `description`, `repository_url`, `branch_name`, `deployment_type`, `template_id`, `application_port`, `environment_type`). |
| `GET` | `/api/v1/applications/<id>` | App Access | Get application details, active deployment, EC2 IP, URL, and current status. |
| `PUT` | `/api/v1/applications/<id>` | App Manage | Update application metadata, branch, port, or health check path. |
| `DELETE` | `/api/v1/applications/<id>` | App Manage | Delete an undeployed application (deployed apps require Module 19 Environment Destruction). |

## 4. GitHub Integration (Module 4)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/github/validate` | Auth | Validate GitHub URL syntax and accessibility (`repository_url`, optional `access_token`). |
| `POST` | `/api/v1/applications/<id>/github/connect` | App Manage | Save/update encrypted GitHub PAT & connection metadata. |
| `GET` | `/api/v1/applications/<id>/github/branches` | App Access | Fetch branches from GitHub API. |
| `GET` | `/api/v1/applications/<id>/github/commits` | App Access | Fetch latest commit SHA, author, and message for selected branch. |

## 5. Deployment Templates (Module 5)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/templates` | Auth | List templates (Developers see enabled templates; Admins see all). |
| `GET` | `/api/v1/templates/<id>` | Auth | View template details, version, and configuration schema. |
| `POST` | `/api/v1/templates` | Admin | Create custom template configuration. |
| `PUT` | `/api/v1/templates/<id>` | Admin | Edit template parameters, bump version. |
| `PATCH` | `/api/v1/templates/<id>/status` | Admin | Enable or disable a template. |

## 6. Pre-Deployment Validation (Module 6)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/applications/<id>/validate` | App Deploy | Runs all 15 pre-deployment checks (GitHub URL/branch/files, entry point, port, env vars, AWS STS/IAM/region/EC2/SG). Returns `PASSED` / `WARNING` / `FAILED` per check. |

## 7. Automated Deployment Engine & History (Modules 8, 10, 11)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/applications/<id>/deploy` | App Deploy | Enqueues async deployment (`region`, `instance_type`, `storage_gb`, `branch`, `idempotency_key`). Returns `202 Accepted` + `deployment_id`. |
| `GET` | `/api/v1/deployments` | Auth | Paginated, filterable deployment history (`application_id`, `status`, `from`, `to`). |
| `GET` | `/api/v1/deployments/<id>` | App Access | Deployment details, current state, duration, instance info. |
| `POST` | `/api/v1/deployments/<id>/cancel` | App Deploy | Cancel pending/early-stage deployment safely. |
| `GET` | `/api/v1/deployments/compare` | App Access | Query: `left_id=<id1>&right_id=<id2>`. Returns commit, branch, template, instance type, status, and masked env diffs. |
| `POST` | `/api/v1/applications/<id>/rollback` | App Deploy | Trigger one-click rollback (`target_deployment_id`, `confirm: true`). Enqueues rollback job (`202 Accepted`). |
| `GET` | `/api/v1/applications/<id>/rollbacks` | App Access | List rollback history for an application. |

## 8. Environment Variables (Module 9)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/applications/<id>/env` | App Access | List variable names and masked indicators (`********` for sensitive vars; secret values never returned). |
| `POST` | `/api/v1/applications/<id>/env` | App Manage | Add or update environment variables (encrypts `encrypted_value` at rest). |
| `DELETE` | `/api/v1/applications/<id>/env/<var_id>` | App Manage | Remove environment variable. |
| `POST` | `/api/v1/applications/<id>/env/apply` | App Deploy | Push updated variables to running EC2 instance and restart service. |

## 9. Logs, Notifications & Health Monitoring (Modules 12, 13)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/deployments/<id>/logs` | App Access | Filterable (`level`, `q`, `after_id`, `page`) deployment logs & timeline events. |
| `GET` | `/api/v1/deployments/<id>/logs/download` | App Access | Download plain-text redacted deployment log file. |
| `GET` | `/api/v1/notifications` | Auth | List user notifications (`unread_only`, `page`). |
| `PATCH` | `/api/v1/notifications/<id>/read` | Auth | Mark notification as read. |
| `POST` | `/api/v1/notifications/read-all` | Auth | Mark all user notifications as read. |
| `GET` | `/api/v1/applications/<id>/health` | App Access | Current health status, HTTP code, response time, and recent probe history. |
| `POST` | `/api/v1/applications/<id>/health/check` | App Access | Trigger an immediate on-demand health check. |

## 10. Server Management, Cost, Scheduling & Resources (Modules 7, 14–17, 19)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/applications/<id>/service/<action>` | App Deploy | `action` in `start | stop | restart | redeploy` (application process only). |
| `POST` | `/api/v1/applications/<id>/ec2/<action>` | App Manage | `action` in `start | stop | reboot` (AWS EC2 instance control). |
| `GET` | `/api/v1/costs/overview` | Auth | Estimated hourly/daily/monthly EC2 costs, running hours, rate timestamp, and budget warnings (explicitly labeled as estimates). |
| `GET` | `/api/v1/schedules` | Auth | List scheduled EC2 start/stop tasks. |
| `POST` | `/api/v1/schedules` | App Manage | Create scheduled EC2 operation (`task_type`, `schedule_mode`, `scheduled_date`, `scheduled_time`, `timezone`). |
| `PUT` | `/api/v1/schedules/<id>` | App Manage | Update schedule or toggle `is_enabled`. |
| `DELETE` | `/api/v1/schedules/<id>` | App Manage | Delete scheduled task. |
| `GET` | `/api/v1/resources` | Auth | List DeployEase-managed EC2 instances, Security Groups, tags, and unused resources. |
| `POST` | `/api/v1/applications/<id>/destroy` | App Manage | Preview or execute Environment Destruction (`confirm_app_name` required for Production). |

## 11. Administrator Panel & Audit Logs (Module 18 & Section 3.1)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/admin/users` | Admin | List all users and roles. |
| `PATCH` | `/api/v1/admin/users/<id>` | Admin | Update user role (`admin`/`developer`) or `is_active` status. |
| `POST` | `/api/v1/admin/applications/<id>/permissions` | Admin | Grant/revoke developer access permissions on an application. |
| `GET` | `/api/v1/admin/audit-logs` | Admin | Search and filter `activity_logs` by `user_id`, `activity_type`, `status`, and date range. |
| `GET` | `/api/v1/admin/settings` | Admin | View platform configuration (default region, SSH CIDR, pricing sync status). |
| `PUT` | `/api/v1/admin/settings` | Admin | Update platform configuration. |
