# DeployEase — AWS Control-Plane Production Deployment Guide

This guide covers hosting the **DeployEase control plane** on an **AWS EC2 Ubuntu 24.04 LTS** instance (Section 23 & Stage 17). The DeployEase control-plane EC2 instance is strictly separated from the target workload EC2 instances it provisions and manages.

---

## 1. AWS Infrastructure Diagram

```mermaid
flowchart LR
    Internet["Developers / Admins"] -->|HTTPS :443| SG_CP["Control-Plane Security Group (80/443, SSH Restricted)"]
    SG_CP --> CP["EC2: DeployEase Control Plane (Ubuntu 24.04 LTS)"]
    subgraph ControlPlane ["Control Plane Host"]
        Nginx["Nginx Reverse Proxy (:80/:443)"] --> Gunicorn["Gunicorn (wsgi.py)"]
        Gunicorn --> MySQL[("MySQL 8.x")]
        Worker["systemd: deployease-worker (worker.py)"] --> MySQL
    end
    CP -->|IAM Instance Profile + STS AssumeRole| AWS["AWS EC2 / S3 / SSM / CloudWatch / STS"]
    CP -->|Private Encrypted ZIPs| S3[("Private S3 Artifact Bucket")]
    AWS --> SG_WL["Workload Security Group (80/443, no 0.0.0.0/0 SSH)"]
    SG_WL --> WL["Managed Workload EC2 Instances"]
    Worker -->|SSM Run Command + Short-Lived S3 URL| WL
```

---

## 2. Pre-Requisites in AWS

1. **Create Target Workload IAM Role (`DeployEase-Workload-Role`):**
   * Trusted entity: `ec2.amazonaws.com`
   * Policy (`infrastructure/iam/deployease-target-instance-role.json` + `AmazonSSMManagedInstanceCore`)
   * Instance Profile: `DeployEase-Workload-Profile`
2. **Create Control-Plane IAM Role (`DeployEase-ControlPlane-Role`):**
   * Trusted entity: `ec2.amazonaws.com`
   * Policy (`infrastructure/iam/deployease-control-plane-policy.json`): Least-privilege EC2, Security Group, EBS, S3 artifact bucket, SSM (`SendCommand`, `GetCommandInvocation`, `GetParameter`), CloudWatch metrics, STS `AssumeRole`, and scoped `iam:PassRole` strictly to `DeployEase-Workload-Role`.
   * Instance Profile: `DeployEase-ControlPlane-Profile`
3. **Create Private S3 Artifact Bucket (`ARTIFACT_S3_BUCKET`):**
   * Block ALL public access, enable SSE-AES256 encryption and bucket versioning (`infrastructure/s3/artifact_bucket_policy.json`).
4. **Provision Control-Plane EC2 Instance:**
   * OS: **Ubuntu Server 24.04 LTS**
   * Instance Type: `t3.small` or `t3.medium` (minimum 2 GiB RAM for Gunicorn + Worker + MySQL)
   * Storage: `30 GiB` `gp3` (encrypted)
   * IMDSv2: **Required** (`HttpTokens=required`)
   * IAM Instance Profile: `DeployEase-ControlPlane-Profile`
   * Tags: `Project=DeployEase`, `Role=ControlPlane`, `ManagedBy=PlatformAdmin`
   * Security Group: `80/tcp` and `443/tcp` HTTP/HTTPS; `22/tcp` restricted strictly to Administrator `/32` CIDR (never `0.0.0.0/0`).

---

## 3. Control-Plane Setup Commands (Ubuntu 24.04 LTS)

Run as root / `sudo` on the control-plane EC2 host:

```bash
sudo mkdir -p /opt/deployease
sudo git clone https://github.com/Yuvaraj-sudo-max/DeployEase.git /opt/deployease/platform
cd /opt/deployease/platform

# 1. Install Python, MySQL 8, Nginx, Certbot, and create restricted 'deployease' user
sudo bash deployment/aws/install_dependencies.sh

# 2. Configure MySQL database and dedicated user
sudo DB_PASS="<strong-mysql-password>" bash deployment/aws/setup_database.sh

# 3. Create /etc/deployease/deployease.env (never commit secrets)
#    Required keys shown in Section 4 below.

# 4. Install Python dependencies into /opt/deployease/venv
sudo bash deployment/aws/configure_gunicorn.sh

# 5. Install systemd units (deployease-web & deployease-worker) and logrotate
sudo bash deployment/aws/configure_systemd.sh

# 6. Configure Nginx reverse proxy (and optional Certbot HTTPS)
sudo SERVER_NAME="deployease.example.com" CLIENT_MAX_BODY_SIZE="60M" \
  bash deployment/aws/configure_nginx.sh
# Optional HTTPS: pass CERTBOT_DOMAIN="deployease.example.com" CERTBOT_EMAIL="admin@example.com"

# 7. Arm IMDSv2 CONTROL_PLANE_INSTANCE_ID guard, migrate DB, seed 7 stacks, start services
sudo bash deployment/aws/deploy.sh

# 8. Create initial Administrator securely
sudo -u deployease env FLASK_APP=wsgi.py /opt/deployease/venv/bin/flask shell
# Inside flask shell: create Admin user or use Auth UI + promote via Admin CLI/SQL

# 9. Verify all services & /api/v1/health
sudo bash deployment/aws/health_check.sh
```

---

## 4. Production Environment Variables (`/etc/deployease/deployease.env`)

```ini
FLASK_ENV=production
SECRET_KEY=<64-char-random-hex>
DEPLOYEASE_MASTER_KEY=<fernet-base64-32-byte-key>
DATABASE_URL=mysql+pymysql://deployease_user:<strong-password>@127.0.0.1:3306/deployease
AWS_DEFAULT_REGION=ap-south-1
ARTIFACT_S3_BUCKET=deployease-artifacts-<your-account-id>
MAX_UPLOAD_MB=50
PRESIGNED_URL_EXPIRY_SECONDS=900
WORKLOAD_IAM_INSTANCE_PROFILE=DeployEase-Workload-Profile
# Automatically populated from IMDSv2 by deployment/aws/deploy.sh:
CONTROL_PLANE_INSTANCE_ID=<i-xxxxxxxxxxxxxxxxx>
```

---

## 5. Operational Safeguards

* **Log Rotation:** `/etc/logrotate.d/deployease` rotates Gunicorn and worker logs daily with 14-day retention.
* **Control-Plane Self-Protection:** `deployment/aws/deploy.sh` reads the host instance ID via IMDSv2 and arms `CONTROL_PLANE_INSTANCE_ID`, preventing any deployment destruction API call from stopping or terminating the control-plane EC2 instance.
* **Least-Privilege Cross-Account Connections:** Customer AWS accounts connect via STS `AssumeRole` + `ExternalId` (`docs/IAM_SETUP_GUIDE.md` & `infrastructure/iam/deployease-cross-account-policy.json`).
