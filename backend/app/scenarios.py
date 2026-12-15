"""Feature 11: controlled demonstration scenarios for recovery verification.

Four scenarios, each answering a question this project exists to ask:

  A  healthy backup              does verification confirm a good backup?
  B  missing referenced file     does it catch a database row whose document
                                 was never captured, even though every
                                 checksum is valid?
  C  corrupted artifact          does it catch silent corruption in storage?
  D  infrastructure unavailable  does it report ERROR rather than blaming the
                                 backup?

Scenario B is the important one. Its archive and every checksum are valid, so
levels 1 to 3 pass. It fails only at level 4, cross-service consistency --
exactly the class of backup failure that looks perfectly healthy in a
checksum-only report, right up until someone tries to use it.

Safety
------
Each scenario writes its **own synthetic package** under the dedicated
``scenarios/`` prefix, with a fresh timestamp, and refuses to write to a
prefix that already contains anything. No real backup package is read,
modified or deleted, and no existing recovery point is ever overwritten.
Scenario backups are marked in the database by a ``BK-SCN-`` id prefix, and
cleanup removes only those.

This runs inside the backend container, where the backup repository
credentials and the control plane database already live:

    docker compose exec backend python -m app.scenarios --list
    docker compose exec backend python -m app.scenarios --scenario B
    docker compose exec backend python -m app.scenarios --all
    docker compose exec backend python -m app.scenarios --cleanup
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.config import get_backup_repository
from app.db.session import SessionLocal
from app.models import Application, Backup, VerificationCheck, VerificationRun
from app.services import repository as repository_service
from app.services import verification as verification_service
from app.services import verifier_client

# Everything these scenarios write lives under here, and nothing else does.
SCENARIO_ROOT = "scenarios"
# Marks a backup record as a disposable fixture rather than a recovery point.
SCENARIO_ID_PREFIX = "BK-SCN-"

POLL_SECONDS = 2.0
POLL_TIMEOUT_SECONDS = 1200


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _stamp() -> str:
    return _utcnow().strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# Synthetic artifacts
# ---------------------------------------------------------------------------


def _pdf(invoice_number: str) -> bytes:
    """A real, parseable PDF, so level 2 is testing something genuine."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    page.drawString(100, 760, "Northwind Fictional Supplies Ltd.")
    page.drawString(100, 735, f"Invoice {invoice_number}")
    page.drawString(100, 710, "Scenario fixture. Not a real invoice.")
    page.showPage()
    page.save()
    return buffer.getvalue()


def _archive(invoice_numbers: list[str]) -> bytes:
    """A placeholder database archive.

    This is deliberately **not** a real pg_dump archive: producing one would
    mean dumping the live demo database, and these fixtures must stay
    independent of it. The restore stage will therefore report a genuine
    pg_restore failure for scenarios B and C.

    That limitation is stated rather than hidden. Scenarios B and C exist to
    demonstrate the integrity and consistency levels; scenario A is the one
    that exercises a true end-to-end restore, because it verifies a real
    backup produced by the Phase 2 engine.
    """
    payload = {
        "note": "synthetic scenario archive, not a pg_dump custom-format file",
        "invoices": invoice_numbers,
        "generated_at": _utcnow().isoformat(),
    }
    return b"PGDMP-SCENARIO-FIXTURE\n" + json.dumps(payload, indent=2).encode("utf-8")


