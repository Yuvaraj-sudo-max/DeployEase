"""Verified AWS EC2 instance catalog, resource profiles, EBS validation, and cost preview (Section 5C-5E)."""

from __future__ import annotations

from typing import Any

from ..models import InstancePricing

SUPPORTED_REGIONS: list[dict[str, str]] = [
    {"code": "ap-south-1", "name": "Asia Pacific (Mumbai)"},
    {"code": "ap-south-2", "name": "Asia Pacific (Hyderabad)"},
    {"code": "ap-southeast-1", "name": "Asia Pacific (Singapore)"},
    {"code": "us-east-1", "name": "US East (N. Virginia)"},
    {"code": "us-west-2", "name": "US West (Oregon)"},
    {"code": "eu-west-1", "name": "Europe (Ireland)"},
    {"code": "eu-central-1", "name": "Europe (Frankfurt)"},
]

SUPPORTED_OS_OPTIONS: list[dict[str, str]] = [
    {"id": "ubuntu-24.04", "name": "Ubuntu 24.04 LTS", "ssm_param": "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"},
    {"id": "ubuntu-22.04", "name": "Ubuntu 22.04 LTS", "ssm_param": "/aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp2/ami-id"},
]

RESOURCE_PROFILES: dict[str, dict[str, Any]] = {
    "development": {
        "label": "Development",
        "min_ram_gib": 1.0,
        "recommended_instance": "t3.micro",
        "default_ebs_gb": 20,
        "description": "Low-resource profile (1 GiB+ RAM, 20 GiB EBS gp3).",
    },
    "standard": {
        "label": "Standard",
        "min_ram_gib": 2.0,
        "recommended_instance": "t3.small",
        "default_ebs_gb": 30,
        "description": "Balanced production baseline (2 GiB+ RAM, 30 GiB EBS gp3).",
    },
    "performance": {
        "label": "Performance",
        "min_ram_gib": 4.0,
        "recommended_instance": "t3.medium",
        "default_ebs_gb": 50,
        "description": "Higher memory & compute tier (4 GiB+ RAM, 50 GiB EBS gp3).",
    },
    "custom": {
        "label": "Custom",
        "min_ram_gib": 0.5,
        "recommended_instance": "t3.micro",
        "default_ebs_gb": 20,
        "description": "Select custom EC2 instance type and EBS capacity.",
    },
}

ALL_REGION_CODES = [r["code"] for r in SUPPORTED_REGIONS]

INSTANCE_CATALOG: list[dict[str, Any]] = [
    {
        "instance_type": "t2.micro",
        "family": "t2",
        "vcpu": 1,
        "ram_gib": 1.0,
        "architecture": "x86_64",
        "network": "Low to Moderate",
        "regions": ["us-east-1", "us-west-2", "ap-south-1", "ap-southeast-1", "eu-west-1"],
        "default_hourly_usd": 0.0116,
    },
    {
        "instance_type": "t3.micro",
        "family": "t3",
        "vcpu": 2,
        "ram_gib": 1.0,
        "architecture": "x86_64",
        "network": "Up to 5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0104,
    },
    {
        "instance_type": "t3.small",
        "family": "t3",
        "vcpu": 2,
        "ram_gib": 2.0,
        "architecture": "x86_64",
        "network": "Up to 5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0208,
    },
    {
        "instance_type": "t3.medium",
        "family": "t3",
        "vcpu": 2,
        "ram_gib": 4.0,
        "architecture": "x86_64",
        "network": "Up to 5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0416,
    },
    {
        "instance_type": "t3.large",
        "family": "t3",
        "vcpu": 2,
        "ram_gib": 8.0,
        "architecture": "x86_64",
        "network": "Up to 5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0832,
    },
    {
        "instance_type": "c6i.large",
        "family": "c6i",
        "vcpu": 2,
        "ram_gib": 4.0,
        "architecture": "x86_64",
        "network": "Up to 12.5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0850,
    },
    {
        "instance_type": "m6i.large",
        "family": "m6i",
        "vcpu": 2,
        "ram_gib": 8.0,
        "architecture": "x86_64",
        "network": "Up to 12.5 Gigabit",
        "regions": ALL_REGION_CODES,
        "default_hourly_usd": 0.0960,
    },
]

EBS_MONTHLY_RATE_PER_GB = {
    "gp3": 0.08,
    "gp2": 0.10,
    "io2": 0.125,
}

REQUIRED_IAM_PERMISSIONS = [
    "ec2:DescribeInstances, ec2:DescribeImages, ec2:DescribeVpcs",
    "ec2:RunInstances, ec2:CreateSecurityGroup, ec2:AuthorizeSecurityGroupIngress, ec2:CreateTags",
    "s3:GetObject (presigned artifact download)",
    "ssm:GetParameter, ssm:DescribeInstanceInformation, ssm:SendCommand",
    "iam:PassRole (DeployEase-TargetInstance-Role)",
]


def get_instance_spec(instance_type: str) -> dict[str, Any] | None:
    """Return verified metadata for an EC2 instance type."""
    for item in INSTANCE_CATALOG:
        if item["instance_type"] == instance_type:
            return item
    return None


