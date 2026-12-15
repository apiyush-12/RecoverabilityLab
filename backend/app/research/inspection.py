"""Pre-restore package inspection.

Everything here reads the backup package without restoring it, which is
exactly the information a prediction would have available in practice. Two
distinct products come out of it:

* **Features.** The manifest's own counts and sizes, used by
  :mod:`app.research.features` for the dependency indicators.
* **Deterministic findings.** Cheap checks that *prove* the package is
  broken -- a listed artifact that is not in the repository, a stored object
  whose size disagrees with the manifest. These are recorded separately and
  kept out of the predictor matrix, so a later experiment has to beat the
  rule-based baseline rather than rediscover it.

Nothing here downloads an object body. The checks are metadata-only on
purpose: recomputing checksums would be a verification, it would cost what a
verification costs, and the point of the research question is what can be
known *before* paying that.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from rlab_shared.manifest_schema import (
    CHECKSUMS_NAME,
    DATABASE_ARCHIVE_NAME,
    MANIFEST_NAME,
    ManifestValidationError,
    assert_within_prefix,
    validate_manifest,
)

from app.models import Backup
from app.services import repository as repository_service

logger = logging.getLogger("control_plane.research.inspection")

# A cap on how many objects are probed individually. A large package is
# sampled rather than fully enumerated, and the sampling is recorded so the
# findings are not mistaken for an exhaustive check.
MAX_OBJECT_PROBES = 200


@dataclass
class PackageInspection:
    manifest: dict[str, Any] | None = None
    manifest_error: str | None = None
    manifest_valid: bool | None = None
    missing_artifacts: list[str] = field(default_factory=list)
    size_mismatches: list[str] = field(default_factory=list)
    objects_probed: int = 0
    objects_listed: int = 0
    fully_probed: bool = True

    def as_findings_input(self) -> dict[str, Any]:
        return {
            "manifest": self.manifest,
            "manifest_error": self.manifest_error,
            "manifest_valid": self.manifest_valid,
            "missing_artifacts": self.missing_artifacts,
            "size_mismatches": self.size_mismatches,
        }


def _head(client, bucket: str, key: str) -> dict[str, Any] | None:
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
    except BotoCoreError:
        raise


def inspect_package(backup: Backup, *, probe_objects: bool = True) -> PackageInspection:
    """Read and metadata-check a backup package.

    Never raises on a bad package: a package being unreadable is a finding,
    not an error. It does let a genuine infrastructure failure propagate, so
    a storage outage is not silently recorded as "the backup is broken".
    """
    inspection = PackageInspection()
    prefix = backup.repository_prefix.rstrip("/")
    bucket = backup.repository_bucket

    try:
        manifest = repository_service.get_json(f"{prefix}/{MANIFEST_NAME}")
    except FileNotFoundError:
        inspection.manifest_error = "manifest.json is not present in the package"
        return inspection
    except repository_service.RepositoryError as exc:
        inspection.manifest_error = f"manifest could not be read: {exc}"
        return inspection

    inspection.manifest = manifest
    try:
        validate_manifest(manifest)
        inspection.manifest_valid = True
    except ManifestValidationError as exc:
        inspection.manifest_valid = False
        inspection.manifest_error = str(exc)[:500]

    if not probe_objects:
        return inspection

    client = repository_service.get_repository_client()

    for name in (DATABASE_ARCHIVE_NAME, CHECKSUMS_NAME):
        key = f"{prefix}/{name}"
        if _head(client, bucket, key) is None:
            inspection.missing_artifacts.append(name)

    entries = manifest.get("objects")
    if not isinstance(entries, list):
        return inspection

    inspection.objects_listed = len(entries)
    sample = entries[:MAX_OBJECT_PROBES]
    inspection.fully_probed = len(sample) == len(entries)

    for entry in sample:
        backup_key = entry.get("backup_key")
        if not isinstance(backup_key, str):
            continue
        key = f"{prefix}/{backup_key}"
        try:
            # A tampered manifest must not be able to point the probe at
            # another bucket's objects, so the key is bounds-checked first.
            assert_within_prefix(key, prefix)
        except ManifestValidationError:
            inspection.missing_artifacts.append(f"{backup_key} (unsafe path)")
            continue
        head = _head(client, bucket, key)
        inspection.objects_probed += 1
        if head is None:
            inspection.missing_artifacts.append(backup_key)
            continue
        recorded = entry.get("size_bytes")
        actual = head.get("ContentLength")
        if isinstance(recorded, int) and isinstance(actual, int) and recorded != actual:
            inspection.size_mismatches.append(
                f"{backup_key}: manifest records {recorded} bytes, storage holds {actual}"
            )

    if inspection.missing_artifacts or inspection.size_mismatches:
        logger.info(
            "Deterministic pre-restore findings",
            extra={
                "context": {
                    "backup_id": backup.backup_id,
                    "missing": len(inspection.missing_artifacts),
                    "size_mismatches": len(inspection.size_mismatches),
                    "fully_probed": inspection.fully_probed,
                }
            },
        )
    return inspection


__all__ = ["MAX_OBJECT_PROBES", "PackageInspection", "inspect_package"]
