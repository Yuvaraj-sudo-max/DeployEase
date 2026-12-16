# DeployEase — Administrator Guide

## 1. Initial Admin Bootstrap
Administrators are never created through public registration (which always assigns the `developer` role). Create the first administrator via CLI:
```bash
flask create-admin --name "Admin" --email "admin@company.com"
```

## 2. User & Role Management (`/admin/users`)
* Promote/demote users between `developer` and `admin`.
* Enable or disable accounts (`is_active`)—disabled accounts are immediately blocked from logging in or resuming sessions.
* Grant per-application developer access (`view`, `deploy`, `manage`) via `/api/v1/admin/applications/<id>/permissions`.

## 3. Deployment Template Management (`/templates`)
* Enable or disable any of the 5 predefined stacks (`PHP`, `Laravel`, `Flask`, `Node.js`, `WordPress`).
* Create custom template configurations and manage version metadata.

## 4. Platform Settings & AWS IAM (`/admin/settings`)
* Configure default AWS region, health-check interval, and optional restricted SSH fallback CIDR (never `0.0.0.0/0`).
* Click **Verify AWS IAM Role (STS)** to confirm the control-plane EC2 Instance Profile is active. Static AWS keys are strictly blocked from database storage.

## 5. Audit & Activity Logs (`/admin/activity-logs`)
* Filter platform-wide security and operational events across authentication, application changes, deployments, rollbacks, EC2 actions, and environment destruction.
