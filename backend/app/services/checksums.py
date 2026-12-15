"""Streaming SHA-256 helpers.

The implementation lives in :mod:`rlab_shared.checksums` so the Phase 3
verification worker computes digests exactly the way the Phase 2 backup
engine did. This module keeps the import path the rest of the control plane
already uses.
"""
from __future__ import annotations

from rlab_shared.checksums import (
    DEFAULT_CHUNK_BYTES,
    digests_match,
    sha256_of_bytes,
    sha256_of_chunks,
    sha256_of_file,
    sha256_of_stream,
)

__all__ = [
    "DEFAULT_CHUNK_BYTES",
    "digests_match",
    "sha256_of_bytes",
    "sha256_of_chunks",
    "sha256_of_file",
    "sha256_of_stream",
]
