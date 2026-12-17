# DeployEase — Customer AWS IAM Setup Guide

DeployEase connects to your AWS account **without** requesting root credentials, AWS Console passwords, or long-lived IAM access keys.

## Option A: Same-Account Control Plane (Instance Profile)
Attach `infrastructure/iam/deployease-control-plane-policy.json` to the `DeployEase-ControlPlane-Role` EC2 instance profile, and create `DeployEase-TargetInstance-Role` using `infrastructure/iam/deployease-target-instance-role.json` for deployed workload EC2 instances.

## Option B: Cross-Account IAM AssumeRole (Recommended for Customer Accounts)

1. In **DeployEase → AWS Accounts**, click **Connect AWS Account** and enter your 12-digit AWS Account ID and a Role Name (e.g., `DeployEaseCrossAccountRole`).
2. DeployEase generates a unique **External ID** (`external_id`).
3. In your AWS IAM Console, create the role `DeployEaseCrossAccountRole` with the following **Trust Policy** (substituting `<CONTROL_PLANE_ACCOUNT_ID>` and `<EXTERNAL_ID>`):
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Principal": {
           "AWS": "arn:aws:iam::<CONTROL_PLANE_ACCOUNT_ID>:root"
         },
         "Action": "sts:AssumeRole",
         "Condition": {
           "StringEquals": {
             "sts:ExternalId": "<EXTERNAL_ID>"
           }
         }
       }
     ]
   }
   ```
4. Attach the least-privilege permissions policy from [deployease-cross-account-policy.json](../infrastructure/iam/deployease-cross-account-policy.json).
5. Also create `DeployEase-TargetInstance-Role` in your account using [deployease-target-instance-role.json](../infrastructure/iam/deployease-target-instance-role.json) with an instance profile named `DeployEase-Workload-Profile`.
6. Return to DeployEase and click **Verify Connection** to confirm STS `AssumeRole` and EC2/SSM readiness.
