"""SHA-256 calculation and backup repository path generation."""
from __future__ import annotations

import hashlib
import io

from app.services import repository
from app.services.checksums import sha256_of_bytes, sha256_of_file, sha256_of_stream

# Known-answer vectors, so a broken implementation cannot agree with itself.
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
ABC_SHA256 = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_known_answer_vectors() -> None:
    assert sha256_of_bytes(b"") == EMPTY_SHA256
    assert sha256_of_bytes(b"abc") == ABC_SHA256


def test_stream_hashing_matches_hashlib_across_chunk_boundaries() -> None:
    payload = bytes(range(256)) * 5000  # 1.28 MB, larger than one chunk
    expected = hashlib.sha256(payload).hexdigest()
    for chunk in (1, 7, 1024, 1024 * 1024):
        digest, size = sha256_of_stream(io.BytesIO(payload), chunk_bytes=chunk)
        assert digest == expected, f"chunk size {chunk}"
        assert size == len(payload)


def test_file_hashing_reports_digest_and_size(tmp_path) -> None:
    path = tmp_path / "sample.bin"
    payload = b"\x00\xff" * 100_000
    path.write_bytes(payload)
    digest, size = sha256_of_file(path)
    assert digest == hashlib.sha256(payload).hexdigest()
    assert size == len(payload)


def test_binary_content_is_not_assumed_to_be_text(tmp_path) -> None:
    """Arbitrary binary content must hash correctly, not just PDFs."""
    path = tmp_path / "random.bin"
    payload = bytes([(i * 37) % 256 for i in range(10_000)])
    path.write_bytes(payload)
    assert sha256_of_file(path)[0] == hashlib.sha256(payload).hexdigest()


def test_backup_prefix_is_scoped_by_application_and_backup() -> None:
    assert repository.backup_prefix("APP-001", "BK-001") == "applications/APP-001/BK-001"


def test_database_archive_key() -> None:
    assert (
        repository.database_archive_key("APP-001", "BK-001")
        == "applications/APP-001/BK-001/database.dump"
    )


def test_object_key_preserves_the_original_source_key() -> None:
    assert (
        repository.object_backup_key("APP-001", "BK-001", "invoices/INV-001.pdf")
        == "applications/APP-001/BK-001/objects/invoices/INV-001.pdf"
    )


def test_object_key_supports_deeply_nested_keys() -> None:
    assert (
        repository.object_backup_key("APP-001", "BK-002", "a/b/c/d/e/file.bin")
        == "applications/APP-001/BK-002/objects/a/b/c/d/e/file.bin"
    )


def test_object_key_normalises_a_leading_slash() -> None:
    assert (
        repository.object_backup_key("APP-001", "BK-001", "/invoices/INV-002.pdf")
        == "applications/APP-001/BK-001/objects/invoices/INV-002.pdf"
    )


def test_manifest_and_checksums_live_inside_the_package() -> None:
    prefix = repository.backup_prefix("APP-001", "BK-001")
    assert repository.manifest_key("APP-001", "BK-001") == f"{prefix}/manifest.json"
    assert repository.checksums_key("APP-001", "BK-001") == f"{prefix}/checksums.json"


def test_packages_of_different_backups_never_collide() -> None:
    first = repository.backup_prefix("APP-001", "BK-001")
    second = repository.backup_prefix("APP-001", "BK-002")
    assert first != second and not second.startswith(first + "/")