def get_hourly_ec2_rate(region: str, instance_type: str) -> float:
    """Fetch configured regional EC2 hourly rate or catalog fallback."""
    row = InstancePricing.query.filter_by(region=region, instance_type=instance_type).first()
    if row:
        return float(row.hourly_rate_usd)
    spec = get_instance_spec(instance_type)
    return float(spec["default_hourly_usd"]) if spec else 0.0104


def evaluate_infrastructure_selection(
    region: str,
    instance_type: str,
    resource_profile: str = "development",
    min_ram_gib: float | None = None,
    ebs_size_gb: int = 20,
    ebs_volume_type: str = "gp3",
    http_enabled: bool = True,
    https_enabled: bool = False,
    ssh_enabled: bool = False,
    authorized_ssh_cidr: str | None = None,
    custom_ports: list[int] | None = None,
) -> dict[str, Any]:
    """Validate infrastructure specs, suggest compatible alternatives, and build cost/IAM summary."""
    errors: list[str] = []
    warnings: list[str] = []
    alternatives: list[dict[str, Any]] = []

    valid_regions = {r["code"] for r in SUPPORTED_REGIONS}
    if region not in valid_regions:
        errors.append(f"Unsupported AWS region '{region}'.")

    profile = RESOURCE_PROFILES.get(resource_profile, RESOURCE_PROFILES["custom"])
    required_ram = min_ram_gib if min_ram_gib is not None else float(profile["min_ram_gib"])

    spec = get_instance_spec(instance_type)
    if not spec:
        errors.append(f"Unknown or unsupported EC2 instance type '{instance_type}'.")
    else:
        if region not in spec["regions"]:
            errors.append(f"Instance type '{instance_type}' is not available in region '{region}'.")
        if spec["ram_gib"] < required_ram:
            errors.append(
                f"Selected instance '{instance_type}' has {spec['ram_gib']} GiB RAM, "
                f"below the {resource_profile} requirement of {required_ram} GiB RAM."
            )

    if errors:
        alternatives = [
            {
                "instance_type": cand["instance_type"],
                "vcpu": cand["vcpu"],
                "ram_gib": cand["ram_gib"],
                "hourly_usd": get_hourly_ec2_rate(region, cand["instance_type"]),
            }
            for cand in INSTANCE_CATALOG
            if region in cand["regions"] and cand["ram_gib"] >= required_ram
        ]

    if ebs_volume_type not in EBS_MONTHLY_RATE_PER_GB:
        errors.append(f"Unsupported EBS volume type '{ebs_volume_type}'.")
    if not (8 <= ebs_size_gb <= 16384):
        errors.append("EBS volume size must be between 8 GiB and 16384 GiB.")

    sg_rules: list[dict[str, Any]] = []
    if http_enabled:
        sg_rules.append({"protocol": "tcp", "port": 80, "cidr": "0.0.0.0/0", "description": "HTTP"})
    if https_enabled:
        sg_rules.append({"protocol": "tcp", "port": 443, "cidr": "0.0.0.0/0", "description": "HTTPS"})
    if ssh_enabled:
        cidr = (authorized_ssh_cidr or "").strip()
        if not cidr:
            errors.append("Authorized SSH IP CIDR is required when SSH is enabled.")
        elif cidr == "0.0.0.0/0":
            errors.append("SSH access to 0.0.0.0/0 is strictly prohibited.")
        else:
            sg_rules.append({"protocol": "tcp", "port": 22, "cidr": cidr, "description": "Restricted SSH"})
    for port in custom_ports or []:
        if not (1 <= int(port) <= 65535):
            errors.append(f"Invalid custom TCP port: {port}")
        else:
            sg_rules.append({"protocol": "tcp", "port": int(port), "cidr": "0.0.0.0/0", "description": "Custom App Port"})

    if not http_enabled and not https_enabled and not custom_ports:
        warnings.append("No public HTTP/HTTPS or custom ports enabled; app will only be reachable internally.")

    ec2_hourly = get_hourly_ec2_rate(region, instance_type) if spec else 0.0
    ebs_monthly = round(ebs_size_gb * EBS_MONTHLY_RATE_PER_GB.get(ebs_volume_type, 0.08), 4)
    ebs_hourly = round(ebs_monthly / 730.0, 5)
    total_hourly = round(ec2_hourly + ebs_hourly, 5)
    est_daily = round(total_hourly * 24.0, 4)
    est_monthly = round(total_hourly * 730.0, 2)

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "alternatives": alternatives,
        "instance_spec": spec,
        "security_group_rules": sg_rules,
        "cost_estimate": {
            "ec2_hourly_usd": ec2_hourly,
            "ebs_hourly_usd": ebs_hourly,
            "total_hourly_usd": total_hourly,
            "estimated_daily_usd": est_daily,
            "estimated_monthly_usd": est_monthly,
            "disclaimer": "Estimated charges cover EC2 compute and EBS volume rates; excludes data transfer and taxes.",
        },
        "required_iam_permissions": REQUIRED_IAM_PERMISSIONS,
    }
