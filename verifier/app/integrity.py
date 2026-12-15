"""Feature 3: validate a backup package before attempting any restore.

Order matters here. Reading the manifest, trusting its paths, and only then
checking digests would let a malicious or corrupted manifest direct reads and
writes outside the package. So every path is proven safe and in-prefix before
it is used, and digests are recomputed from the bytes actually stored in the
repository rather than taken from any recorded field.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rlab_shared.checksums import digests_match, sha256_of_chunks
from rlab_shared.manifest_schema import (
    CHECKSUMS_NAME,
    DATABASE_ARCHIVE_NAME,
    MANIFEST_NAME,
    SUPPORTED_MANIFEST_VERSIONS,
    ManifestValidationError,
    UnsafeManifestPathError,
    assert_within_prefix,
    is_safe_relative_path,
    validate_checksums_document,
    validate_manifest,
)

from app import repository
from app.config import get_settings
from app.results import (
    LEVEL_INTEGRITY,
    CheckRecorder,
    InfrastructureFailure,
    Stopwatch,
    VerificationFailure,
)
from app.safety import sanitize

CHECK_TYPE = "INTEGRITY"

FAILURE_MANIFEST_INVALID = "MANIFEST_INVALID"
FAILURE_UNSAFE_MANIFEST_PATH = "UNSAFE_MANIFEST_PATH"
FAILURE_MISSING_ARTIFACT = "MISSING_ARTIFACT"
FAILURE_CHECKSUM_MISMATCH = "CHECKSUM_MISMATCH"
FAILURE_INFRA_REPOSITORY = "INFRA_REPOSITORY_UNAVAILABLE"


@dataclass
class PackageContents:
    """A validated backup package, with absolute repository keys resolved."""

    bucket: str
    prefix: str
    manifest: dict[str, Any]
    checksums: dict[str, Any] | None
    database_key: str
    database_sha256: str
    database_size_bytes: int
    # source_key -> {"backup_key", "sha256", "size_bytes", "content_type"}
    objects: dict[str, dict[str, Any]]

    @property
    def object_count(self) -> int:
        return len(self.objects)


def _normalise_prefix(prefix: str) -> str:
    return prefix.rstrip("/")


def load_and_validate(
    *,
    client,
    bucket: str,
    prefix: str,
    expected_backup_id: str,
    expected_application_id: str,
    recorded_database_sha256: str | None,
    recorded_file_count: int | None,
    recorder: CheckRecorder,
) -> PackageContents:
    """Read and fully validate the package. Raises on any problem."""
    prefix = _normalise_prefix(prefix)
    manifest = _read_manifest(client, bucket, prefix, recorder)
    _check_manifest_structure(manifest, recorder)
    _check_identity(manifest, expected_backup_id, expected_application_id, recorder)

    database_key, objects = _resolve_keys(manifest, bucket, prefix, recorder)
    checksums = _read_checksums(client, bucket, prefix, manifest, recorder)
    _check_artifacts_present(client, bucket, database_key, objects, recorder)
    _check_recorded_metadata(manifest, recorded_database_sha256, recorded_file_count, recorder)

    db_info = manifest.get("database", {})
    return PackageContents(
        bucket=bucket,
        prefix=prefix,
        manifest=manifest,
        checksums=checksums,
        database_key=database_key,
        database_sha256=db_info.get("sha256", ""),
        database_size_bytes=int(db_info.get("size_bytes") or 0),
        objects=objects,
    )


def _read_manifest(client, bucket: str, prefix: str, recorder: CheckRecorder) -> dict[str, Any]:
    timer = Stopwatch()
    key = f"{prefix}/{MANIFEST_NAME}"
    try:
        manifest = repository.get_json(client, bucket, key)
    except repository.ArtifactMissingError as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Manifest is present",
            expected=f"{MANIFEST_NAME} exists in the package",
            actual="not found",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        # A missing manifest means the package was never completed: the
        # manifest is written last precisely so its presence marks completion.
        raise VerificationFailure(
            FAILURE_MISSING_ARTIFACT,
            "The backup package has no manifest, so it was never completed.",
        ) from exc
    except repository.RepositoryError as exc:
        recorder.errored(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Manifest is readable",
            expected="manifest downloaded from the backup repository",
            actual="repository unavailable",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_REPOSITORY, "The backup repository could not be read."
        ) from exc

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Manifest is present and readable",
        expected=f"{MANIFEST_NAME} exists and parses as JSON",
        actual="manifest loaded",
        duration_seconds=timer.elapsed(),
    )
    return manifest


def _check_manifest_structure(manifest: dict[str, Any], recorder: CheckRecorder) -> None:
    timer = Stopwatch()
    version = manifest.get("manifest_version")
    try:
        validate_manifest(manifest)
    except UnsafeManifestPathError as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Manifest paths are safe",
            expected="every path is a normalised relative path inside the package",
            actual="unsafe path rejected",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_UNSAFE_MANIFEST_PATH,
            "The manifest contains a path that would escape the backup package.",
        ) from exc
    except ManifestValidationError as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Manifest structure is valid",
            expected=f"manifest_version in {list(SUPPORTED_MANIFEST_VERSIONS)} with required fields",
            actual=f"manifest_version={version!r}, validation rejected",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_MANIFEST_INVALID, f"The manifest is not valid: {sanitize(exc, limit=300)}"
        ) from exc

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Manifest structure is valid",
        expected=f"manifest_version in {list(SUPPORTED_MANIFEST_VERSIONS)} with required fields",
        actual=f"manifest_version={version}",
        items_checked=len(manifest.get("objects", [])),
        duration_seconds=timer.elapsed(),
    )


def _check_identity(
    manifest: dict[str, Any],
    expected_backup_id: str,
    expected_application_id: str,
    recorder: CheckRecorder,
) -> None:
    """The manifest must describe the backup the control plane asked about.

    Without this, a mix-up in repository paths could verify one backup and
    report the result against another.
    """
    timer = Stopwatch()
    actual_backup = manifest.get("backup_id")
    actual_application = manifest.get("application_id")
    expected = f"backup_id={expected_backup_id}, application_id={expected_application_id}"
    actual = f"backup_id={actual_backup}, application_id={actual_application}"

    if actual_backup != expected_backup_id or actual_application != expected_application_id:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Manifest identifies the expected backup",
            expected=expected,
            actual=actual,
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_MANIFEST_INVALID,
            "The manifest describes a different backup than the one requested.",
        )

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Manifest identifies the expected backup",
        expected=expected,
        actual=actual,
        duration_seconds=timer.elapsed(),
    )


def _resolve_keys(
    manifest: dict[str, Any], bucket: str, prefix: str, recorder: CheckRecorder
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Turn manifest-relative paths into absolute keys, proving each is in-prefix."""
    timer = Stopwatch()
    archive = manifest.get("database", {}).get("archive") or DATABASE_ARCHIVE_NAME
    objects: dict[str, dict[str, Any]] = {}
    try:
        if not is_safe_relative_path(archive):
            raise UnsafeManifestPathError(f"unsafe database archive path {archive!r}")
        database_key = f"{prefix}/{archive}"
        assert_within_prefix(database_key, prefix)

        for entry in manifest.get("objects", []):
            source_key = entry["source_key"]
            backup_key = entry["backup_key"]
            if not is_safe_relative_path(backup_key):
                raise UnsafeManifestPathError(f"unsafe backup_key {backup_key!r}")
            if not is_safe_relative_path(source_key):
                raise UnsafeManifestPathError(f"unsafe source_key {source_key!r}")
            absolute = f"{prefix}/{backup_key}"
            assert_within_prefix(absolute, prefix)
            objects[source_key] = {
                "backup_key": absolute,
                "sha256": entry["sha256"],
                "size_bytes": int(entry.get("size_bytes") or 0),
                "content_type": entry.get("content_type"),
            }
    except (UnsafeManifestPathError, ManifestValidationError, KeyError, TypeError) as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Every artifact path stays inside the backup package",
            expected=f"all keys under '{prefix}/'",
            actual="a path outside the package was rejected",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_UNSAFE_MANIFEST_PATH,
            "The manifest references a location outside the backup package.",
        ) from exc

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Every artifact path stays inside the backup package",
        expected=f"all keys under '{prefix}/'",
        actual=f"{len(objects) + 1} paths validated",
        items_checked=len(objects) + 1,
        items_failed=0,
        duration_seconds=timer.elapsed(),
    )
    return database_key, objects