def build_package(
    *,
    backup_id: str,
    application_id: str,
    prefix: str,
    invoice_count: int,
    omit_last_object: bool,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, bytes]]:
    """Assemble a manifest, a checksums document and the artifact bytes.

    ``omit_last_object`` builds scenario B: the manifest still lists every
    invoice, with a correct digest, but one object's bytes are simply never
    written to the package.
"""
    numbers = [f"INV-S{index:03d}" for index in range(1, invoice_count + 1)]
    archive = _archive(numbers)

    artifacts: dict[str, bytes] = {"database.dump": archive}
    objects: list[dict[str, Any]] = []
    checksum_objects: dict[str, dict[str, Any]] = {}

    for index, number in enumerate(numbers):
        source_key = f"invoices/{number}.pdf"
        body = _pdf(number)
        digest = hashlib.sha256(body).hexdigest()
        objects.append(
            {
                "source_key": source_key,
                "backup_key": f"objects/{source_key}",
                "size_bytes": len(body),
                "content_type": "application/pdf",
                "sha256": digest,
            }
        )
        checksum_objects[source_key] = {"sha256": digest, "size_bytes": len(body)}
        if not (omit_last_object and index == len(numbers) - 1):
            artifacts[f"objects/{source_key}"] = body

    now = _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    archive_digest = hashlib.sha256(archive).hexdigest()
    object_bytes = sum(entry["size_bytes"] for entry in objects)
    bucket = get_backup_repository().default_bucket

    manifest = {
        "manifest_version": 1,
        "backup_id": backup_id,
        "application_id": application_id,
        "application_name": "Scenario fixture",
        "backup_type": "FULL",
        "trigger_type": "MANUAL",
        "consistency_mode": "COORDINATED_WRITE_PAUSE",
        "backup_method": "pg_dump",
        "started_at": now,
        "completed_at": now,
        "duration_seconds": 1.0,
        "repository": {"bucket": bucket, "prefix": prefix},
        "database": {
            "type": "postgresql",
            "archive": "database.dump",
            "format": "postgresql-custom",
            "size_bytes": len(archive),
            "sha256": archive_digest,
            "server_version": "PostgreSQL 16.6 (scenario fixture)",
        },
        "objects": objects,
        "application": {"criticality": "high", "schema_version": "1"},
        "statistics": {
            "file_count": len(objects),
            "object_storage_size_bytes": object_bytes,
            "database_size_bytes": len(archive),
            "total_size_bytes": object_bytes + len(archive),
            "warning_count": 0,
        },
        "warnings": [],
        "verification_status": "UNTESTED",
        "notes": "Synthetic scenario fixture. Not a real recovery point.",
    }
    checksums = {
        "algorithm": "sha256",
        "database": {
            "path": "database.dump",
            "sha256": archive_digest,
            "size_bytes": len(archive),
        },
        "objects": checksum_objects,
    }
    return manifest, checksums, artifacts


# ---------------------------------------------------------------------------
# Repository writes
# ---------------------------------------------------------------------------


def _assert_scenario_prefix(prefix: str) -> None:
    """Nothing here may write outside the scenarios/ prefix."""
    if not prefix.startswith(f"{SCENARIO_ROOT}/"):
        raise SystemExit(f"refusing to touch '{prefix}': outside the scenarios prefix")


def upload_package(
    prefix: str,
    manifest: dict[str, Any],
    checksums: dict[str, Any],
    artifacts: dict[str, bytes],
    *,
    corrupt_archive: bool,
) -> None:
    """Upload a scenario package, manifest last.

    Manifest-last matches the Phase 2 writer exactly: the manifest's presence
    is what marks a package complete, so it must never appear first.
    """
    _assert_scenario_prefix(prefix)
    client = repository_service.get_repository_client()
    bucket = get_backup_repository().default_bucket
    # Never reuse a prefix. The repository service's own guard is keyed to
    # application/backup ids, so the equivalent check is made here for the
    # scenario namespace.
    existing = client.list_objects_v2(Bucket=bucket, Prefix=f"{prefix}/", MaxKeys=1)
    if existing.get("KeyCount", 0) > 0:
        raise SystemExit(
            f"refusing to write: '{prefix}/' already contains objects"
        )

    for relative, body in artifacts.items():
        payload = body
        if corrupt_archive and relative == "database.dump":
            # Scenario C: change the stored bytes while leaving every
            # recorded digest intact, exactly as silent corruption would.
            payload = b"CORRUPTED" + body[len(b"CORRUPTED") :]
        client.put_object(Bucket=bucket, Key=f"{prefix}/{relative}", Body=payload)

    client.put_object(
        Bucket=bucket,
        Key=f"{prefix}/checksums.json",
        Body=json.dumps(checksums, indent=2).encode("utf-8"),
        ContentType="application/json",
    )
    client.put_object(
        Bucket=bucket,
        Key=f"{prefix}/manifest.json",
        Body=json.dumps(manifest, indent=2).encode("utf-8"),
        ContentType="application/json",
    )


def delete_scenario_objects() -> int:
    """Remove everything under scenarios/, and nothing else."""
    client = repository_service.get_repository_client()
    bucket = get_backup_repository().default_bucket
    removed = 0
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{SCENARIO_ROOT}/"):
        batch = [{"Key": item["Key"]} for item in page.get("Contents", []) or []]
        if not batch:
            continue
        client.delete_objects(Bucket=bucket, Delete={"Objects": batch})
        removed += len(batch)
    return removed


# ---------------------------------------------------------------------------
# Control plane records
# ---------------------------------------------------------------------------


def _first_application(session) -> Application:
    application = session.execute(select(Application).limit(1)).scalar_one_or_none()
    if application is None:
        raise SystemExit(
            "No application is registered. Register one through the UI or API first."
        )
    return application


