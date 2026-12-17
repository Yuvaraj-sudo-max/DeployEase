# DeployEase — Smart AWS Application Deployment and Management Platform

**DeployEase** is a centralized, web-based **One-Click AWS EC2 Application Deployment and Infrastructure Management Platform** built with **Python (Flask)**, **MySQL**, **AWS Boto3**, and **Bootstrap 5 / Chart.js**. It enables developers to upload ZIP source archives (stored securely in private encrypted S3) or connect GitHub repositories, automatically detect application stacks, configure EC2/RAM/EBS/Security Group requirements, verify same-account or cross-account STS IAM permissions, provision IMDSv2 EC2 instances, run automated Ubuntu 24.04 LTS bootstrap and stack installations across **7 supported stacks**, monitor health & CloudWatch metrics, estimate EC2 + EBS costs, roll back deployments, and safely destroy environments from a unified control plane.

---

## Key Capabilities (19 SRS Functional Modules)

1. **User Authentication & Authorization (RBAC)** — Registration, login/logout, secure password hashing, password reset, session security, and separated `Administrator` / `Developer` permissions.
2. **Dashboard & Analytics** — Operational metrics, deployment success rate, EC2 state counts, cost overview, Chart.js analytics, and `Today` / `Last 7 Days` / `Last 30 Days` / `Custom` date filters.
3. **Application Registration & Management** — CRUD for applications, repository/branch bindings, template selection, port configuration, and lifecycle status tracking.
4. **GitHub Repository Integration** — URL & accessibility validation, public and encrypted-token private repo support, branch listing, commit metadata lookup, and isolated cloning on target EC2 hosts.
5. **One-Click ZIP/S3 Uploads & 7-Stack Deployment Templates** — Secure ZIP validation (path-traversal/symlink/EICAR blocking), private SSE-S3 storage with short-lived presigned URLs, automatic 7-stack detector, Ubuntu 24.04 bootstrap (`deployment/bootstrap/*.sh`), and idempotent templates for **Static HTML**, **PHP**, **Laravel**, **Python Flask**, **Python Django**, **Node.js**, and **WordPress**.
6. **Pre-Deployment Validation** — Automated checks (`PASSED`, `WARNING`, `FAILED`) for GitHub repo/branch, required entry-point & dependency files, ports, env vars, and AWS IAM/region readiness before provisioning.
7. **AWS Infrastructure Provisioning** — Boto3 EC2 provisioning, Security Group automation, IMDSv2 enforcement, User Data bootstrap, and standardized resource tagging (`Project`, `Application`, `Environment`, `Owner`, `DeploymentId`).
8. **Automated Deployment Engine (`deployment_engine.py`)** — 23-step asynchronous, database-backed job queue tracking all 16 lifecycle states (`PENDING` → `VALIDATING` → `AUTHORIZING` → `UPLOADING` → `PROVISIONING` → `INITIALIZING` → `INSTALLING` → `TRANSFERRING` → `CONFIGURING` → `STARTING` → `HEALTH_CHECKING` → `RUNNING` / `FAILED` / `CANCELLED` / `ROLLING_BACK` / `ROLLED_BACK`) with derived `progress_pct` and strict health-check gating.
9. **Environment Configuration Manager** — Encrypted storage (Fernet / AWS KMS) for application environment variables, masked secret UI, validation, and redeployment propagation.
10. **Deployment History & Comparison** — Searchable/filterable deployment records and side-by-side comparison of commit IDs, branches, templates, instance types, statuses, and config diffs.
11. **One-Click Deployment Rollback** — Deterministic restoration of code version and deployment environment snapshot, service restart, health verification, and rollback audit history.
12. **Deployment Logs & Notifications** — Multi-stage structured logs (`INFO`, `WARNING`, `ERROR`, `SUCCESS`), live polling, log export, and actionable dashboard notifications.
13. **Application Health Monitoring** — Periodic HTTP availability probes (`30–60s` configurable interval), response status/latency tracking, and health history.
14. **Server & Application Management** — Independent EC2 lifecycle controls (`start`, `stop`, `reboot`) and application service controls (`start`, `stop`, `restart`, `redeploy`).
15. **AWS Cost Estimation** — Region- and instance-type-aware hourly, daily, and monthly EC2 cost estimates with budget/long-running instance warnings (explicitly excluding EBS, data transfer, and taxes).
16. **Scheduled Server Management** — Timezone-aware, duplicate-safe scheduled EC2 start/stop operations with production protection rules.
17. **AWS Resource Management** — Inventory of platform-managed EC2 instances and Security Groups, tag/application mappings, and unused resource detection.
18. **User Activity Tracking** — Comprehensive administrator audit trail across logins, deployments, config changes, rollbacks, EC2 actions, and deletions.
19. **Environment Destruction** — Ownership- and dependency-checked teardown of EC2 instances and unused Security Groups while preserving historical deployment and audit records.

