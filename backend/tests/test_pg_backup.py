"""pg_dump command construction and failure handling (no server required)."""
from __future__ import annotations

import subprocess

import pytest

from app.config import DatabaseConnection
from app.services import pg_backup
from app.services.pg_backup import (
    DatabaseBackupError,
    build_pg_dump_command,
    create_database_archive,
)

CONNECTION = DatabaseConnection(
    ref="demo_postgres",
    label="demo",
    host="postgres",
    port=5432,
    database="invoicedb",
    username="invoice_app",
    password="sup3r-s3cret-pw",
)


def test_command_is_an_argument_list_not_a_shell_string() -> None:
    command = build_pg_dump_command(CONNECTION, "/tmp/db.dump", "/usr/bin/pg_dump")
    assert isinstance(command, list)
    assert all(isinstance(part, str) for part in command)
    assert command[0] == "/usr/bin/pg_dump"


def test_command_requests_a_custom_format_archive_for_pg_restore() -> None:
    command = build_pg_dump_command(CONNECTION, "/tmp/db.dump", "pg_dump")
    assert "--format=custom" in command
    assert "--no-owner" in command
    assert "--no-acl" in command
    assert "--file=/tmp/db.dump" in command


def test_command_never_contains_the_password() -> None:
    command = build_pg_dump_command(CONNECTION, "/tmp/db.dump", "pg_dump")
    joined = " ".join(command)
    assert CONNECTION.password not in joined
    assert "--password" not in joined
    assert "--no-password" in command


def test_password_is_passed_through_the_environment() -> None:
    env = pg_backup._subprocess_env(CONNECTION)
    assert env["PGPASSWORD"] == CONNECTION.password


def test_connection_values_are_passed_as_discrete_arguments() -> None:
    """Shell metacharacters in config cannot be interpreted: there is no shell."""
    hostile = DatabaseConnection(
        ref="x",
        label="x",
        host="host; rm -rf /",
        port=5432,
        database="db",
        username="user",
        password="pw",
    )
    command = build_pg_dump_command(hostile, "/tmp/db.dump", "pg_dump")
    assert "--host=host; rm -rf /" in command  # one argv entry, never parsed by a shell


def test_missing_pg_dump_binary_is_reported_clearly(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: None)
    with pytest.raises(DatabaseBackupError, match="was not found on PATH"):
        create_database_archive(CONNECTION, tmp_path / "database.dump")


def test_nonzero_exit_code_fails_and_redacts_the_password(monkeypatch, tmp_path) -> None:
    destination = tmp_path / "database.dump"

    def fake_run(*_args, **_kwargs):
        destination.write_bytes(b"partial")
        return subprocess.CompletedProcess(
            args=["pg_dump"],
            returncode=1,
            stdout="",
            stderr=f"connection failed for password={CONNECTION.password}",
        )

    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(pg_backup.subprocess, "run", fake_run)

    with pytest.raises(DatabaseBackupError) as excinfo:
        create_database_archive(CONNECTION, destination)

    message = str(excinfo.value)
    assert "exited with code 1" in message
    assert CONNECTION.password not in message
    assert "[REDACTED]" in message
    # The partial archive must not be left behind.
    assert not destination.exists()


def test_timeout_is_reported_and_partial_archive_removed(monkeypatch, tmp_path) -> None:
    destination = tmp_path / "database.dump"

    def fake_run(*_args, **_kwargs):
        destination.write_bytes(b"partial")
        raise subprocess.TimeoutExpired(cmd="pg_dump", timeout=5)

    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(pg_backup.subprocess, "run", fake_run)

    with pytest.raises(DatabaseBackupError, match="timed out"):
        create_database_archive(CONNECTION, destination, timeout_seconds=5)
    assert not destination.exists()


def test_success_with_no_output_file_is_treated_as_failure(monkeypatch, tmp_path) -> None:
    """pg_dump claiming success without producing an archive must not pass."""
    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(
        pg_backup.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(["pg_dump"], 0, "", ""),
    )
    with pytest.raises(DatabaseBackupError, match="produced no archive"):
        create_database_archive(CONNECTION, tmp_path / "database.dump")


def test_empty_archive_is_treated_as_failure(monkeypatch, tmp_path) -> None:
    destination = tmp_path / "database.dump"

    def fake_run(*_args, **_kwargs):
        destination.write_bytes(b"")
        return subprocess.CompletedProcess(["pg_dump"], 0, "", "")

    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(pg_backup.subprocess, "run", fake_run)
    with pytest.raises(DatabaseBackupError, match="produced no archive"):
        create_database_archive(CONNECTION, destination)


def test_successful_dump_reports_real_size_and_digest(monkeypatch, tmp_path) -> None:
    import hashlib

    destination = tmp_path / "database.dump"
    payload = b"PGDMP fake custom-format archive" * 100

    def fake_run(*_args, **_kwargs):
        destination.write_bytes(payload)
        return subprocess.CompletedProcess(["pg_dump"], 0, "", "")

    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(pg_backup.subprocess, "run", fake_run)
    monkeypatch.setattr(pg_backup, "read_server_version", lambda conn: "16.6")

    archive = create_database_archive(CONNECTION, destination)
    assert archive.size_bytes == len(payload)
    assert archive.sha256 == hashlib.sha256(payload).hexdigest()
    assert archive.server_version == "16.6"


def test_subprocess_is_never_invoked_through_a_shell(monkeypatch, tmp_path) -> None:
    captured = {}
    destination = tmp_path / "database.dump"

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["shell"] = kwargs.get("shell")
        captured["timeout"] = kwargs.get("timeout")
        destination.write_bytes(b"archive")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(pg_backup, "pg_dump_available", lambda path=None: "/usr/bin/pg_dump")
    monkeypatch.setattr(pg_backup.subprocess, "run", fake_run)
    monkeypatch.setattr(pg_backup, "read_server_version", lambda conn: None)

    create_database_archive(CONNECTION, destination, timeout_seconds=123)
    assert captured["shell"] is False
    assert isinstance(captured["command"], list)
    assert captured["timeout"] == 123