def _read_checksums(
    client, bucket: str, prefix: str, manifest: dict[str, Any], recorder: CheckRecorder
) -> dict[str, Any] | None:
    """Cross-check checksums.json against the manifest.

    A disagreement between the two documents means the package is internally
    inconsistent, which is a finding even before a single byte is hashed.
    """
    timer = Stopwatch()
    key = f"{prefix}/{CHECKSUMS_NAME}"
    try:
        checksums = repository.get_json(client, bucket, key)
    except repository.ArtifactMissingError as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Checksum document agrees with the manifest",
            expected=f"{CHECKSUMS_NAME} exists in the package",
            actual="not found",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_MISSING_ARTIFACT, "The backup package has no checksums.json."
        ) from exc
    except repository.RepositoryError as exc:
        recorder.errored(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Checksum document agrees with the manifest",
            expected=f"{CHECKSUMS_NAME} downloaded",
            actual="repository unavailable",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_REPOSITORY, "The backup repository could not be read."
        ) from exc

    problems = validate_checksums_document(checksums, manifest)
    if problems:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Checksum document agrees with the manifest",
            expected="checksums.json records the same digests as the manifest",
            actual=f"{len(problems)} discrepancies",
            detail=sanitize("; ".join(problems[:20])),
            items_checked=len(manifest.get("objects", [])) + 1,
            items_failed=len(problems),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_CHECKSUM_MISMATCH,
            "checksums.json and the manifest disagree about the package contents.",
        )

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Checksum document agrees with the manifest",
        expected="checksums.json records the same digests as the manifest",
        actual="documents agree",
        items_checked=len(manifest.get("objects", [])) + 1,
        items_failed=0,
        duration_seconds=timer.elapsed(),
    )
    return checksums