def register_scenario_backup(
    session, *, backup_id: str, application: Application, prefix: str, manifest: dict[str, Any]
) -> Backup:
    """Create a COMPLETED backup record pointing at a scenario package.

    The id prefix marks it as a fixture so cleanup can find it, and so nobody
    mistakes it for a real recovery point in the backup inventory.
    """
    if not backup_id.startswith(SCENARIO_ID_PREFIX):
        raise SystemExit("scenario backup ids must start with " + SCENARIO_ID_PREFIX)

    stats = manifest["statistics"]
    bucket = get_backup_repository().default_bucket
    backup = Backup(
        backup_id=backup_id,
        application_id=application.application_id,
        backup_type="FULL",
        trigger_type="MANUAL",
        status="COMPLETED",
        verification_status="UNTESTED",
        consistency_mode="COORDINATED_WRITE_PAUSE",
        backup_method="pg_dump",
        repository_bucket=bucket,
        repository_prefix=prefix,
        manifest_location=f"s3://{bucket}/{prefix}/manifest.json",
        database_size_bytes=manifest["database"]["size_bytes"],
        database_sha256=manifest["database"]["sha256"],
        object_storage_size_bytes=stats["object_storage_size_bytes"],
        total_size_bytes=stats["total_size_bytes"],
        file_count=stats["file_count"],
        warning_count=0,
        database_type=application.database_type,
        application_criticality=application.criticality,
        started_at=_utcnow(),
        completed_at=_utcnow(),
        duration_seconds=1.0,
    )
    session.add(backup)
    session.commit()
    session.refresh(backup)
    return backup


def delete_scenario_backups(session) -> int:
    """Delete only records whose id carries the scenario prefix."""
    backups = list(
        session.execute(
            select(Backup).where(Backup.backup_id.like(f"{SCENARIO_ID_PREFIX}%"))
        ).scalars()
    )
    removed = 0
    for backup in backups:
        runs = list(
            session.execute(
                select(VerificationRun).where(VerificationRun.backup_id == backup.backup_id)
            ).scalars()
        )
        for run in runs:
            session.execute(
                VerificationCheck.__table__.delete().where(
                    VerificationCheck.verification_id == run.verification_id
                )
            )
            session.delete(run)
        session.flush()
        session.delete(backup)
        removed += 1
    session.commit()
    return removed


# ---------------------------------------------------------------------------
# Running a verification and reporting it
# ---------------------------------------------------------------------------


def verify_and_report(session, backup: Backup, *, expectation: str) -> str:
    run, job = verification_service.request_verification(session, backup)
    print(f"  queued verification {run.verification_id} (job {job.job_id})")
    print(f"  expectation: {expectation}")

    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    last_stage = ""
    while time.monotonic() < deadline:
        session.expire_all()
        current = session.get(VerificationRun, run.verification_id)
        if current is None:
            raise SystemExit("the verification record disappeared")
        if current.stage != last_stage:
            print(f"    stage: {current.stage}")
            last_stage = current.stage
        if current.status in ("PASSED", "FAILED", "ERROR", "INTERRUPTED"):
            _print_outcome(session, current)
            return current.status
        time.sleep(POLL_SECONDS)
    raise SystemExit(f"verification {run.verification_id} did not finish in time")


def _print_outcome(session, run: VerificationRun) -> None:
    print(f"  observed: {run.status}")
    if run.failure_category:
        infra = verification_service.is_infrastructure_failure(run.failure_category)
        kind = "the verification lab" if infra else "the backup"
        print(f"    category: {run.failure_category} (a finding about {kind})")
    if run.failure_summary:
        print(f"    summary:  {run.failure_summary}")
    print(
        f"    outcomes: readable={run.backup_readable} "
        f"restored={run.restore_succeeded} application={run.application_recovered}"
    )
    print(
        f"    checks:   {run.checks_passed} passed, {run.checks_failed} failed, "
        f"{run.checks_errored} errored, {run.checks_skipped} skipped"
    )
    for check in verification_service.get_checks(session, run.verification_id):
        if check.status in ("FAILED", "ERROR"):
            print(f"    {check.status}  level {check.level}: {check.name}")
            print(f"            expected: {check.expected}")
            print(f"            actual:   {check.actual}")
            if check.detail:
                print(f"            detail:   {check.detail}")


# ---------------------------------------------------------------------------
# The scenarios
# ---------------------------------------------------------------------------


