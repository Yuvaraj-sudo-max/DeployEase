# DeployEase — System & Infrastructure Diagrams (Stage 18)

## 1. System Architecture Diagram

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

## 2. Database ER Diagram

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

## 3. Deployment Workflow Diagram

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

## 4. AWS Infrastructure Diagram

```mermaid
flowchart LR
    Users["Users"] -->|HTTPS :443| SG_CP["Control-Plane SG (80/443, Admin SSH /32)"]
    SG_CP --> CP["EC2: DeployEase Control Plane (Ubuntu LTS)"]
    subgraph ControlPlane ["Control Plane"]
        Nginx --> Gunicorn --> MySQL[(MySQL 8)]
        Worker["worker.py"] --> MySQL
    end
    CP -->|ControlPlane IAM Role| AWS["AWS EC2 / STS / SSM"]
    AWS --> SG_WL["Workload SG (80/443, No 0.0.0.0/0 SSH)"]
    SG_WL --> WL["Workload EC2 (IMDSv2 + Workload IAM Role)"]
    Worker -->|SSM SendCommand| WL
```
