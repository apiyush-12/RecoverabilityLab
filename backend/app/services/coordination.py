"""Coordination with the protected application's write gate.

Establishing a clean capture boundary requires the application to stop
accepting mutations while the database and objects are captured. For the
controlled demonstration workload this is done by calling the application's
internal write-pause endpoint.

This is **not** an atomic snapshot facility for arbitrary external
applications. It works because the demo application cooperates.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import httpx

from app.config import get_settings, resolve_coordination_endpoint

logger = logging.getLogger("control_plane.coordination")


class CoordinationError(RuntimeError):
    """Raised when the application write pause could not be established."""


@dataclass(frozen=True)
class WritePause:
    token: str
    lease_expires_at: datetime


class WritePauseClient:
    """Thin client for the demo application's internal coordination API."""

    def __init__(self, base_url: str, token: str, timeout: float = 60.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        return {"X-Internal-Token": self._token}

    def pause(self, *, lease_seconds: int, drain_timeout_seconds: float, reason: str) -> WritePause:
        if not self.configured:
            raise CoordinationError(
                "no internal coordination token is configured; refusing to take an "
                "uncoordinated backup"
            )
        try:
            response = httpx.post(
                f"{self._base_url}/internal/write-pause",
                json={
                    "lease_seconds": lease_seconds,
                    "drain_timeout_seconds": drain_timeout_seconds,
                    "reason": reason,
                },
                headers=self._headers(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise CoordinationError(
                f"cannot reach the application's coordination endpoint: {type(exc).__name__}"
            ) from exc

        if response.status_code == 409:
            raise CoordinationError("application writes are already paused by another coordinator")
        if response.status_code == 401:
            raise CoordinationError("the application rejected the internal coordination token")
        if response.status_code >= 400:
            raise CoordinationError(
                f"application refused the write pause (HTTP {response.status_code})"
            )

        payload = response.json()
        return WritePause(
            token=payload["token"],
            lease_expires_at=datetime.fromisoformat(
                payload["lease_expires_at"].replace("Z", "+00:00")
            ),
        )

    def resume(self, pause: WritePause) -> bool:
        """Release the pause. Returns False if it could not be released."""
        try:
            response = httpx.post(
                f"{self._base_url}/internal/write-resume",
                json={"token": pause.token},
                headers=self._headers(),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            logger.error(
                "Could not resume application writes; the lease will expire on its own",
                extra={
                    "context": {
                        "error": type(exc).__name__,
                        "lease_expires_at": pause.lease_expires_at.isoformat(),
                    }
                },
            )
            return False
        if response.status_code not in (200, 204):
            logger.error(
                "Application refused the resume request; the lease will expire on its own",
                extra={"context": {"status_code": response.status_code}},
            )
            return False
        return True

    def status(self) -> dict:
        response = httpx.get(
            f"{self._base_url}/internal/write-pause",
            headers=self._headers(),
            timeout=self._timeout,
        )
        response.raise_for_status()
        return response.json()


def build_client(health_check_ref: str | None = None) -> WritePauseClient:
    """Build a write-pause client for one protected application.

    The endpoint is resolved from the application's health-check reference
    against a server-side allowlist, so a registration can never point the
    coordinator at an arbitrary host. Omitting the reference keeps the
    Phase 2 behaviour of addressing the demonstration application.
    """
    settings = get_settings()
    endpoint = resolve_coordination_endpoint(health_check_ref or "demo_app_health")
    return WritePauseClient(
        base_url=endpoint.base_url,
        token=endpoint.token,
        timeout=max(30.0, settings.write_pause_drain_timeout_seconds + 15.0),
    )


@contextmanager
def paused_writes(client: WritePauseClient, *, reason: str):
    """Pause application writes for the duration of the block.

    The resume call runs in a ``finally`` path, so writes are released on
    every exit path including failures. Even if the resume call itself fails,
    the application-side lease guarantees writes resume eventually.
    """
    settings = get_settings()
    pause = client.pause(
        lease_seconds=settings.write_pause_lease_seconds,
        drain_timeout_seconds=settings.write_pause_drain_timeout_seconds,
        reason=reason,
    )
    try:
        yield pause
    finally:
        client.resume(pause)
