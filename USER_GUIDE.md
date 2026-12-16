# DeployEase — Developer User Guide

## 1. Register & Sign In
1. Open `/register` to create a Developer account (strong password required), then sign in at `/login`.
2. Use the top bar theme toggle to switch between Light and Dark modes.

## 2. Register an Application & Connect GitHub
1. Go to **Applications → New** (`/applications/new`).
2. Enter your application name, environment (`development` / `testing` / `production`), GitHub repository URL (`https://github.com/<owner>/<repo>`), branch, stack type, template, and port.
3. For private repositories, visit **GitHub Repos** (`/github`), select the application, check **Private Repository**, and enter your GitHub Personal Access Token (encrypted immediately at rest).

## 3. Configure Environment Variables
1. Open **Env Variables** (`/env-vars`), select your application, add key/value pairs (mark secrets as **Sensitive**).
2. Sensitive values are masked (`********`) after saving and never shown in logs.
3. For live deployed apps, click **Apply & Restart** to push updated `.env` settings and restart the service.

## 4. Validate & Deploy to AWS EC2
1. Open **Deploy App** (`/deploy`), choose the AWS region, EC2 instance type, and EBS storage size.
2. Click **Run Validation** to run the 15-point pre-deployment check (`PASSED` / `WARNING` / `FAILED`).
3. Click **Deploy to AWS** and monitor real-time states (`PENDING` → `VALIDATING` → `PROVISIONING` → `INSTALLING` → `DEPLOYING` → `HEALTH_CHECKING` → `RUNNING`) and downloadable logs on the **Deployment Progress** page.

## 5. Monitor, Compare, Roll Back & Schedule
* **Health Monitor (`/monitoring`):** View HTTP check status, latency, and run on-demand probes.
* **Compare (`/deployments/compare`) & Rollback (`/rollbacks`):** Compare two deployments side by side and restore any previous successful deployment + its environment snapshot in one click.
* **EC2 & Services (`/ec2`):** Start/stop/restart the application service independently of starting/stopping/rebooting the EC2 instance.
* **Cost & Schedules (`/costs`, `/schedules`):** Track estimated hourly/daily/monthly EC2 costs and configure weekday/daily/one-off start/stop schedules.
* **Destroy Environment:** On Application Details (`/applications/<id>`), click **Destroy Environment** to terminate owned EC2 instances and delete unused Security Groups (production apps require typing the exact application name).
