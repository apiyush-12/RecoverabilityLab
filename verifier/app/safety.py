"""Secret scrubbing and safe resource naming.

Two rules this module exists to enforce:

1. Nothing that leaves this process — a log line, an API field, a stored
   check detail — may contain a credential.
2. No value derived from a backup, a manifest or an API request is ever
   interpolated into SQL or an object-storage path. Identifiers are
   *generated* here and validated against a strict pattern.
"""
from __future__ import annotations

import re
import secrets

from app.config import collect_secrets

MAX_DETAIL_CHARS = 2000

# Strips user:password out of any URL that reaches a log line.
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@]+@")
# Catches PGPASSWORD=... and similar if one ever reached a message.
_ENV_SECRET = re.compile(
    r"(?i)\b(password|passwd|pgpassword|secret|secret_key|access_key|token)\b\s*[=:]\s*\S+"
)

# A generated recovery database name: rlab_recovery_<32 lowercase hex>.
RECOVERY_DB_PATTERN = re.compile(r"^rlab_recovery_[0-9a-f]{32}$")
# A generated recovery bucket: rlab-recovery-<32 lowercase hex> (47 chars,
# lowercase and DNS-safe, so S3-compatible stores accept it).
RECOVERY_BUCKET_PATTERN = re.compile(r"^rlab-recovery-[0-9a-f]{32}$")


def sanitize(text: object, *, limit: int = MAX_DETAIL_CHARS) -> str:
    """Make arbitrary text safe to log, store and return."""
    value = "" if text is None else str(text)
    for secret in collect_secrets():
        if secret:
            value = value.replace(secret, "***")
    value = _URL_CREDENTIALS.sub(r"\g<scheme>***:***@", value)
    value = _ENV_SECRET.sub(lambda m: f"{m.group(1)}=***", value)
    value = value.replace("\x00", "")
    if len(value) > limit:
        value = value[:limit] + f"... (truncated, {len(value)} chars)"
    return value.strip()


def new_resource_token() -> str:
    """A fresh 32-hex-character token identifying one run's resources."""
    return secrets.token_hex(16)


def recovery_database_name(token: str) -> str:
    """Generated database name for a run.

    The token is generated, never supplied, so the result cannot carry an
    injected identifier. The pattern is asserted anyway, because this value
    is the one thing that must be interpolated into ``CREATE DATABASE`` --
    PostgreSQL does not accept a bind parameter there.
    """
    name = f"rlab_recovery_{token}"
    assert_safe_database_name(name)
    return name


def recovery_bucket_name(token: str) -> str:
    """Generated object-storage bucket for one run.

    A dedicated bucket rather than a prefix inside a shared one, for two
    reasons. The restored application can then use the *original* object
    keys, so level 4 and level 5 exercise exactly the production lookup path
    instead of a rewritten one. And cleanup becomes "delete this bucket",
    which cannot reach another run's data however the deletion is written.
    """
    name = f"rlab-recovery-{token}"
    assert_safe_recovery_bucket(name)
    return name


def assert_safe_database_name(name: str) -> None:
    if not RECOVERY_DB_PATTERN.match(name or ""):
        raise ValueError("refusing to use a database name this service did not generate")


def assert_safe_recovery_bucket(name: str) -> None:
    """Guard every storage write and every deletion.

    Nothing in this service may act on a bucket whose name it did not
    generate, so a production bucket name -- however it arrived -- is
    rejected before any request is made.
    """
    if not RECOVERY_BUCKET_PATTERN.match(name or ""):
        raise ValueError("refusing to use a storage bucket this service did not generate")


def quote_identifier(name: str) -> str:
    """Double-quote an identifier for use in DDL.

    Only ever called on generated names that have already passed
    :func:`assert_safe_database_name`, so this is defence in depth rather
    than the primary control.
    """
    if '"' in name or "\x00" in name:
        raise ValueError("invalid identifier")
    return '"' + name + '"'
