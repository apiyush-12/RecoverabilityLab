"""JSON-lines logging with credential redaction for the research runner.

Every message passes through :func:`research.safety.sanitize` on its way
out, so a credential cannot reach a log file even if a caller forgets to
redact one.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

from research.safety import sanitize


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize(record.getMessage(), limit=2000),
        }
        context = getattr(record, "context", None)
        if isinstance(context, dict):
            payload["context"] = {
                key: sanitize(str(value), limit=500) for key, value in context.items()
            }
        if record.exc_info:
            payload["error"] = sanitize(self.formatException(record.exc_info), limit=2000)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for noisy in ("botocore", "boto3", "urllib3", "s3transfer", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