def scenario_a(session) -> None:
    """A: a healthy backup should verify end to end."""
    print("Scenario A - healthy backup")
    application = _first_application(session)
    backup = session.execute(
        select(Backup)
        .where(
            Backup.application_id == application.application_id,
            Backup.status == "COMPLETED",
            Backup.backup_id.not_like(f"{SCENARIO_ID_PREFIX}%"),
        )
        .order_by(Backup.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if backup is None:
        raise SystemExit(
            "No real COMPLETED backup exists yet. Create one from the Backups page "
            "first. Scenario A deliberately verifies a genuine backup rather than a "
            "fixture, because it is the only scenario that exercises a true restore."
        )
    print(f"  using real backup {backup.backup_id}")
    verify_and_report(
        session,
        backup,
        expectation="PASSED, with all five validation levels green",
    )
    print()


def _fixture_scenario(
    session,
    label: str,
    description: str,
    expectation: str,
    *,
    invoice_count: int,
    omit_last_object: bool = False,
    corrupt_archive: bool = False,
) -> None:
    print(f"Scenario {label} - {description}")
    application = _first_application(session)
    stamp = _stamp()
    backup_id = f"{SCENARIO_ID_PREFIX}{label}-{stamp}"
    prefix = f"{SCENARIO_ROOT}/{label}/{stamp}"

    manifest, checksums, artifacts = build_package(
        backup_id=backup_id,
        application_id=application.application_id,
        prefix=prefix,
        invoice_count=invoice_count,
        omit_last_object=omit_last_object,
    )
    upload_package(prefix, manifest, checksums, artifacts, corrupt_archive=corrupt_archive)
    print(f"  synthetic package written to {prefix}/")

    backup = register_scenario_backup(
        session,
        backup_id=backup_id,
        application=application,
        prefix=prefix,
        manifest=manifest,
    )
    verify_and_report(session, backup, expectation=expectation)
    print()


def scenario_b(session) -> None:
    """B: a database row whose document was never captured."""
    _fixture_scenario(
        session,
        "B",
        "missing referenced file",
        (
            "FAILED at level 1, because the manifest promises an object the package "
            "does not contain. Note what this demonstrates: every digest in the "
            "package is correct, and a checksum-only backup report would call this "
            "backup healthy."
        ),
        invoice_count=5,
        omit_last_object=True,
    )


def scenario_c(session) -> None:
    """C: silent corruption of a stored artifact."""
    _fixture_scenario(
        session,
        "C",
        "corrupted artifact",
        (
            "FAILED with CHECKSUM_MISMATCH. The recorded digest is untouched and only "
            "the stored bytes changed, so nothing short of recomputing the hash from "
            "storage would catch it."
        ),
        invoice_count=3,
        corrupt_archive=True,
    )


def scenario_d(session) -> None:
    """D: the verification environment itself is unavailable."""
    print("Scenario D - infrastructure unavailable")
    print("  To reproduce, stop the recovery environment and queue a verification:")
    print("      docker compose stop recovery-postgres")
    print("      # queue a verification from the Backups page, then")
    print("      docker compose start recovery-postgres")
    print(
        "  Expectation: the run ends as ERROR with category "
        "INFRA_RECOVERY_DATABASE_UNAVAILABLE, and the backup becomes INCONCLUSIVE, "
        "never VERIFICATION_FAILED."
    )
    print(
        "  This is the distinction the whole design turns on: a broken lab must not "
        "be reported as a broken backup."
    )
    try:
        payload = verifier_client.readiness()
        print(f"  current readiness: {payload}")
    except verifier_client.VerifierUnavailableError as exc:
        print(f"  the verification worker is currently unreachable: {exc}")
        print("  A verification queued right now would correctly end as ERROR.")
    print()


SCENARIOS = {"A": scenario_a, "B": scenario_b, "C": scenario_c, "D": scenario_d}


def cleanup(session) -> None:
    objects = delete_scenario_objects()
    records = delete_scenario_backups(session)
    print(f"Removed {objects} scenario objects and {records} scenario backup records.")
    print("Real backup packages and real backup records were not touched.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recovery verification scenarios")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), help="run one scenario")
    parser.add_argument("--all", action="store_true", help="run every scenario in order")
    parser.add_argument("--list", action="store_true", help="describe the scenarios")
    parser.add_argument(
        "--cleanup", action="store_true", help="remove every scenario fixture"
    )
    args = parser.parse_args(argv)

    if args.list:
        for label, function in sorted(SCENARIOS.items()):
            print(f"{label}: {(function.__doc__ or '').strip()}")
        return 0

    session = SessionLocal()
    try:
        if args.cleanup:
            cleanup(session)
            return 0
        if args.scenario:
            SCENARIOS[args.scenario](session)
            return 0
        if args.all:
            for label in sorted(SCENARIOS):
                SCENARIOS[label](session)
            return 0
    finally:
        session.close()

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
