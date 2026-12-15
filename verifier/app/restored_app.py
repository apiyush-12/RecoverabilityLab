"""Feature 6, level 5: run the real application against the restored data.

The strongest claim a verification can make is not "the bytes came back" but
"the application works on what came back". So this launches the *actual*
demonstration application -- the same source that runs in production, baked
into this image at build time -- pointed at the recovery database and the
recovery bucket, and then drives its real HTTP API.

What this deliberately does not do:

* It never executes anything that came out of the backup. The application
  code is the image's own copy; the backup supplies data only. No restored
  file is executed and no document macro is run.
* It uses only read endpoints. Creating an order would generate a document,
  write to storage and mutate the data under validation; verification must
  observe, not act.
* It runs under the restricted ``recovery_app`` role, which holds SELECT on
  the restored schema and nothing more, so a bug cannot write even if a
  write were attempted.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

import httpx

from app.config import application_account, get_settings
from app.results import (
    LEVEL_APPLICATION_API,
    CheckRecorder,
    InfrastructureFailure,
    Stopwatch,
)
from app.safety import assert_safe_database_name, assert_safe_recovery_bucket, sanitize

CHECK_TYPE = "APPLICATION_API"
FAILURE_INFRA_WORKER = "INFRA_WORKER_UNAVAILABLE"

# Absolute path to the demonstration application's source inside this image.
DEMO_APP_DIR = os.environ.get("DEMO_APP_SOURCE_DIR", "/srv/demo_app")


@dataclass
class RestoredAppProcess:
    process: subprocess.Popen
    base_url: str
    log_tail: list[str] = field(default_factory=list)

    def terminate(self) -> None:
        """Stop the restored application, escalating only if it ignores SIGTERM."""
        if self.process.poll() is not None:
            return
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        except (OSError, ValueError):
            pass


def build_environment(*, database_name: str, recovery_bucket: str) -> dict[str, str]:
    """Environment for the restored application process.

    Separated from launching so a test can assert -- without any running
    infrastructure -- that no production credential and no administrative
    account reaches the child process.
    """
    assert_safe_database_name(database_name)
    assert_safe_recovery_bucket(recovery_bucket)
    s = get_settings()
    account = application_account()

    env = {
        # A deliberately minimal environment. Inheriting os.environ would
        # hand the restored application every credential this worker holds,
        # including the backup repository keys.
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PYTHONPATH": DEMO_APP_DIR,
        "PYTHONUNBUFFERED": "1",
        "HOME": os.environ.get("HOME", "/tmp"),
        "POSTGRES_HOST": s.recovery_postgres_host,
        "POSTGRES_PORT": str(s.recovery_postgres_port),
        "POSTGRES_DB": database_name,
        "POSTGRES_USER": account.username,
        "POSTGRES_PASSWORD": account.password,
        "S3_ENDPOINT_URL": s.recovery_s3_endpoint_url,
        "S3_REGION": s.recovery_s3_region,
        "S3_ACCESS_KEY": s.recovery_s3_access_key,
        "S3_SECRET_KEY": s.recovery_s3_secret_key,
        "S3_BUCKET": recovery_bucket,
        # Seeding would write fabricated rows into the very data being
        # verified, which would make the result meaningless.
        "SEED_ON_STARTUP": "false",
        # No internal token: the coordination endpoints stay unusable on the
        # restored instance, so nothing can pause or resume it.
        "INTERNAL_API_TOKEN": "",
        "LOG_LEVEL": "WARNING",
    }
    return env


def launch(*, database_name: str, recovery_bucket: str) -> RestoredAppProcess:
    """Start the application under uvicorn and wait for it to answer."""
    s = get_settings()
    env = build_environment(database_name=database_name, recovery_bucket=recovery_bucket)
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        s.restored_app_host,
        "--port",
        str(s.restored_app_port),
        "--log-level",
        "warning",
    ]
    try:
        process = subprocess.Popen(  # noqa: S603 - argv list, shell=False
            command,
            cwd=DEMO_APP_DIR,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            shell=False,
            start_new_session=True,
        )
    except (OSError, ValueError) as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_WORKER,
            f"Could not start the restored application: {sanitize(exc, limit=300)}",
        ) from exc

    base_url = f"http://{s.restored_app_host}:{s.restored_app_port}"
    handle = RestoredAppProcess(process=process, base_url=base_url)
    _wait_until_ready(handle, s.restored_app_startup_timeout_seconds)
    return handle


def _wait_until_ready(handle: RestoredAppProcess, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error = "no response"
    while time.monotonic() < deadline:
        if handle.process.poll() is not None:
            output = ""
            try:
                output = handle.process.stdout.read() if handle.process.stdout else ""
            except (OSError, ValueError):
                pass
            raise InfrastructureFailure(
                FAILURE_INFRA_WORKER,
                "The restored application exited during startup: "
                f"{sanitize(output, limit=600)}",
            )
        try:
            response = httpx.get(f"{handle.base_url}/health", timeout=3.0)
            if response.status_code < 500:
                return
            last_error = f"HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            last_error = sanitize(exc, limit=200)
        time.sleep(0.5)

    handle.terminate()
    raise InfrastructureFailure(
        FAILURE_INFRA_WORKER,
        f"The restored application did not become ready within {timeout:.0f}s "
        f"({last_error}).",
    )


def exercise_api(
    *,
    handle: RestoredAppProcess,
    expected_invoice_numbers: set[str],
    recorder: CheckRecorder,
) -> bool:
    """Drive the restored application's read API. Returns True if it works.

    Every request here is a GET. The one endpoint that would create data --
    ``POST /orders`` -- is never called, so verification cannot generate an
    invoice, write to storage, or trigger any outbound action.
    """
    s = get_settings()
    timeout = s.restored_app_request_timeout_seconds
    working = True

    with httpx.Client(base_url=handle.base_url, timeout=timeout) as client:
        working &= _check_health(client, recorder)
        working &= _check_listing(client, recorder)
        working &= _check_invoice_download(client, recorder, expected_invoice_numbers)

    return bool(working)


def _check_health(client: httpx.Client, recorder: CheckRecorder) -> bool:
    timer = Stopwatch()
    try:
        response = client.get("/health")
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_APPLICATION_API,
            "Restored application reports healthy",
            expected="HTTP 200 from /health",
            actual="request failed",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        return False

    ok = response.status_code == 200
    (recorder.passed if ok else recorder.failed)(
        CHECK_TYPE,
        LEVEL_APPLICATION_API,
        "Restored application reports healthy",
        expected="HTTP 200 from /health",
        actual=f"HTTP {response.status_code}, status={body.get('status')!r}",
        detail=sanitize(str(body)),
        duration_seconds=timer.elapsed(),
    )
    return ok


def _check_listing(client: httpx.Client, recorder: CheckRecorder) -> bool:
    """The read endpoints a user would actually hit after a recovery."""
    timer = Stopwatch()
    endpoints = ("/customers", "/orders", "/invoices")
    problems: list[str] = []
    counts: dict[str, int] = {}

    for path in endpoints:
        try:
            response = client.get(path)
            if response.status_code != 200:
                problems.append(f"{path}: HTTP {response.status_code}")
                continue
            payload = response.json()
            if not isinstance(payload, list):
                problems.append(f"{path}: expected a list, got {type(payload).__name__}")
                continue
            counts[path] = len(payload)
        except (httpx.HTTPError, ValueError) as exc:
            problems.append(f"{path}: {sanitize(exc, limit=200)}")

    empty = [p for p, n in counts.items() if n == 0]
    problems.extend(f"{p}: returned no records" for p in empty)

    args = {
        "expected": f"{len(endpoints)} read endpoints return populated lists",
        "actual": ", ".join(f"{p}={n}" for p, n in counts.items()) or "no successful responses",
        "items_checked": len(endpoints),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_APPLICATION_API,
            "Restored application serves its data through the API",
            detail=sanitize("; ".join(problems)),
            **args,
        )
        return False

    recorder.passed(
        CHECK_TYPE,
        LEVEL_APPLICATION_API,
        "Restored application serves its data through the API",
        **args,
    )
    return True


def _check_invoice_download(
    client: httpx.Client, recorder: CheckRecorder, expected_numbers: set[str]
) -> bool:
    """Download real invoice documents through the application.

    This is the end-to-end proof. It joins the restored database row to the
    restored object, through the application's own code, over HTTP -- the
    same path a person would use the morning after a disaster.
    """
    timer = Stopwatch()
    try:
        response = client.get("/invoices")
        invoices = response.json() if response.status_code == 200 else []
    except (httpx.HTTPError, ValueError) as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_APPLICATION_API,
            "Invoice documents download through the restored application",
            expected="invoice list available",
            actual="request failed",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        return False

    if not invoices:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_APPLICATION_API,
            "Invoice documents download through the restored application",
            expected="at least one invoice to download",
            actual="the restored application lists no invoices",
            duration_seconds=timer.elapsed(),
        )
        return False

    problems: list[str] = []
    downloaded = 0
    for invoice in invoices:
        invoice_id = invoice.get("id")
        number = invoice.get("invoice_number")
        try:
            doc = client.get(f"/invoices/{invoice_id}/download")
        except httpx.HTTPError as exc:
            problems.append(f"{number}: {sanitize(exc, limit=200)}")
            continue
        if doc.status_code != 200:
            # A 404 here is the headline failure mode: the row survived, the
            # document did not.
            problems.append(f"{number}: download returned HTTP {doc.status_code}")
            continue
        if not doc.content.startswith(b"%PDF-"):
            problems.append(f"{number}: downloaded content is not a PDF")
            continue
        downloaded += 1

    missing_numbers = sorted(expected_numbers - {i.get("invoice_number") for i in invoices})
    if missing_numbers:
        problems.append(
            f"{len(missing_numbers)} invoices in the restored database are not served "
            f"by the API: {', '.join(missing_numbers[:10])}"
        )

    args = {
        "expected": f"all {len(invoices)} invoice documents download as PDFs",
        "actual": f"{downloaded} of {len(invoices)} downloaded successfully",
        "items_checked": len(invoices),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_APPLICATION_API,
            "Invoice documents download through the restored application",
            detail=sanitize("; ".join(problems[:20])),
            **args,
        )
        return False

    recorder.passed(
        CHECK_TYPE,
        LEVEL_APPLICATION_API,
        "Invoice documents download through the restored application",
        **args,
    )
    return True


def stop_orphaned_process(process: subprocess.Popen | None) -> None:
    """Last-resort cleanup for a restored application left running."""
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (OSError, AttributeError, ProcessLookupError):
        try:
            process.kill()
        except OSError:
            pass
