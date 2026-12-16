# DeployEase — Database Design (MySQL 8.x)

## 1. Design Principles

1. **Full SRS Compliance:** Implements all 12 core tables specified in SRS Section 6 (`users`, `applications`, `deployment_templates`, `deployments`, `deployment_logs`, `environment_configurations`, `health_monitoring`, `notifications`, `scheduled_tasks`, `resource_tracking`, `activity_logs`, `rollback_records`).
2. **Supporting Tables for Completeness & Integrity:** Adds supporting tables required by Stage 15 and SRS modules where the base 12-table list had gaps (`password_reset_tokens`, `github_connections`, `deployment_env_snapshots`, `background_jobs`, `deployment_events`, `application_permissions`, `instance_pricing`, `instance_uptime_logs`, `idempotency_keys`, `platform_settings`).
3. **Audit & History Preservation:** Destroying an application environment (Module 19) terminates AWS resources and updates `resource_tracking` / `applications`, while **never deleting** `deployments`, `deployment_logs`, `rollback_records`, or `activity_logs` (`ON DELETE RESTRICT` or soft-archive flags).
4. **Zero Plaintext Secrets:** Passwords use salted cryptographic hashes; GitHub access tokens and sensitive environment variables are stored AES/Fernet-encrypted (`TEXT`). AWS credentials are **never** stored in the database (IAM Role / Instance Profile only).

