"""Feature 4: how pg_restore is invoked. No PostgreSQL server required."""
from __future__ import annotations

import subprocess

import pytest

from app import pg_restore
from app.config import get_settings
from app.results import InfrastructureFailure, VerificationFailure
from app.safety import new_resource_token, recovery_database_name


@pytest.fixture
def database_name() -> str:
    return recovery_database_name(new_resource_token())


def test_command_is_an_argument_list(database_name):
    command = pg_restore.build_pg_restore_command(
        archive_path="/tmp/database.dump", database_name=database_name
    )
    assert isinstance(command, list)
    assert all(isinstance(part, str) for part in command)


def test_command_never_contains_a_password(database_name):
    """A password on argv would be visible in ps output to any local user."""
    command = pg_restore.build_pg_restore_command(
        archive_path="/tmp/database.dump", database_name=database_name
    )
    joined = " ".join(command)
    assert get_settings().recovery_restore_password not in joined
    assert "--password" not in command
    assert "--no-password" in command


def test_password_is_passed_through_the_environment():
    env = pg_restore._subprocess_env()
    assert env["PGPASSWORD"] == get_settings().recovery_restore_password


def test_command_uses_the_restricted_role(database_name):
    command = pg_restore.build_pg_restore_command(
        archive_path="/tmp/database.dump", database_name=database_name
    )
    assert command[command.index("--username") + 1] == get_settings().recovery_restore_user
    assert get_settings().recovery_restore_user != get_settings().recovery_admin_user


def test_command_fails_loudly_rather_than_partially(database_name):
    """A half-restored database reporting success is the worst outcome."""
    command = pg_restore.build_pg_restore_command(
        archive_path="/tmp/database.dump", database_name=database_name
    )
    assert "--exit-on-error" in command
    assert "--single-transaction" in command


def test_command_does_not_restore_ownership_or_privileges(database_name):
    command = pg_restore.build_pg_restore_command(
        archive_path="/tmp/database.dump", database_name=database_name
    )
    assert "--no-owner" in command
    assert "--no-privileges" in command


def test_refuses_a_database_name_it_did_not_generate():
    with pytest.raises(ValueError):
        pg_restore.build_pg_restore_command(
            archive_path="/tmp/x.dump", database_name="invoicedb"
        )


def test_nonzero_exit_is_a_backup_finding(monkeypatch, database_name):
    """pg_restore rejecting a dump says something about the dump."""

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=1, stdout="", stderr="pg_restore: error: corrupt archive"
        )

    monkeypatch.setattr(pg_restore.subprocess, "run", fake_run)
    with pytest.raises(VerificationFailure) as exc:
        pg_restore.restore_archive(archive_path="/tmp/x.dump", database_name=database_name)
    assert exc.value.category == "DATABASE_RESTORE_FAILED"
    assert "corrupt archive" in exc.value.summary


def test_missing_binary_is_an_infrastructure_failure(monkeypatch, database_name):
    """A missing tool is a broken lab, not a broken backup."""

    def fake_run(*args, **kwargs):
        raise FileNotFoundError("pg_restore")

    monkeypatch.setattr(pg_restore.subprocess, "run", fake_run)
    with pytest.raises(InfrastructureFailure) as exc:
        pg_restore.restore_archive(archive_path="/tmp/x.dump", database_name=database_name)
    assert exc.value.category == "INFRA_RECOVERY_DATABASE_UNAVAILABLE"


def test_timeout_is_an_infrastructure_failure(monkeypatch, database_name):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="pg_restore", timeout=1)

    monkeypatch.setattr(pg_restore.subprocess, "run", fake_run)
    with pytest.raises(InfrastructureFailure) as exc:
        pg_restore.restore_archive(archive_path="/tmp/x.dump", database_name=database_name)
    assert exc.value.category == "INFRA_TIMEOUT"


def test_restore_runs_without_a_shell(monkeypatch, database_name):
    captured = {}

    def fake_run(command, **kwargs):
        captured.update(kwargs)
        captured["command"] = command
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(pg_restore.subprocess, "run", fake_run)
    pg_restore.restore_archive(archive_path="/tmp/x.dump", database_name=database_name)
    assert captured["shell"] is False
    assert isinstance(captured["command"], list)


def test_restore_output_is_sanitized(monkeypatch, database_name):
    secret = get_settings().recovery_restore_password

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="",
            stderr=f"pg_restore: warning: connected with password {secret}",
        )

    monkeypatch.setattr(pg_restore.subprocess, "run", fake_run)
    outcome = pg_restore.restore_archive(
        archive_path="/tmp/x.dump", database_name=database_name
    )
    assert secret not in outcome.output
    assert len(outcome.warnings) == 1
