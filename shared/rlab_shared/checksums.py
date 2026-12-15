"""Streaming SHA-256 helpers.

Checksums are always computed from the actual bytes that were transferred.
S3 ETags are never used as a substitute: for multipart uploads an ETag is not
a content hash at all, and even for single-part uploads it is an MD5.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO, Iterable

DEFAULT_CHUNK_BYTES = 1024 * 1024


def sha256_of_stream(stream: BinaryIO, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> tuple[str, int]:
    """Return ``(hex_digest, byte_count)`` for a binary stream.

    Reads in bounded chunks so arbitrarily large objects never have to be
    held in memory.
    """
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = stream.read(chunk_bytes)
        if not chunk:
            break
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def sha256_of_chunks(chunks: Iterable[bytes]) -> tuple[str, int]:
    """Return ``(hex_digest, byte_count)`` for an iterable of byte chunks.

    The streaming counterpart for sources that yield chunks rather than
    offering ``read()`` -- an S3 body paginated by the caller, for example.
    Keeping it here rather than re-implementing hashing at each call site is
    what guarantees the verifier and the backup engine agree on what a
    digest means.
    """
    digest = hashlib.sha256()
    total = 0
    for chunk in chunks:
        if not chunk:
            continue
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def sha256_of_file(path: str | Path, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> tuple[str, int]:
    """Return ``(hex_digest, byte_count)`` for a file on disk."""
    with open(path, "rb") as handle:
        return sha256_of_stream(handle, chunk_bytes)


def sha256_of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digests_match(expected: str | None, actual: str | None) -> bool:
    """Case-insensitive comparison that treats a missing digest as a mismatch."""
    if not expected or not actual:
        return False
    return expected.strip().lower() == actual.strip().lower()
