"""HTTP client for the verification worker's internal API.

The control plane never touches the isolated recovery environment itself. It
asks the worker to run a verification and reads back the result, which is
what keeps recovery credentials out of this process entirely.

Transport problems here are always *infrastructure* problems. A worker that
cannot be reached says nothing about whether a backup is recoverable, so this
module raises a dedicated error type that the caller maps to ERROR rather
than to a failed backup.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger("control_plane.verifier_client")


class VerifierUnavailableError(RuntimeError):
    """The verification worker could not be reached or returned an error."""


class VerifierBusyError(VerifierUnavailableError):
    """The worker is already running a verification."""


def _headers() -> dict[str, str]:
    token = get_settings().verifier_internal_token
    if not token:
        raise VerifierUnavailableError(
            "no verifier internal token is configured; refusing to dispatch"
        )
    return {"X-Internal-Token": token}


def _base_url() -> str:
    return get_settings().verifier_base_url.rstrip("/")


def readiness() -> dict[str, Any]:
    """Ask whether the recovery environment can be used right now."""
    settings = get_settings()
    try:
        response = httpx.get(
            f"{_base_url()}/internal/readiness",
            headers=_headers(),
            timeout=settings.verifier_request_timeout_seconds,
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise VerifierUnavailableError(
            f"the verification worker is unreachable: {type(exc).__name__}"
        ) from exc


def start(
    *,
    verification_id: str,
    backup_id: str,
    application_id: str,
    repository_bucket: str,
    repository_prefix: str,
    database_sha256: str | None,
    file_count: int | None,
) -> dict[str, Any]:
    """Hand a backup package to the worker. Returns the accepted run."""
    settings = get_settings()
    payload = {
        "verification_id": verification_id,
        "backup_id": backup_id,
        "application_id": application_id,
        "repository_bucket": repository_bucket,
        "repository_prefix": repository_prefix,
        "database_sha256": database_sha256,
        "file_count": file_count,
    }
    try:
        response = httpx.post(
            f"{_base_url()}/internal/verifications",
            json=payload,
            headers=_headers(),
            timeout=settings.verifier_request_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        raise VerifierUnavailableError(
            f"the verification worker is unreachable: {type(exc).__name__}"
        ) from exc

    if response.status_code == 409:
        raise VerifierBusyError(
            "the verification worker is already running a verification"
        )
    if response.status_code >= 400:
        raise VerifierUnavailableError(
            f"the verification worker rejected the request (HTTP {response.status_code})"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise VerifierUnavailableError("the worker returned an unreadable response") from exc


def poll(verification_id: str) -> dict[str, Any]:
    """Read the current state of a run."""
    settings = get_settings()
    try:
        response = httpx.get(
            f"{_base_url()}/internal/verifications/{verification_id}",
            headers=_headers(),
            timeout=settings.verifier_request_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        raise VerifierUnavailableError(
            f"the verification worker is unreachable: {type(exc).__name__}"
        ) from exc

    if response.status_code == 404:
        raise VerifierUnavailableError(
            "the verification worker no longer knows about this run"
        )
    if response.status_code >= 400:
        raise VerifierUnavailableError(
            f"the verification worker returned HTTP {response.status_code}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise VerifierUnavailableError("the worker returned an unreadable response") from exc
