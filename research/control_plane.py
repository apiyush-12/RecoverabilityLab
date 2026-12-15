"""HTTP client for the control plane, as used by the research runner.

Every privileged operation the runner needs -- taking a backup, building a
fixture from a real package, requesting a verification -- happens through
this client rather than directly. That is what lets the runner hold no
production credentials: the control plane already has them, and it applies
its own guards to each request.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from research.safety import sanitize
from research.settings import get_settings

logger = logging.getLogger("research.control_plane")


class ControlPlaneError(RuntimeError):
    """Raised when the control plane could not be reached or refused a call."""


class ControlPlaneConflict(ControlPlaneError):
    """Raised on HTTP 409: something is already in flight."""


class TimeoutError_(ControlPlaneError):
    """Raised when an operation did not finish inside its budget."""


class ControlPlaneClient:
    def __init__(self, base_url: str | None = None, token: str | None = None) -> None:
        settings = get_settings()
        self._base = (base_url or settings.control_plane_base_url).rstrip("/")
        self._token = token if token is not None else settings.research_internal_token
        self._timeout = settings.control_plane_timeout_seconds

    # -- plumbing ----------------------------------------------------------

    def _headers(self, *, authenticated: bool) -> dict[str, str]:
        if not authenticated:
            return {}
        if not self._token:
            raise ControlPlaneError(
                "no research internal token is configured; the runner refuses to "
                "attempt an unauthenticated research mutation"
            )
        return {"X-Internal-Token": self._token}

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        authenticated: bool = True,
        expected: tuple[int, ...] = (200, 201, 202, 204),
    ) -> Any:
        url = f"{self._base}/api/v1{path}"
        try:
            response = httpx.request(
                method,
                url,
                json=json_body,
                params=params,
                headers=self._headers(authenticated=authenticated),
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            # A transport problem is an infrastructure problem. It is never
            # reported as a scenario outcome.
            raise ControlPlaneError(
                f"cannot reach the control plane at {url}: {type(exc).__name__}"
            ) from exc

        if response.status_code == 409:
            raise ControlPlaneConflict(sanitize(_detail(response)))
        if response.status_code not in expected:
            raise ControlPlaneError(
                f"{method} {path} returned HTTP {response.status_code}: "
                f"{sanitize(_detail(response))}"
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    # -- research metadata --------------------------------------------------

    def research_status(self) -> dict[str, Any]:
        return self._request("GET", "/research/status", authenticated=False)

    def create_run(self, configuration: dict[str, Any], *, start: bool = True) -> dict[str, Any]:
        return self._request(
            "POST",
            "/research/runs",
            json_body={"configuration": configuration, "start_immediately": start},
        )

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/research/runs/{run_id}", authenticated=False)

    def list_runs(self) -> list[dict[str, Any]]:
        return self._request("GET", "/research/runs", authenticated=False)

    def list_scenarios(self, run_id: str) -> list[dict[str, Any]]:
        return self._request(
            "GET", f"/research/runs/{run_id}/scenarios", authenticated=False
        )

    def resume_run(self, run_id: str) -> dict[str, Any]:
        return self._request("POST", f"/research/runs/{run_id}/resume")

    def finish_run(self, run_id: str, **payload: Any) -> dict[str, Any]:
        return self._request("POST", f"/research/runs/{run_id}/finish", json_body=payload)

    def update_scenario(self, scenario_id: str, **changes: Any) -> dict[str, Any]:
        return self._request(
            "PATCH", f"/research/scenarios/{scenario_id}", json_body=changes
        )

    def build_fixture(self, scenario_id: str, **payload: Any) -> dict[str, Any]:
        return self._request(
            "POST", f"/research/scenarios/{scenario_id}/fixture", json_body=payload
        )

    def verify_scenario(self, scenario_id: str, backup_id: str) -> dict[str, Any]:
        """Freeze the features and start the verification, in that order."""
        return self._request(
            "POST",
            f"/research/scenarios/{scenario_id}/verify",
            json_body={"backup_id": backup_id},
        )

    def record_outcome(self, scenario_id: str) -> dict[str, Any]:
        return self._request("POST", f"/research/scenarios/{scenario_id}/record-outcome")

    def cleanup_fixtures(self, run_id: str) -> dict[str, Any]:
        return self._request("POST", f"/research/runs/{run_id}/cleanup-fixtures")

    def export_dataset(self, **payload: Any) -> dict[str, Any]:
        return self._request("POST", "/research/datasets", json_body=payload)

    def list_datasets(self) -> list[dict[str, Any]]:
        return self._request("GET", "/research/datasets", authenticated=False)

    def dataset_quality(self, dataset_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/research/datasets/{dataset_id}/quality", authenticated=False
        )

    # -- applications, backups and verifications ----------------------------

    def list_applications(self) -> list[dict[str, Any]]:
        return self._request("GET", "/applications", authenticated=False)

    def register_application(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST", "/applications", json_body=payload, authenticated=False
        )

    def request_backup(self, application_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/applications/{application_id}/backups",
            json_body={"trigger_type": "MANUAL"},
            authenticated=False,
        )

    def get_backup(self, backup_id: str) -> dict[str, Any]:
        return self._request("GET", f"/backups/{backup_id}", authenticated=False)

    def get_verification(self, verification_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/verifications/{verification_id}", authenticated=False
        )

    # -- waiting ------------------------------------------------------------

    def wait_for_backup(self, backup_id: str, *, timeout: int, poll: float) -> dict[str, Any]:
        """Block until a backup reaches a terminal state.

        A timeout raises rather than returning a partial result: a backup
        whose outcome is unknown must not be fed into the dataset as though
        it had completed.
        """
        deadline = time.monotonic() + timeout
        last_status = ""
        while time.monotonic() < deadline:
            backup = self.get_backup(backup_id)
            status = backup.get("status")
            if status != last_status:
                logger.info(
                    "Backup status",
                    extra={"context": {"backup_id": backup_id, "status": status}},
                )
                last_status = status
            if status in ("COMPLETED", "FAILED"):
                return backup
            time.sleep(poll)
        raise TimeoutError_(
            f"backup {backup_id} did not finish within {timeout}s; its outcome is unknown"
        )

    def wait_for_verification(
        self, verification_id: str, *, timeout: int, poll: float
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_stage = ""
        while time.monotonic() < deadline:
            run = self.get_verification(verification_id)
            stage = run.get("stage") or ""
            if stage != last_stage:
                logger.info(
                    "Verification stage",
                    extra={
                        "context": {"verification_id": verification_id, "stage": stage}
                    },
                )
                last_stage = stage
            if run.get("status") in ("PASSED", "FAILED", "ERROR", "INTERRUPTED"):
                return run
            time.sleep(poll)
        raise TimeoutError_(
            f"verification {verification_id} did not finish within {timeout}s"
        )


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:500]
    if isinstance(payload, dict) and "detail" in payload:
        return str(payload["detail"])[:500]
    return str(payload)[:500]


__all__ = [
    "ControlPlaneClient",
    "ControlPlaneConflict",
    "ControlPlaneError",
    "TimeoutError_",
]
