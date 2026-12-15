"""Verification worker configuration.

Every credential here points at either the isolated recovery environment or
at a read-only view of the backup repository. There is intentionally no
setting for production PostgreSQL or production object storage: the worker
cannot reach them even if a bug tried to.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class VerifierSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_name: str = "RecoverabilityLab Verification Worker"
    version: str = "0.3.0"
    log_level: str = "INFO"
    port: int = 8002

    # Shared secret required on every internal endpoint. The worker refuses
    # to start without one, so it can never be left open by accident.
    verifier_internal_token: str = ""

    # --- Backup repository, read-only -------------------------------------
    backup_s3_endpoint_url: str = "http://seaweedfs:8333"
    backup_s3_region: str = "us-east-1"
    # Credentials for an identity scoped to Read+List on the backup bucket.
    verifier_s3_access_key: str = ""
    verifier_s3_secret_key: str = ""
    backup_repository_bucket: str = "recoverability-backups"

    # --- Recovery PostgreSQL ----------------------------------------------
    recovery_postgres_host: str = "recovery-postgres"
    recovery_postgres_port: int = 5432
    # Connected to for CREATE DATABASE / DROP DATABASE only.
    recovery_postgres_maintenance_db: str = "postgres"
    recovery_admin_user: str = "recovery_admin"
    recovery_admin_password: str = ""
    # Restricted, non-superuser account that actually runs pg_restore.
    recovery_restore_user: str = "recovery_restore"
    recovery_restore_password: str = ""
    # Account handed to the restored application. Never administrative.
    recovery_app_user: str = "recovery_app"
    recovery_app_password: str = ""

    # --- Recovery object storage ------------------------------------------
    recovery_s3_endpoint_url: str = "http://recovery-seaweedfs:8333"
    recovery_s3_region: str = "us-east-1"
    recovery_s3_access_key: str = ""
    recovery_s3_secret_key: str = ""

    # --- Restoration tooling ----------------------------------------------
    pg_restore_path: str = "pg_restore"
    psql_path: str = "psql"
    pg_restore_timeout_seconds: int = 1800
    verifier_work_dir: str = "/var/lib/recoverabilitylab/verify"
    transfer_chunk_bytes: int = 1024 * 1024

    # --- Restored application ---------------------------------------------
    restored_app_host: str = "127.0.0.1"
    restored_app_port: int = 8101
    restored_app_startup_timeout_seconds: float = 60.0
    restored_app_request_timeout_seconds: float = 15.0

    # --- Research fault injection (Phase 4) --------------------------------
    # Empty by default, and a normal deployment leaves it empty. When set,
    # any verification whose package sits under this repository prefix fails
    # with a recovery-environment error instead of being verified.
    #
    # This exists so the research dataset can contain a *genuine* ERROR
    # outcome -- one where the control plane really does record INCONCLUSIVE
    # rather than VERIFICATION_FAILED -- without stopping a container. A
    # simulated outcome would demonstrate nothing about that distinction.
    # The prefix is matched exactly against the start of the package prefix,
    # and only research fixtures are ever written there.
    research_fault_prefix: str = ""

    # --- Run limits --------------------------------------------------------
    verification_timeout_seconds: int = 1800
    # Concurrency is 1 on purpose: a single recovery environment is shared,
    # and overlapping runs could not be attributed to one backup.
    max_concurrent_runs: int = 1
    probe_timeout_seconds: float = 5.0


@lru_cache(maxsize=1)
def get_settings() -> VerifierSettings:
    return VerifierSettings()


@dataclass(frozen=True)
class PostgresAccount:
    """One named PostgreSQL login for the recovery server."""

    role: str
    username: str
    password: str

    def dsn(self, host: str, port: int, database: str) -> str:
        """libpq URI, used only for in-process psycopg2 connections.

        Never logged, never returned through an API, and never passed on a
        command line: pg_restore receives the password through the
        environment instead.
        """
        from urllib.parse import quote

        return (
            f"postgresql://{quote(self.username, safe='')}:{quote(self.password, safe='')}"
            f"@{host}:{port}/{quote(database, safe='')}"
        )


def admin_account() -> PostgresAccount:
    s = get_settings()
    return PostgresAccount("admin", s.recovery_admin_user, s.recovery_admin_password)


def restore_account() -> PostgresAccount:
    s = get_settings()
    return PostgresAccount("restore", s.recovery_restore_user, s.recovery_restore_password)


def application_account() -> PostgresAccount:
    s = get_settings()
    return PostgresAccount("application", s.recovery_app_user, s.recovery_app_password)


def collect_secrets() -> list[str]:
    """Every secret string that must be scrubbed from logs and API output."""
    s = get_settings()
    values = [
        s.verifier_internal_token,
        s.verifier_s3_access_key,
        s.verifier_s3_secret_key,
        s.recovery_admin_password,
        s.recovery_restore_password,
        s.recovery_app_password,
        s.recovery_s3_access_key,
        s.recovery_s3_secret_key,
    ]
    return [v for v in values if v]
