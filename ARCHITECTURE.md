# DeployEase — System Architecture

## 1. Architectural Overview

DeployEase uses a **Control-Plane / Workload-Plane separation** architecture:

* **Control Plane (DeployEase Server):** Runs the Flask web application (`wsgi.py` via Gunicorn behind Nginx), the background execution daemon (`worker.py`), and the MySQL relational database. It authenticates to AWS exclusively via an **IAM Instance Profile / IAM Role** (never static keys).
* **Workload Plane (Managed EC2 Instances):** Ephemeral or long-lived Ubuntu LTS EC2 instances provisioned per application environment by Boto3. Each workload instance carries a separate, minimal **Workload IAM Role** (for SSM Session Manager / CloudWatch / optional read-only needs) with **no permissions** to manage DeployEase infrastructure or terminate other instances.

```mermaid
flowchart TB
    User["Developer / Administrator Browser"] -->|HTTPS| Nginx["Nginx Reverse Proxy"]
    Nginx -->|WSGI| Flask["Flask Control Plane (wsgi.py)"]
    Flask <-->|SQLAlchemy| MySQL[("MySQL 8 Database")]
    Worker["Background Worker & Scheduler (worker.py)"] <-->|Job Queue / Leases| MySQL
    Flask -->|Enqueue Jobs & Live Queries| Boto3["AWS Boto3 SDK"]
    Worker -->|Provision / Manage EC2 & SG| Boto3
    Worker -->|SSM Run Command / Restricted SSH| EC2["Managed Target EC2 Instances"]
    EC2 -->|Git Clone + Template Install| GitHub["GitHub Repositories"]
    Worker -->|Periodic HTTP Probes| EC2
```

---

## 2. Core Architectural Decisions (Resolving SRS Ambiguities)

### 2.1 Post-Boot Remote Execution (SSM Primary + Secured SSH Fallback)
EC2 **User Data** runs only once on initial instance boot. Ongoing operations—redeployments (Module 8/14), environment variable updates (Module 9), one-click rollbacks (Module 11), and application service start/stop/restart (Module 14)—require reliable remote execution on running instances:
1. **Primary Transport — AWS Systems Manager (SSM) `send_command`:**
   * Target AMIs (Ubuntu 22.04/24.04 LTS) include the AWS SSM Agent and receive an IAM instance profile with `AmazonSSMManagedInstanceCore`.
   * Requires **zero inbound SSH ports** (`22`) open to the internet or control plane.
   * Commands execute deterministically with stdout/stderr streamed back into `deployment_logs`.
2. **Explicitly Secured Fallback — Paramiko SSH:**
   * Used only if an environment explicitly enables SSH mode (e.g., custom AMI without SSM).
   * Platform generates an ephemeral or per-environment Ed25519 key pair (private key encrypted at rest via Fernet/KMS), and the Security Group restricts TCP/22 strictly to the control plane's egress IP/CIDR (`<control-plane-ip>/32`)—never `0.0.0.0/0`.

### 2.2 Database-Backed Background Worker (`worker.py`)
To satisfy NFR 5.1 (non-blocking deployments, 30s status refresh, 30–60s health checks) and Stage 8 (crash recovery, duplicate prevention) without requiring an external Redis broker in the base footprint:
* **`background_jobs` table in MySQL** acts as a transactional job queue.
* `worker.py` runs dedicated lightweight loops:
  1. **Job Dispatcher Loop:** Claims queued jobs (`DEPLOY`, `REDEPLOY`, `ROLLBACK`, `DESTROY`) using row-level locking (`SELECT ... FOR UPDATE SKIP LOCKED`) with lease heartbeats (`locked_until`) and automatic stale-lock recovery on worker restart.
  2. **Health Monitor Loop:** Polls running applications at their configured `30–60s` interval (`health_check_interval_sec`), records HTTP status + latency in `health_monitoring`, and triggers `Unhealthy` notifications on state transitions.
  3. **Scheduler Loop:** Evaluates `scheduled_tasks` using timezone-aware UTC timestamps and atomic `last_run_slot` deduplication keys to execute EC2 start/stop operations without duplicate runs.

