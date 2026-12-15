"""Probes must never leak credentials in their reported detail."""
from __future__ import annotations

from app.config import DatabaseConnection, get_settings
from app.services import probes


def test_failed_postgres_probe_does_not_leak_password() -> None:
    settings = get_settings()
    connection = DatabaseConnection(
        ref="unreachable",
        label="unreachable test database",
        host="127.0.0.1",
        port=1,
        database="nodb",
        username="nouser",
        password=settings.demo_postgres_password,
    )
    result = probes.check_postgres(connection)
    assert result.status == "unhealthy"
    assert settings.demo_postgres_password not in result.detail
