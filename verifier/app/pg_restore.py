"""Feature 4: restore a database archive into the isolated recovery server.

Safety properties, all enforced here rather than by convention:

* The target database name is *generated* (``rlab_recovery_<hex>``) and
  pattern-checked. Nothing from the backup or the API reaches a SQL
  identifier.
* ``pg_restore`` is invoked with an argument list and ``shell=False``. There
  is no shell, so there is nothing to inject into.
* The password is passed through ``PGPASSWORD`` in the child environment,
  never on the command line where it would appear in ``ps`` output or in a
  logged command string.
* The restore itself runs as a restricted, non-superuser role. A dump that
  tries to do something privileged fails rather than succeeding quietly.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

from app.config import (
    PostgresAccount,
    admin_account,
    application_account,
    get_settings,
    restore_account,
)
from app.results import InfrastructureFailure, VerificationFailure
from app.safety import assert_safe_database_name, sanitize

FAILURE_DATABASE_RESTORE_FAILED = "DATABASE_RESTORE_FAILED"
FAILURE_INFRA_RECOVERY_DATABASE = "INFRA_RECOVERY_DATABASE_UNAVAILABLE"
FAILURE_INFRA_TIMEOUT = "INFRA_TIMEOUT"


@dataclass(frozen=True)
class RestoreOutcome:
    database_name: str
    exit_code: int
    # pg_restore warns about plenty of harmless things; warnings alone do not
    # fail a restore, but they are surfaced in the report.
    warnings: list[str]
    output: str


def connect(account: PostgresAccount, database: str, *, autocommit: bool = False):
    """Open a psycopg2 connection to the recovery server."""
    s = get_settings()
    try:
        conn = psycopg2.connect(
            host=s.recovery_postgres_host,
            port=s.recovery_postgres_port,
            dbname=database,
            user=account.username,
            password=account.password,
            connect_timeout=int(s.probe_timeout_seconds) or 5,
            application_name="rlab-verifier",
        )
    except psycopg2.Error as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            f"Could not connect to the recovery database: {sanitize(exc, limit=300)}",
        ) from exc
    if autocommit:
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    return conn


def recovery_database_reachable() -> bool:
    """Cheap readiness probe used before a run commits to any work."""
    s = get_settings()
    try:
        with connect(admin_account(), s.recovery_postgres_maintenance_db) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True
    except InfrastructureFailure:
        return False


def create_recovery_database(database_name: str) -> None:
    """Create an empty database owned by the restricted restore role."""
    assert_safe_database_name(database_name)
    s = get_settings()
    restore = restore_account()
    conn = connect(admin_account(), s.recovery_postgres_maintenance_db, autocommit=True)
    try:
        with conn.cursor() as cur:
            # psycopg2's sql.Identifier quotes and escapes the name. The name
            # is generated and pattern-checked as well; both controls stay.
            cur.execute(
                sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0").format(
                    sql.Identifier(database_name), sql.Identifier(restore.username)
                )
            )
    except psycopg2.Error as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            f"Could not create the isolated recovery database: {sanitize(exc, limit=300)}",
        ) from exc
    finally:
        conn.close()


def grant_application_read_access(database_name: str) -> None:
    """Give the restored application read-only access to the restored data.

    Verification exercises the application's read paths only. Granting
    anything more would let a validation bug mutate the very data it is
    supposed to be inspecting.
    """
    assert_safe_database_name(database_name)
    app_user = application_account()
    conn = connect(restore_account(), database_name, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(database_name), sql.Identifier(app_user.username)
                )
            )
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(
                    sql.Identifier(app_user.username)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(
                    sql.Identifier(app_user.username)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                    sql.Identifier(app_user.username)
                )
            )
    except psycopg2.Error as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            f"Could not grant read access to the restored application: {sanitize(exc, limit=300)}",
        ) from exc
    finally:
        conn.close()


def drop_recovery_database(database_name: str) -> None:
    """Drop one run's database. Scoped by the generated-name check."""
    assert_safe_database_name(database_name)
    s = get_settings()
    conn = connect(admin_account(), s.recovery_postgres_maintenance_db, autocommit=True)
    try:
        with conn.cursor() as cur:
            # Terminate leftover sessions (for example a restored application
            # that did not shut down cleanly) so the drop cannot hang.
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (database_name,),
            )
            cur.execute(
                sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name))
            )
    finally:
        conn.close()


def build_pg_restore_command(*, archive_path: str, database_name: str) -> list[str]:
    """Assemble the pg_restore argument list.

    Separated from execution so the exact arguments can be asserted in a test
    without a running PostgreSQL server -- including the absence of any
    password argument.
    """
    assert_safe_database_name(database_name)
    s = get_settings()
    account = restore_account()
    return [
        s.pg_restore_path,
        "--host",
        s.recovery_postgres_host,
        "--port",
        str(s.recovery_postgres_port),
        "--username",
        account.username,
        "--dbname",
        database_name,
        "--no-password",
        # The dump was taken with --no-owner --no-acl; restoring ownership or
        # privileges would also require privileges this role must not have.
        "--no-owner",
        "--no-privileges",
        # Fail loudly. A partially restored database that reports success is
        # the single most misleading outcome this project exists to prevent.
        "--exit-on-error",
        "--single-transaction",
        archive_path,
    ]


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PGPASSWORD"] = restore_account().password
    env["PGCONNECT_TIMEOUT"] = "10"
    return env


def restore_archive(*, archive_path: str, database_name: str) -> RestoreOutcome:
    """Run pg_restore into the generated recovery database."""
    command = build_pg_restore_command(
        archive_path=archive_path, database_name=database_name
    )
    s = get_settings()
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, shell=False
            command,
            env=_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=s.pg_restore_timeout_seconds,
            shell=False,
            check=False,
        )
    except FileNotFoundError as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            f"pg_restore is not available in the verification worker image: {sanitize(exc)}",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_TIMEOUT,
            f"pg_restore exceeded the {s.pg_restore_timeout_seconds}s limit.",
        ) from exc

    output = sanitize((completed.stderr or "") + (completed.stdout or ""))
    warnings = [line for line in output.splitlines() if "warning" in line.lower()]

    if completed.returncode != 0:
        # A non-zero exit is a statement about the *archive*, not the lab: the
        # server answered, and it rejected the dump's contents.
        raise VerificationFailure(
            FAILURE_DATABASE_RESTORE_FAILED,
            f"pg_restore failed with exit code {completed.returncode}. "
            f"{sanitize(output, limit=600)}",
        )

    return RestoreOutcome(
        database_name=database_name,
        exit_code=completed.returncode,
        warnings=warnings[:20],
        output=output,
    )