---

## Architecture & Visual Diagrams

### 1. System Architecture
```mermaid
flowchart TB
    Browser["Developer / Administrator Browser"] -->|HTTPS :443| Nginx["Nginx Reverse Proxy"]
    Nginx -->|WSGI| Flask["Flask Control Plane (wsgi.py / Gunicorn)"]
    Flask <-->|SQLAlchemy| MySQL[("MySQL 8 Database (22 Tables)")]
    Worker["Background Worker (worker.py)"] <-->|Job Queue + Leases| MySQL
    Flask -->|Validate & Enqueue| Boto3["AWS Boto3 SDK"]
    Worker -->|EC2 / SG / Tagging| Boto3
    Worker -->|SSM Run Command / Restricted SSH| EC2["Managed Workload EC2 Hosts"]
    EC2 -->|Clone Branch| GitHub["GitHub Repositories"]
    Worker -->|30-60s HTTP Probes| EC2
```

### 2. Automated Deployment Workflow
```mermaid
flowchart LR
    A["1. Select App & EC2 Config"] --> B["2. 15-Point Pre-Deploy Validation"]
    B -->|FAILED| X["Blocked with Fix Suggestions"]
    B -->|PASSED / WARNING| C["3. Enqueue BackgroundJob (PENDING)"]
    C --> D["4. Worker Claims Lease (VALIDATING)"]
    D --> E["5. Provision SG + IMDSv2 EC2 (PROVISIONING)"]
    E --> F["6. Install Stack Template (INSTALLING)"]
    F --> G["7. Clone Repo, Apply .env, Start Service (DEPLOYING)"]
    G --> H["8. HTTP Health Probe (HEALTH_CHECKING)"]
    H -->|2xx / 3xx| I["9. Mark RUNNING & Notify"]
    H -->|Timeout / 5xx| J["Mark FAILED & Preserve Logs"]
```

### 3. AWS Infrastructure & IAM Isolation
```mermaid
flowchart LR
    Users["Users"] -->|HTTPS :443| SG_CP["Control-Plane SG (80/443, Admin SSH /32)"]
    SG_CP --> CP["EC2: DeployEase Control Plane (Ubuntu LTS)"]
    subgraph ControlPlane ["Control Plane Host"]
        Nginx["Nginx"] --> Gunicorn["Gunicorn"] --> MySQL[("MySQL 8")]
        Worker["worker.py"] --> MySQL
    end
    CP -->|DeployEase-ControlPlane-Role| AWS["AWS EC2 / STS / SSM"]
    AWS --> SG_WL["Workload SG (80/443, No 0.0.0.0/0 SSH)"]
    SG_WL --> WL["Workload EC2 (IMDSv2 + DeployEase-Workload-Role)"]
    Worker -->|SSM SendCommand| WL
```

### 4. Database Entity-Relationship Diagram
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

## Technology Stack

