"""Encrypted environment configuration service (SRS Module 9)."""

from __future__ import annotations

from ..extensions import db
from ..models import Application, DeploymentEnvSnapshot, EnvironmentConfiguration
from ..utils.crypto import decrypt_secret, encrypt_secret, mask_secret
from .audit_service import log_activity


def list_env_vars(application_id: int) -> list[dict]:
    """Return environment variable names and masked/non-sensitive values.

    Sensitive variable values are NEVER returned after saving.
    """
    rows = (
        EnvironmentConfiguration.query.filter_by(application_id=application_id)
        .order_by(EnvironmentConfiguration.variable_name.asc())
        .all()
    )
    results = []
    for row in rows:
        display_value = mask_secret() if row.is_sensitive else decrypt_secret(row.encrypted_value)
        results.append(
            {
                "id": row.id,
                "variable_name": row.variable_name,
                "value": display_value,
                "is_sensitive": row.is_sensitive,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )
    return results


def upsert_env_var(
    application: Application,
    variable_name: str,
    variable_value: str,
    is_sensitive: bool,
    user_id: int,
) -> EnvironmentConfiguration:
    """Add or update an encrypted environment variable for an application."""
    row = EnvironmentConfiguration.query.filter_by(
        application_id=application.id, variable_name=variable_name
    ).first()
    encrypted = encrypt_secret(variable_value)
    if row:
        row.encrypted_value = encrypted
        row.is_sensitive = is_sensitive
        row.updated_by = user_id
        action = f"Updated env var {variable_name} for {application.app_name}"
    else:
        row = EnvironmentConfiguration(
            application_id=application.id,
            variable_name=variable_name,
            encrypted_value=encrypted,
            is_sensitive=is_sensitive,
            updated_by=user_id,
        )
        db.session.add(row)
        action = f"Added env var {variable_name} for {application.app_name}"

    log_activity(
        activity=action,
        activity_type="env_config",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return row


def delete_env_var(application: Application, var_id: int, user_id: int) -> bool:
    """Delete an environment variable owned by the application."""
    row = EnvironmentConfiguration.query.filter_by(
        id=var_id, application_id=application.id
    ).first()
    if not row:
        return False
    name = row.variable_name
    db.session.delete(row)
    log_activity(
        activity=f"Deleted env var {name} for {application.app_name}",
        activity_type="env_config",
        user_id=user_id,
        application_id=application.id,
        status="SUCCESS",
        commit=False,
    )
    db.session.commit()
    return True


def get_decrypted_env_map(application_id: int) -> dict[str, str]:
    """Decrypt all current environment variables for target host injection (internal use only)."""
    rows = EnvironmentConfiguration.query.filter_by(application_id=application_id).all()
    return {row.variable_name: decrypt_secret(row.encrypted_value) for row in rows}


def snapshot_env_for_deployment(application_id: int, deployment_id: int) -> int:
    """Copy encrypted env config rows into deployment_env_snapshots for rollback & comparison."""
    rows = EnvironmentConfiguration.query.filter_by(application_id=application_id).all()
    for row in rows:
        db.session.add(
            DeploymentEnvSnapshot(
                deployment_id=deployment_id,
                variable_name=row.variable_name,
                encrypted_value=row.encrypted_value,
                is_sensitive=row.is_sensitive,
            )
        )
    db.session.commit()
    return len(rows)


def restore_env_from_snapshot(application_id: int, target_deployment_id: int, user_id: int) -> dict[str, str]:
    """Restore application environment variables from a previous deployment snapshot."""
    snapshots = DeploymentEnvSnapshot.query.filter_by(
        deployment_id=target_deployment_id
    ).all()
    EnvironmentConfiguration.query.filter_by(application_id=application_id).delete()
    restored: dict[str, str] = {}
    for snap in snapshots:
        db.session.add(
            EnvironmentConfiguration(
                application_id=application_id,
                variable_name=snap.variable_name,
                encrypted_value=snap.encrypted_value,
                is_sensitive=snap.is_sensitive,
                updated_by=user_id,
            )
        )
        restored[snap.variable_name] = decrypt_secret(snap.encrypted_value)
    db.session.commit()
    return restored