### 2.3 Application vs. Environment / Release Directory Model
To make redeploys, service restarts, and one-click rollbacks (Module 11) reliable:
* Each application tracks a dedicated **Environment/Instance mapping** (`instance_id`, `security_group_id`, `elastic_ip` or refreshed `public_ip`, `environment_type`: `Development` | `Testing` | `Production`).
* On the target EC2 host, DeployEase uses a standardized **release directory layout**:
  ```text
  /opt/deployease/apps/<app_slug>/
    releases/
      <deployment_id>/      # Checked out Git commit + installed deps
    shared/
      .env                  # Rendered environment variables (chmod 600)
    current -> releases/<deployment_id>
  ```
* **One-Click Rollback** restores the target `deployment_id`'s code (via existing release folder or `git checkout <commit_id>`) **and** restores the exact `deployment_env_snapshots` captured at that deployment time, switches `current`, restarts the systemd/PM2/Apache service, and requires an explicit passing HTTP health check before marking `ROLLED_BACK`.

### 2.4 Public IP Volatility & Elastic IP Handling
When an EC2 instance is stopped and started (Modules 14 & 16), AWS reassigns its dynamic public IPv4 address. DeployEase addresses this in two ways:
* Upon every `start` or `reboot` action, the backend refreshes `public_ip` from `ec2:DescribeInstances` and updates both `deployments` and `resource_tracking` before health checks resume.
* Optionally, environments marked `Production` or `allocate_elastic_ip = True` attach an Elastic IP (released automatically during Module 19 Environment Destruction).

### 2.5 Self-Termination Guard
The control-plane EC2 instance is identified by instance metadata (`IMDSv2` token query at startup or `CONTROL_PLANE_INSTANCE_ID` config) and tagged `Role = DeployEase-ControlPlane`. All EC2 termination, stop, reboot, and Security Group deletion calls validate both:
1. `resource_tracking` ownership (`Project=DeployEase` and `Application` match), AND
2. `instance_id != control_plane_instance_id`.

---

## 3. Deployment State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING: Job Enqueued
    PENDING --> VALIDATING: Worker Claims Job
    VALIDATING --> PROVISIONING: Pre-Deploy Checks Pass
    VALIDATING --> FAILED: Validation Fails
    PROVISIONING --> INSTALLING: EC2 + SG Ready
    PROVISIONING --> FAILED: AWS Error
    INSTALLING --> DEPLOYING: Stack Installed
    INSTALLING --> FAILED: Install Script Error
    DEPLOYING --> HEALTH_CHECKING: Code & Env Applied, Service Started
    DEPLOYING --> FAILED: Deploy / Service Error
    HEALTH_CHECKING --> RUNNING: HTTP Check 2xx/3xx Passes
    HEALTH_CHECKING --> FAILED: Health Probe Timeout
    RUNNING --> ROLLING_BACK: Rollback Requested
    FAILED --> ROLLING_BACK: Rollback Requested
    ROLLING_BACK --> ROLLED_BACK: Restore + Health Check Pass
    ROLLING_BACK --> FAILED: Rollback Health Check Fails
```

---

## 4. Layered Backend Package Architecture

```text
Routes (HTTP / REST / Views)
   │  Validates CSRF, auth (Flask-Login), RBAC (@admin_required / @app_access_required), schemas
   ▼
Services (Domain Logic)
   │  auth_service, github_service, validation_service, template_service,
   │  aws_ec2_service, deployment_service, env_config_service, rollback_service,
   │  monitoring_service, cost_service, scheduler_service, resource_service, audit_service
   ▼
Repositories & Models (Flask-SQLAlchemy + MySQL)
   │  Transactional queries, optimistic/pessimistic locks, migrations
   ▼
External Integrations
   └── AWS Boto3 (EC2, STS, SSM) | GitHub API / Git | Target EC2 Hosts
```