| Layer | Technology |
| :--- | :--- |
| **Backend Web Framework** | Python 3.11+, Flask, Flask-Login, Flask-WTF / CSRF, Flask-Migrate |
| **ORM & Database** | Flask-SQLAlchemy, MySQL 8.x (PyMySQL) |
| **Background Execution** | Dedicated `worker.py` with MySQL-backed job queue (`SELECT ... FOR UPDATE SKIP LOCKED` / atomic lease locking) |
| **Cloud SDK & Remote Ops** | AWS Boto3 (EC2, IAM/STS, SSM Run Command with secured SSH fallback) |
| **Frontend** | HTML5, CSS3, Bootstrap 5, Vanilla ES6+ JavaScript, Chart.js |
| **Target Workload Stacks** | Ubuntu 24.04 LTS, Apache, Nginx, Gunicorn, PM2, Static HTML, PHP, Composer/Laravel, Flask, Django, Node.js, WordPress |
| **Testing** | Pytest, `unittest`, Moto / Boto3 integration harnesses |

---

## Target Repository Structure

```text
backend/
  app/
    __init__.py          # Flask application factory
    config.py            # Environment configs (dev/test/prod)
    extensions.py        # SQLAlchemy, Migrate, LoginManager, CSRF, Limiter
    models/              # SQLAlchemy ORM models (12 SRS + supporting tables)
    routes/              # Blueprint routes (auth, web views, REST API v1)
    services/            # Business logic (AWS, GitHub, Deployment, Validation, Cost, Rollback)
    repositories/        # Data-access helpers
    schemas/             # Request/response validation schemas
    middleware/          # RBAC decorators, security headers, error handlers
    utils/               # Crypto, logging, SSH/SSM transport, pagination
    tasks/               # Background deployment, health monitor, and scheduler workers
    templates/           # Jinja2 base layouts and 24 application pages
    static/              # Built/served CSS, JS, and brand assets
  migrations/            # Alembic / Flask-Migrate scripts
  tests/                 # Unit, integration, security, and AWS tests
  requirements.txt
  wsgi.py                # Gunicorn entrypoint
  worker.py              # Background worker & scheduler entrypoint
frontend/                # Source CSS, JS, icons, and design-system tokens
deployment/
  bootstrap/             # 10 idempotent Ubuntu 24.04 OS & runtime setup scripts
  templates/             # Deploy scripts: static_html/, php/, laravel/, flask/, django/, nodejs/, wordpress/
  scripts/               # Common target-host helpers
  aws/                   # Control-plane EC2 production setup scripts
infrastructure/
  iam/                   # Least-privilege IAM policies (control plane, cross-account STS & target workload roles)
  s3/                    # Private encrypted S3 artifact bucket policy
  ec2/                   # User Data templates
  security-groups/       # Security Group baseline specs
docs/                    # Architecture diagrams and IAM cross-account setup guide
```

---

## Documentation Index

* [ARCHITECTURE.md](ARCHITECTURE.md) — System components, remote execution, async job engine, state machine, and diagrams.
* [docs/DIAGRAMS.md](docs/DIAGRAMS.md) — Architecture, ER, Deployment Workflow, and AWS Infrastructure Mermaid diagrams.
* [DATABASE_DESIGN.md](DATABASE_DESIGN.md) — Complete MySQL ER schema, SRS tables, supporting tables, indexes, and deletion rules.
* [API_DOCUMENTATION.md](API_DOCUMENTATION.md) — REST API endpoints, payloads, RBAC rules, and error codes.
* [SECURITY.md](SECURITY.md) — Threat model, credential handling, encryption, network isolation, and OWASP controls.
* [AWS_DEPLOYMENT.md](AWS_DEPLOYMENT.md) — Production EC2 hosting guide for the DeployEase control plane.
* [INSTALLATION_GUIDE.md](INSTALLATION_GUIDE.md) — Local development setup and migration commands.
* [USER_GUIDE.md](USER_GUIDE.md) & [ADMIN_GUIDE.md](ADMIN_GUIDE.md) — Developer and Administrator operational guides.
* [TESTING.md](TESTING.md), [TEST_RESULTS.md](TEST_RESULTS.md) & [SECURITY_TESTING.md](SECURITY_TESTING.md) — QA suite and verification report.
* [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) — Stage 0 inspection findings, SRS gap resolutions, and 19-module Requirements Traceability Matrix.

---

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
