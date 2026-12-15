"""Utilities shared by the control plane and the verification worker.

Phase 3 introduced a separate verification worker that must read Phase 2
backup packages. Rather than reimplement checksum and manifest handling (and
risk the two drifting apart), the dependency-light parts live here and both
services import them.

This package deliberately depends only on the standard library.
"""

__all__ = ["checksums", "manifest_schema"]
