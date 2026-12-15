"""Ownership assertions and log sanitisation for the research runner.

Fault injection is, by construction, code whose job is to damage things. The
only thing standing between that and real data is a check that the target is
a research resource -- so those checks are made here, in one place, and
every destructive operation in the package calls one before acting.

The checks are positive rather than negative: a target must be *proved* to
be research-owned, not merely shown not to be on a blocklist. A blocklist
is wrong the first time someone adds a resource and forgets to list it.
"""
from __future__ import annotations

import re

from research.settings import collect_secrets, owned_resources

# A research bucket must look like one. Checked in addition to matching the
# configured name, so a misconfiguration that pointed the runner at the
# company bucket would still be refused.
RESEARCH_BUCKET_PATTERN = re.compile(r"^research[-_][A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
RESEARCH_DATABASE_PATTERN = re.compile(r"^research[a-z0-9_]{0,60}$")
RESEARCH_APPLICATION_PATTERN = re.compile(r"^research[-_][A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
# Object keys the runner may write or delete inside the research bucket.
RESEARCH_OBJECT_KEY = re.compile(r"^invoices/[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")

# Names that must never be touched whatever the configuration says. This is
# a backstop behind the positive checks above, not the primary defence.
NEVER_TOUCH = frozenset(
    {
        "company-invoices",
        "recoverability-backups",
        "invoicedb",
        "postgres",
        "control_plane",
    }
)


class OwnershipError(RuntimeError):
    """Raised when an operation targets something the runner does not own."""


def assert_research_bucket(bucket: str) -> str:
    """Confirm a bucket is the configured, research-shaped bucket."""
    expected = owned_resources().bucket
    if bucket in NEVER_TOUCH:
        raise OwnershipError(
            f"refusing to operate on '{bucket}': it is a protected production bucket"
        )
    if not RESEARCH_BUCKET_PATTERN.match(bucket):
        raise OwnershipError(
            f"refusing to operate on bucket '{bucket}': it is not named like a "
            "research bucket"
        )
    if bucket != expected:
        raise OwnershipError(
            f"refusing to operate on bucket '{bucket}': this runner owns only "
            f"'{expected}'"
        )
    return bucket


def assert_research_database(database: str) -> str:
    expected = owned_resources().database
    if database in NEVER_TOUCH:
        raise OwnershipError(
            f"refusing to operate on database '{database}': it is a protected "
            "production database"
        )
    if not RESEARCH_DATABASE_PATTERN.match(database):
        raise OwnershipError(
            f"refusing to operate on database '{database}': it is not named like a "
            "research database"
        )
    if database != expected:
        raise OwnershipError(
            f"refusing to operate on database '{database}': this runner owns only "
            f"'{expected}'"
        )
    return database


def assert_research_application(application_id: str) -> str:
    expected = owned_resources().application_id
    if not RESEARCH_APPLICATION_PATTERN.match(application_id):
        raise OwnershipError(
            f"refusing to act on application '{application_id}': it is not a "
            "research application registration"
        )
    if application_id != expected:
        raise OwnershipError(
            f"refusing to act on application '{application_id}': this runner owns "
            f"only '{expected}'"
        )
    return application_id


def assert_research_object_key(key: str) -> str:
    """Confirm an object key is inside the research invoice namespace."""
    if not RESEARCH_OBJECT_KEY.match(key):
        raise OwnershipError(
            f"refusing to write or delete object key '{key}': research objects live "
            "under 'invoices/' and may not contain path traversal"
        )
    return key


def sanitize(message: str, limit: int = 2000) -> str:
    """Remove configured secrets and URL credentials from a message."""
    cleaned = str(message)
    for secret in collect_secrets():
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"://[^:/@\s]+:[^@/\s]+@", "://[REDACTED]@", cleaned)
    cleaned = re.sub(
        r"(?i)\b(password|secret|token|access[_-]?key)\s*[=:]\s*\S+",
        r"\1=[REDACTED]",
        cleaned,
    )
    return cleaned[:limit]


__all__ = [
    "NEVER_TOUCH",
    "RESEARCH_APPLICATION_PATTERN",
    "RESEARCH_BUCKET_PATTERN",
    "RESEARCH_DATABASE_PATTERN",
    "RESEARCH_OBJECT_KEY",
    "OwnershipError",
    "assert_research_application",
    "assert_research_bucket",
    "assert_research_database",
    "assert_research_object_key",
    "sanitize",
]
