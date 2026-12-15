"""Integration tests for the demo invoice application.

These tests exercise the running service (PostgreSQL + object storage + API).
They skip automatically when the demo API is not reachable, so the suite is
safe to run without Docker.
"""
from __future__ import annotations

import os

import httpx
import pytest

DEMO_API_BASE_URL = os.environ.get("DEMO_API_BASE_URL", "http://localhost:8001")


def _service_available() -> bool:
    try:
        response = httpx.get(f"{DEMO_API_BASE_URL}/health", timeout=3.0)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="session")
def api() -> httpx.Client:
    if not _service_available():
        pytest.skip(f"Demo application is not reachable at {DEMO_API_BASE_URL}")
    with httpx.Client(base_url=DEMO_API_BASE_URL, timeout=30.0) as client:
        yield client