def _check_artifacts_present(
    client,
    bucket: str,
    database_key: str,
    objects: dict[str, dict[str, Any]],
    recorder: CheckRecorder,
) -> None:
    """Confirm every artifact the manifest promises actually exists."""
    timer = Stopwatch()
    missing: list[str] = []
    wrong_size: list[str] = []
    try:
        summary = repository.head_object(client, bucket, database_key)
        if summary.size_bytes == 0:
            wrong_size.append(f"{database_key} is empty")
    except repository.ArtifactMissingError:
        missing.append(database_key)
    except repository.RepositoryError as exc:
        recorder.errored(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "All promised artifacts exist",
            expected=f"{len(objects) + 1} artifacts present",
            actual="repository unavailable",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_REPOSITORY, "The backup repository could not be read."
        ) from exc

    for source_key, entry in objects.items():
        try:
            summary = repository.head_object(client, bucket, entry["backup_key"])
        except repository.ArtifactMissingError:
            missing.append(entry["backup_key"])
            continue
        except repository.RepositoryError as exc:
            recorder.errored(
                CHECK_TYPE,
                LEVEL_INTEGRITY,
                "All promised artifacts exist",
                expected=f"{len(objects) + 1} artifacts present",
                actual="repository unavailable",
                detail=sanitize(exc),
                duration_seconds=timer.elapsed(),
            )
            raise InfrastructureFailure(
                FAILURE_INFRA_REPOSITORY, "The backup repository could not be read."
            ) from exc
        if summary.size_bytes != entry["size_bytes"]:
            wrong_size.append(
                f"{source_key}: manifest says {entry['size_bytes']} bytes, "
                f"stored object is {summary.size_bytes}"
            )

    problems = [f"missing: {k}" for k in missing] + wrong_size
    if problems:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "All promised artifacts exist at the recorded size",
            expected=f"{len(objects) + 1} artifacts present with matching sizes",
            actual=f"{len(problems)} problems",
            detail=sanitize("; ".join(problems[:20])),
            items_checked=len(objects) + 1,
            items_failed=len(problems),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_MISSING_ARTIFACT if missing else FAILURE_CHECKSUM_MISMATCH,
            "The backup package does not contain every artifact its manifest promises.",
        )

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "All promised artifacts exist at the recorded size",
        expected=f"{len(objects) + 1} artifacts present with matching sizes",
        actual=f"{len(objects) + 1} artifacts confirmed",
        items_checked=len(objects) + 1,
        items_failed=0,
        duration_seconds=timer.elapsed(),
    )


