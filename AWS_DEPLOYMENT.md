# DeployEase — AWS Control-Plane Production Deployment Guide

This guide covers hosting the **DeployEase control plane** itself on an **AWS EC2 Ubuntu LTS** instance (Stage 17). The control-plane instance is strictly separate from the workload EC2 instances it provisions and manages.

---

## 1. AWS Infrastructure Diagram

```mermaid
flowchart LR
    Internet["Developers / Admins"] -->|HTTPS :443| SG_CP["Control-Plane Security Group (80/443, SSH Restricted)"]
    SG_CP --> CP["EC2: DeployEase Control Plane (Ubuntu LTS)"]
    subgraph ControlPlane ["Control Plane Host"]
        Nginx["Nginx Reverse Proxy"] --> Gunicorn["Gunicorn (wsgi.py)"]
        Gunicorn --> MySQL[("MySQL 8.x")]
        Worker["systemd: deployease-worker (worker.py)"] --> MySQL
    end
    CP -->|IAM Instance Profile| AWS["AWS EC2 / SSM / STS APIs"]
    AWS --> SG_WL["Workload Security Group (80/443, no 0.0.0.0/0 SSH)"]
    SG_WL --> WL["Managed Workload EC2 Instances"]
    Worker -->|SSM Run Command| WL
```

---

## 2. Pre-Requisites in AWS

1. **Create Workload IAM Role (`DeployEase-Workload-Role`):**
   * Trusted entity: `ec2.amazonaws.com`
   * Policy: `AmazonSSMManagedInstanceCore`
   * Instance Profile: `DeployEase-Workload-Profile`
2. **Create Control-Plane IAM Role (`DeployEase-ControlPlane-Role`):**
   * Trusted entity: `ec2.amazonaws.com`
   * Policy (`infrastructure/iam/control_plane_policy.json`): Least-privilege `ec2:*` actions for provisioning/managing instances & Security Groups, `ssm:SendCommand` / `ssm:GetCommandInvocation`, `ec2:DescribeImages`, and `iam:PassRole` scoped strictly to `DeployEase-Workload-Role`.
   * Instance Profile: `DeployEase-ControlPlane-Profile`
3. **Provision Control-Plane EC2 Instance:**
   * OS: Ubuntu Server 22.04 / 24.04 LTS
   * Instance Type: `t3.small` or `t3.medium` (minimum 2 GB RAM for Gunicorn + Worker + MySQL)
   * Storage: 30 GB `gp3`
   * IMDSv2: **Required**
   * IAM Instance Profile: `DeployEase-ControlPlane-Profile`
   * Tags: `Project=DeployEase`, `Role=ControlPlane`, `ManagedBy=PlatformAdmin`
   * Security Group:
     * `80/tcp` and `443/tcp` from authorized users (`0.0.0.0/0` if public)
     * `22/tcp` restricted strictly to Administrator IP `/32`

---

## 3. Control-Plane Installation Steps (Automated via `deployment/aws/`)

Stage 17 provides automated scripts under `deployment/aws/`:

1. `install_dependencies.sh` — Updates Ubuntu packages and installs Python 3.11+, `venv`, MySQL Server 8, Nginx, Git, and build essentials.
2. `setup_database.sh` — Secures MySQL, creates `deployease` database and dedicated least-privilege DB user.
3. `configure_gunicorn.sh` — Installs Python dependencies into `/opt/deployease/venv`, configures Gunicorn socket/workers.
4. `configure_systemd.sh` — Installs `deployease-web.service` (Gunicorn) and `deployease-worker.service` (`worker.py`), enabling auto-restart on boot.
5. `configure_nginx.sh` — Configures Nginx reverse proxy for `/` → Gunicorn with security headers and optional Let's Encrypt TLS.
6. `deploy.sh` — Runs `flask db upgrade`, seeds default templates/pricing, and restarts systemd services.
7. `health_check.sh` — Verifies `/api/v1/health`, Gunicorn, `deployease-worker`, MySQL, and Nginx status.

---

## 4. Production Environment Variables (`/etc/deployease/deployease.env`)

Never commit secrets to Git. Required production environment variables:

```ini
FLASK_ENV=production
SECRET_KEY=<64-char-random-hex>
DEPLOYEASE_MASTER_KEY=<fernet-base64-32-byte-key>
DATABASE_URL=mysql+pymysql://deployease_user:<strong-password>@127.0.0.1:3306/deployease
AWS_DEFAULT_REGION=us-east-1
WORKLOAD_IAM_INSTANCE_PROFILE=DeployEase-Workload-Profile
CONTROL_PLANE_INSTANCE_ID=<i-xxxxxxxxxxxxxxxxx>
```

---

## 5. Operational Safeguards

* **Log Rotation:** `/etc/logrotate.d/deployease` rotates Gunicorn, worker, and application logs daily with 14-day retention.
* **Backups:** Automated daily `mysqldump` cron job with encrypted storage and 7-day rotation.
* **Self-Protection:** `CONTROL_PLANE_INSTANCE_ID` is explicitly protected in `aws_ec2_service.py` so no API call or background job can stop, reboot, or terminate the control-plane host.