---

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ applications : creates
    users ||--o{ deployments : triggers
    users ||--o{ notifications : receives
    users ||--o{ scheduled_tasks : schedules
    users ||--o{ resource_tracking : owns
    users ||--o{ activity_logs : performs
    users ||--o{ rollback_records : requests
    users ||--o{ password_reset_tokens : owns
    users ||--o{ application_permissions : granted

    deployment_templates ||--o{ applications : configures
    applications ||--o{ deployments : has
    applications ||--o{ environment_configurations : stores
    applications ||--o{ health_monitoring : tracks
    applications ||--o{ scheduled_tasks : targets
    applications ||--o{ resource_tracking : maps
    applications ||--o{ rollback_records : undergoes
    applications ||--o{ application_permissions : restricts
    applications ||--o| github_connections : connects

    deployments ||--o{ deployment_logs : writes
    deployments ||--o{ deployment_events : records
    deployments ||--o{ deployment_env_snapshots : snapshots
    deployments ||--o{ health_monitoring : probes
    deployments ||--o{ rollback_records : references
    deployments ||--o| background_jobs : executes_via
```

---

## 3. Core SRS Tables (Section 6)

### 3.1 `users`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `name` | `VARCHAR(120)` | `NOT NULL` | |
| `email` | `VARCHAR(255)` | `NOT NULL, UNIQUE, INDEX` | Normalized lowercase |
| `password_hash` | `VARCHAR(255)` | `NOT NULL` | Scrypt / Argon2id |
| `role` | `ENUM('admin','developer')` | `NOT NULL, DEFAULT 'developer'` | RBAC role |
| `is_active` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Account disable support |
| `last_login_at` | `DATETIME` | `NULL` | |
| `created_at` | `DATETIME` | `NOT NULL, DEFAULT CURRENT_TIMESTAMP` | UTC |
| `updated_at` | `DATETIME` | `NOT NULL, ON UPDATE CURRENT_TIMESTAMP` | UTC |

### 3.2 `deployment_templates`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `template_name` | `VARCHAR(120)` | `NOT NULL, UNIQUE` | e.g., `Python Flask (Nginx + Gunicorn)` |
| `application_type` | `ENUM('php','laravel','flask','nodejs','wordpress')` | `NOT NULL, INDEX` | |
| `description` | `TEXT` | `NULL` | |
| `script_path` | `VARCHAR(255)` | `NOT NULL` | Path under `deployment/templates/` |
| `default_port` | `INT` | `NOT NULL, DEFAULT 80` | |
| `config_schema_json` | `JSON` | `NULL` | Custom template parameters |
| `version` | `VARCHAR(32)` | `NOT NULL, DEFAULT '1.0.0'` | |
| `status` | `ENUM('enabled','disabled')` | `NOT NULL, DEFAULT 'enabled'` | Admin toggle |
| `is_custom` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | |
| `created_at` | `DATETIME` | `NOT NULL` | |
| `updated_at` | `DATETIME` | `NOT NULL` | |

### 3.3 `applications`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `app_name` | `VARCHAR(120)` | `NOT NULL, UNIQUE` | Slug-safe identifier |
| `description` | `TEXT` | `NULL` | |
| `repository_url` | `TEXT` | `NOT NULL` | GitHub HTTPS URL |
| `branch_name` | `VARCHAR(120)` | `NOT NULL, DEFAULT 'main'` | Default branch |
| `deployment_type` | `ENUM('php','laravel','flask','nodejs','wordpress')` | `NOT NULL` | Maps to SRS `deployment_type` |
| `template_id` | `INT` | `FK -> deployment_templates.id, NOT NULL` | |
| `environment_type` | `ENUM('development','testing','production')` | `NOT NULL, DEFAULT 'development'` | Used for tags, cost alerts, prod safeguards |
| `application_port` | `INT` | `NULL` | Required for Flask/Node.js |
| `entry_point` | `VARCHAR(255)` | `NULL` | e.g., `app:app`, `server.js` |
| `health_check_path` | `VARCHAR(255)` | `NOT NULL, DEFAULT '/'` | HTTP probe path |
| `health_check_interval_sec` | `INT` | `NOT NULL, DEFAULT 60` | 30–60s configurable |
| `monthly_budget_usd` | `DECIMAL(10,2)` | `NULL` | Budget warning threshold (Module 15) |
| `current_status` | `ENUM('Registered','Not Deployed','Deploying','Running','Failed','Stopped','Restarting','Destroyed')` | `NOT NULL, DEFAULT 'Registered'` | |
| `active_deployment_id` | `INT` | `NULL` | Points to current active deployment |
| `created_by` | `INT` | `FK -> users.id, NOT NULL` | |
| `is_deleted` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | Soft archive on env destruction |
| `created_at` | `DATETIME` | `NOT NULL` | |
| `updated_at` | `DATETIME` | `NOT NULL` | |

### 3.4 `deployments`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL, INDEX` | |
| `template_id` | `INT` | `FK -> deployment_templates.id, NOT NULL` | |
| `template_version` | `VARCHAR(32)` | `NOT NULL` | Captured at deploy time |
| `instance_id` | `VARCHAR(64)` | `NULL, INDEX` | EC2 `i-...` |
| `security_group_id` | `VARCHAR(64)` | `NULL` | `sg-...` |
| `public_ip` | `VARCHAR(64)` | `NULL` | Refreshed on start/reboot |
| `application_url` | `VARCHAR(255)` | `NULL` | Computed endpoint URL |
| `region` | `VARCHAR(32)` | `NOT NULL` | e.g., `us-east-1` |
| `instance_type` | `VARCHAR(32)` | `NOT NULL` | e.g., `t3.micro` |
| `storage_gb` | `INT` | `NOT NULL, DEFAULT 20` | EBS root volume size |
| `ami_id` | `VARCHAR(64)` | `NULL` | Resolved Ubuntu LTS AMI |
| `repository_branch` | `VARCHAR(120)` | `NOT NULL` | |
| `commit_id` | `VARCHAR(64)` | `NULL` | Full Git SHA |
| `commit_message` | `VARCHAR(500)` | `NULL` | |
| `deployment_status` | `ENUM('PENDING','VALIDATING','PROVISIONING','INSTALLING','DEPLOYING','HEALTH_CHECKING','RUNNING','FAILED','ROLLING_BACK','ROLLED_BACK')` | `NOT NULL, DEFAULT 'PENDING', INDEX` | |
| `error_summary` | `TEXT` | `NULL` | User-friendly failure reason |
| `deployed_by` | `INT` | `FK -> users.id, NOT NULL` | |
| `deployed_at` | `DATETIME` | `NOT NULL, INDEX` | Start timestamp |
| `completed_at` | `DATETIME` | `NULL` | End timestamp |
| `deployment_duration` | `INT` | `NULL` | Seconds |

### 3.5 `deployment_logs`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PK, AUTO_INCREMENT` | |
| `deployment_id` | `INT` | `FK -> deployments.id, NOT NULL, INDEX` | |
| `stage` | `VARCHAR(64)` | `NOT NULL` | `PROVISIONING`, `CLONING`, `HEALTH_CHECK`, etc. |
| `log_level` | `ENUM('INFO','WARNING','ERROR','SUCCESS')` | `NOT NULL, INDEX` | |
| `log_content` | `LONGTEXT` | `NOT NULL` | Secret-redacted output |
| `created_at` | `DATETIME` | `NOT NULL, INDEX` | |

### 3.6 `environment_configurations`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL` | |
| `variable_name` | `VARCHAR(128)` | `NOT NULL` | Validated `^[A-Z_][A-Z0-9_]*$` |
| `encrypted_value` | `TEXT` | `NOT NULL` | Encrypted with Fernet / KMS |
| `is_sensitive` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Masked in UI, never returned after save |
| `updated_by` | `INT` | `FK -> users.id, NULL` | |
| `updated_at` | `DATETIME` | `NOT NULL` | |
| *Unique* | | `UNIQUE(application_id, variable_name)` | |

### 3.7 `health_monitoring`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL, INDEX` | |
| `deployment_id` | `INT` | `FK -> deployments.id, NOT NULL, INDEX` | |
| `health_status` | `ENUM('Healthy','Unhealthy','Unknown')` | `NOT NULL` | |
| `response_status` | `INT` | `NULL` | HTTP status code |
| `response_time` | `FLOAT` | `NULL` | Milliseconds |
| `error_detail` | `VARCHAR(500)` | `NULL` | Timeout / connection error |
| `checked_at` | `DATETIME` | `NOT NULL, INDEX` | |

### 3.8 `notifications`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PK, AUTO_INCREMENT` | |
| `user_id` | `INT` | `FK -> users.id, NOT NULL, INDEX` | |
| `application_id` | `INT` | `FK -> applications.id, NULL` | |
| `deployment_id` | `INT` | `FK -> deployments.id, NULL` | |
| `title` | `VARCHAR(200)` | `NOT NULL` | |
| `message` | `TEXT` | `NOT NULL` | |
| `notification_type` | `ENUM('info','success','warning','error')` | `NOT NULL` | |
| `is_read` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE, INDEX` | |
| `created_at` | `DATETIME` | `NOT NULL, INDEX` | |

### 3.9 `scheduled_tasks`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL` | |
| `instance_id` | `VARCHAR(64)` | `NOT NULL` | |
| `task_type` | `ENUM('start','stop')` | `NOT NULL` | |
| `schedule_mode` | `ENUM('once','daily','weekdays','weekly')` | `NOT NULL, DEFAULT 'once'` | Supports both one-off and weekday schedules |
| `scheduled_date` | `DATE` | `NULL` | Used when `schedule_mode='once'` |
| `scheduled_time` | `TIME` | `NOT NULL` | |
| `timezone` | `VARCHAR(64)` | `NOT NULL, DEFAULT 'UTC'` | |
| `is_enabled` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | |
| `status` | `ENUM('pending','running','completed','failed','disabled')` | `NOT NULL, DEFAULT 'pending'` | |
| `last_executed_slot` | `VARCHAR(64)` | `NULL` | Duplicate-execution guard |
| `last_executed_at` | `DATETIME` | `NULL` | |
| `created_by` | `INT` | `FK -> users.id, NOT NULL` | |
| `created_at` | `DATETIME` | `NOT NULL` | |

### 3.10 `resource_tracking`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL, INDEX` | |
| `deployment_id` | `INT` | `FK -> deployments.id, NULL` | |
| `resource_id` | `VARCHAR(128)` | `NOT NULL, INDEX` | `i-...` or `sg-...` |
| `resource_type` | `ENUM('ec2_instance','security_group','elastic_ip','key_pair')` | `NOT NULL` | |
| `region` | `VARCHAR(32)` | `NOT NULL` | |
| `instance_type` | `VARCHAR(32)` | `NULL` | |
| `resource_status` | `VARCHAR(64)` | `NOT NULL` | `running`, `stopped`, `terminated`, `active`, `deleted` |
| `tags_json` | `JSON` | `NULL` | Stored tag snapshot |
| `owner_id` | `INT` | `FK -> users.id, NOT NULL` | |
| `is_shared` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | Blocks unsafe SG deletion |
| `created_at` | `DATETIME` | `NOT NULL` | |
| `terminated_at` | `DATETIME` | `NULL` | |

### 3.11 `activity_logs`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PK, AUTO_INCREMENT` | |
| `user_id` | `INT` | `FK -> users.id, NULL, INDEX` | |
| `activity` | `VARCHAR(255)` | `NOT NULL` | Action code + description |
| `activity_type` | `VARCHAR(64)` | `NOT NULL, INDEX` | `auth`, `app`, `deploy`, `ec2`, `rollback`, `destroy`, `admin` |
| `application_id` | `INT` | `FK -> applications.id, NULL, INDEX` | Nullable per SRS 6.11 |
| `activity_status` | `ENUM('SUCCESS','FAILED','DENIED')` | `NOT NULL` | |
| `ip_address` | `VARCHAR(64)` | `NULL` | |
| `metadata_json` | `JSON` | `NULL` | |
| `created_at` | `DATETIME` | `NOT NULL, INDEX` | |

### 3.12 `rollback_records`
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `INT` | `PK, AUTO_INCREMENT` | |
| `application_id` | `INT` | `FK -> applications.id, NOT NULL` | |
| `previous_deployment_id` | `INT` | `FK -> deployments.id, NOT NULL` | Deployment active before rollback |
| `target_deployment_id` | `INT` | `FK -> deployments.id, NOT NULL` | Target successful deployment restored |
| `requested_by` | `INT` | `FK -> users.id, NOT NULL` | |
| `rollback_status` | `ENUM('Rollback Pending','Rolling Back','Rollback Successful','Rollback Failed')` | `NOT NULL` | Matches SRS Module 11 |
| `error_message` | `TEXT` | `NULL` | |
| `created_at` | `DATETIME` | `NOT NULL` | |
| `completed_at` | `DATETIME` | `NULL` | |

---

## 4. Supporting Tables (Stage 15 & SRS Gap Resolutions)

* **`password_reset_tokens`** (`id`, `user_id`, `token_hash` UNIQUE, `expires_at`, `used_at`, `created_at`) — Supports secure password reset (Module 1).
* **`github_connections`** (`id`, `application_id` UNIQUE, `repo_owner`, `repo_name`, `is_private`, `encrypted_token`, `last_verified_at`, `connection_status`, `last_error`) — Stores encrypted GitHub PATs (Module 4).
* **`deployment_env_snapshots`** (`id`, `deployment_id` FK, `variable_name`, `encrypted_value`, `is_sensitive`, `created_at`) — Preserves exact env config per deployment for deterministic comparison (Module 10) and rollback (Module 11).
* **`background_jobs`** (`id`, `job_type`, `application_id`, `deployment_id`, `payload_json`, `status`, `attempts`, `max_attempts`, `locked_by`, `locked_until`, `idempotency_key` UNIQUE, `created_at`, `updated_at`) — Safe, crash-recoverable DB job queue.
* **`deployment_events`** (`id`, `deployment_id`, `from_status`, `to_status`, `message`, `created_at`) — Structured deployment timeline steps (Module 12).
* **`application_permissions`** (`id`, `application_id`, `user_id`, `access_level` ENUM('view','deploy','manage'), `granted_by`, `created_at`) — Per-app developer access control managed by Administrators (Module 3.1).
* **`instance_pricing`** (`id`, `region`, `instance_type`, `hourly_rate_usd`, `rate_updated_at`) — Region + instance-type pricing lookup (Module 15).
* **`instance_uptime_logs`** (`id`, `application_id`, `instance_id`, `started_at`, `stopped_at`) — Exact running intervals for accurate EC2 running hours and cost estimation.
* **`idempotency_keys`** (`id`, `key_value` UNIQUE, `user_id`, `endpoint`, `response_code`, `created_at`, `expires_at`) — Prevents duplicate deploy/rollback/destroy requests (NFR 5.6).
* **`platform_settings`** (`id`, `setting_key` UNIQUE, `setting_value`, `is_encrypted`, `updated_by`, `updated_at`) — Admin configuration (default region, health check interval, budget warning thresholds, allowed SSH CIDR).