def _check_recorded_metadata(
    manifest: dict[str, Any],
    recorded_database_sha256: str | None,
    recorded_file_count: int | None,
    recorder: CheckRecorder,
) -> None:
    """Compare the manifest with what the control plane recorded at backup time.

    These are two independent records of the same event. If they disagree,
    one of them has been altered or the wrong package is being verified.
    """
    timer = Stopwatch()
    problems: list[str] = []
    manifest_digest = manifest.get("database", {}).get("sha256")
    manifest_files = manifest.get("statistics", {}).get("file_count")

    if recorded_database_sha256 and not digests_match(recorded_database_sha256, manifest_digest):
        problems.append("control plane database digest differs from the manifest")
    if recorded_file_count is not None and manifest_files != recorded_file_count:
        problems.append(
            f"control plane recorded {recorded_file_count} files, manifest says {manifest_files}"
        )

    expected = "control plane metadata matches the manifest"
    if problems:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Control plane metadata matches the manifest",
            expected=expected,
            actual=f"{len(problems)} discrepancies",
            detail=sanitize("; ".join(problems)),
            items_failed=len(problems),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_CHECKSUM_MISMATCH,
            "The stored manifest disagrees with the control plane's own backup record.",
        )

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Control plane metadata matches the manifest",
        expected=expected,
        actual="records agree",
        duration_seconds=timer.elapsed(),
    )


def verify_archive_digest(
    *, client, package: PackageContents, recorder: CheckRecorder
) -> None:
    """Recompute the database archive's SHA-256 from the stored bytes.

    This is the check that actually proves the archive was not corrupted in
    storage. Everything before it compared one *record* against another.
    """
    timer = Stopwatch()
    settings = get_settings()
    try:
        stream = repository.iter_object_stream(
            client, package.bucket, package.database_key, settings.transfer_chunk_bytes
        )
        actual, _size = sha256_of_chunks(stream)
    except repository.ArtifactMissingError as exc:
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Database archive matches its recorded SHA-256",
            expected=package.database_sha256,
            actual="archive missing",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_MISSING_ARTIFACT, "The database archive is missing from the package."
        ) from exc
    except repository.RepositoryError as exc:
        recorder.errored(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Database archive matches its recorded SHA-256",
            expected=package.database_sha256,
            actual="repository unavailable",
            detail=sanitize(exc),
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_REPOSITORY, "The backup repository could not be read."
        ) from exc

    if not digests_match(package.database_sha256, actual):
        recorder.failed(
            CHECK_TYPE,
            LEVEL_INTEGRITY,
            "Database archive matches its recorded SHA-256",
            expected=package.database_sha256,
            actual=actual,
            detail="The stored archive's bytes do not hash to the recorded digest.",
            items_checked=1,
            items_failed=1,
            duration_seconds=timer.elapsed(),
        )
        raise VerificationFailure(
            FAILURE_CHECKSUM_MISMATCH,
            "The database archive is corrupted: its contents do not match the recorded digest.",
        )

    recorder.passed(
        CHECK_TYPE,
        LEVEL_INTEGRITY,
        "Database archive matches its recorded SHA-256",
        expected=package.database_sha256,
        actual=actual,
        items_checked=1,
        items_failed=0,
        duration_seconds=timer.elapsed(),
    )
