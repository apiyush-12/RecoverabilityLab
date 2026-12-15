"""Backup manifest schema: constants, structural validation and safety checks.

The writer side (Phase 2 backup engine) and the reader side (Phase 3
verification worker) share this module so a manifest that one produces is
always one the other understands.

Security note: checksums establish *integrity*, not *authenticity*. They
detect corruption and truncation. They do not protect against an attacker who
can modify both the artifacts and the manifest that describes them.
"""
from __future__ import annotations

import posixpath
import re
from typing import Any

MANIFEST_VERSION = 1
SUPPORTED_MANIFEST_VERSIONS = (1,)

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

DATABASE_ARCHIVE_NAME = "database.dump"
MANIFEST_NAME = "manifest.json"
CHECKSUMS_NAME = "checksums.json"
OBJECTS_PREFIX = "objects"

_FORBIDDEN_KEYS = ("password", "secret", "access_key", "secret_key", "credential", "token")


class ManifestValidationError(ValueError):
    """Raised when a manifest does not satisfy the required structure."""


class UnsafeManifestPathError(ManifestValidationError):
    """Raised when a manifest path would escape the backup package.

    A manifest is data read back out of storage. Treating its paths as
    trusted would let a tampered manifest point the worker at arbitrary
    buckets or filesystem locations.
    """


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_PATTERN.match(value))


def is_safe_relative_path(path: Any) -> bool:
    """True when ``path`` is a plain relative POSIX path inside the package.

    Rejects absolute paths, Windows drive letters, UNC paths, parent-directory
    traversal, URL schemes, backslashes and NUL bytes.
    """
    if not isinstance(path, str) or not path:
        return False
    if "\x00" in path or "\\" in path:
        return False
    if path.startswith("/") or path.startswith("~"):
        return False
    if re.match(r"^[A-Za-z]:", path):
        return False
    if "://" in path:
        return False
    segments = path.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return False
    # A normalised path that changes is suspicious.
    return posixpath.normpath(path) == path


def assert_within_prefix(key: str, prefix: str) -> None:
    """Ensure an absolute repository key stays inside the backup's prefix."""
    normalised_prefix = prefix.rstrip("/") + "/"
    if not key.startswith(normalised_prefix) or not is_safe_relative_path(
        key[len(normalised_prefix) :]
    ):
        raise UnsafeManifestPathError(
            f"repository key '{key}' is outside the backup prefix '{normalised_prefix}'"
        )


