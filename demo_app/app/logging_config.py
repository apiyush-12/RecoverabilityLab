"""Minimal structured (JSON line) logging shared by the demo application."""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

_SENSITIVE_HINTS = ("password", "secret", "access_key", "token", "credential")


class JsonLogFormatter(logging.Formatter):
    """Render log records as one JSON object per line.

    Any structured field whose name hints at a credential is redacted as a
    defence-in-depth measure; callers are still expected not to pass secrets.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra = getattr(record, "context", None)
        if isinstance(extra, dict):
            payload["context"] = {
                key: ("[REDACTED]" if any(h in key.lower() for h in _SENSITIVE_HINTS) else value)
                for key, value in extra.items()
            }
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for noisy in ("uvicorn.access", "botocore", "boto3", "urllib3", "s3transfer"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