def validate_manifest(manifest: dict[str, Any]) -> None:
    """Validate manifest structure, raising :class:`ManifestValidationError`.

    Also rejects any manifest that carries something that looks like a
    credential, and any object entry whose paths are unsafe.
    """
    if not isinstance(manifest, dict):
        raise ManifestValidationError("manifest must be a JSON object")

    required_top = (
        "manifest_version",
        "backup_id",
        "application_id",
        "backup_type",
        "consistency_mode",
        "started_at",
        "completed_at",
        "database",
        "objects",
        "statistics",
    )
    missing = [key for key in required_top if key not in manifest]
    if missing:
        raise ManifestValidationError(f"manifest is missing required keys: {sorted(missing)}")

    if manifest["manifest_version"] not in SUPPORTED_MANIFEST_VERSIONS:
        raise ManifestValidationError(
            f"unsupported manifest_version {manifest['manifest_version']!r}; "
            f"expected {MANIFEST_VERSION}"
        )

    for field in ("started_at", "completed_at"):
        value = manifest[field]
        if not isinstance(value, str) or not value.endswith("Z"):
            raise ManifestValidationError(f"{field} must be a UTC timestamp ending in 'Z'")

    database = manifest["database"]
    if not isinstance(database, dict):
        raise ManifestValidationError("manifest database section must be an object")
    for field in ("type", "archive", "size_bytes", "sha256"):
        if field not in database:
            raise ManifestValidationError(f"manifest database section is missing '{field}'")
    if not is_sha256(database["sha256"]):
        raise ManifestValidationError("database sha256 is not a 64-character hex digest")
    if not isinstance(database["size_bytes"], int) or database["size_bytes"] <= 0:
        raise ManifestValidationError("database size_bytes must be a positive integer")
    if not is_safe_relative_path(database["archive"]):
        raise UnsafeManifestPathError(
            f"database archive path {database['archive']!r} is not a safe relative path"
        )

    if not isinstance(manifest["objects"], list):
        raise ManifestValidationError("manifest objects must be a list")

    seen_source: set[str] = set()
    seen_backup: set[str] = set()
    for entry in manifest["objects"]:
        if not isinstance(entry, dict):
            raise ManifestValidationError("each manifest object entry must be an object")
        for field in ("source_key", "backup_key", "size_bytes", "sha256"):
            if field not in entry:
                raise ManifestValidationError(f"object entry is missing '{field}'")
        if not is_sha256(entry["sha256"]):
            raise ManifestValidationError(
                f"object '{entry['source_key']}' has an invalid sha256 digest"
            )
        if not isinstance(entry["size_bytes"], int) or entry["size_bytes"] < 0:
            raise ManifestValidationError(
                f"object '{entry['source_key']}' has an invalid size_bytes"
            )
        if not is_safe_relative_path(entry["source_key"]):
            raise UnsafeManifestPathError(
                f"object source_key {entry['source_key']!r} is not a safe relative path"
            )
        if not is_safe_relative_path(entry["backup_key"]):
            raise UnsafeManifestPathError(
                f"object backup_key {entry['backup_key']!r} is not a safe relative path"
            )
        if entry["source_key"] in seen_source:
            raise ManifestValidationError(
                f"duplicate object source_key {entry['source_key']!r} in manifest"
            )
        if entry["backup_key"] in seen_backup:
            raise ManifestValidationError(
                f"duplicate object backup_key {entry['backup_key']!r} in manifest"
            )
        seen_source.add(entry["source_key"])
        seen_backup.add(entry["backup_key"])

    statistics = manifest["statistics"]
    if not isinstance(statistics, dict):
        raise ManifestValidationError("manifest statistics must be an object")
    if statistics.get("file_count") != len(manifest["objects"]):
        raise ManifestValidationError(
            "statistics.file_count does not match the number of object entries"
        )

    assert_no_secrets(manifest)


def assert_no_secrets(node: Any, path: str = "") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            lowered = str(key).lower()
            if any(bad in lowered for bad in _FORBIDDEN_KEYS):
                raise ManifestValidationError(
                    f"manifest must not contain credential-like field '{path}{key}'"
                )
            assert_no_secrets(value, f"{path}{key}.")
    elif isinstance(node, list):
        for item in node:
            assert_no_secrets(item, path)


def validate_checksums_document(checksums: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    """Cross-check checksums.json against the manifest.

    Returns a list of human-readable discrepancies; an empty list means the
    two documents agree.
    """
    problems: list[str] = []
    if not isinstance(checksums, dict):
        return ["checksums document is not a JSON object"]

    if checksums.get("algorithm") != "sha256":
        problems.append(f"unexpected checksum algorithm {checksums.get('algorithm')!r}")

    database = checksums.get("database") or {}
    manifest_db_digest = manifest.get("database", {}).get("sha256")
    if database.get("sha256") != manifest_db_digest:
        problems.append("checksums.json database digest does not match the manifest")

    recorded = checksums.get("objects") or {}
    expected = {entry["source_key"]: entry["sha256"] for entry in manifest.get("objects", [])}

    for source_key, digest in expected.items():
        if source_key not in recorded:
            problems.append(f"checksums.json is missing object '{source_key}'")
        elif recorded[source_key].get("sha256") != digest:
            problems.append(f"checksums.json digest for '{source_key}' does not match the manifest")

    for source_key in recorded:
        if source_key not in expected:
            problems.append(f"checksums.json records unknown object '{source_key}'")

    return problems
