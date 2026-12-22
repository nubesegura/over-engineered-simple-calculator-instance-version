"""Structured JSON logging with redaction (standard library only).

`LOG_LEVEL` applies to the application loggers (`calculator_core.*`); third-party loggers
that could print request or credential detail are capped at WARNING. Only the fields in
`FIELDS` are ever written, so a header, a token or a claim passed by mistake is dropped.
A logged exception is written as its types and frames, never its text, which may echo
request data.
"""

import json
import logging
import re
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

APP_LOGGER = "calculator_core"
THIRD_PARTY_LOGGERS = ("botocore", "boto3", "urllib3")
FIELDS = (
    "request_id",
    "method",
    "path",
    "status",
    "code",
    "reason",
    "body",
    "query",
    "error_type",
    "frames",
    "outcome",
    "correlation_id",
)
REDACTED = "[REDACTED]"
_FIELD_LIMITS = {"method": 16, "path": 200}  # client-chosen values
_MAX_EXCEPTIONS = 10
_MAX_FRAMES = 30

_KEYWORD = r"(?:password|passwd|pwd|token|secret|bearer|authorization)"
_PATTERNS = (
    # "Authorization: Bearer abc", "password=abc", "token: abc"
    re.compile(rf"(?i)({_KEYWORD}\w*[\"']?\s*[=:]\s*[\"']?(?:bearer\s+)?)[^\s,;\"'}}]+"),
    # a bare "Bearer abc"
    re.compile(r"(?i)(\bbearer\s+)[^\s,;\"'}]+"),
    # a JSON web token
    re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"),
    # an AWS access key id
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
)
_GROUP_PATTERNS = _PATTERNS[:2]


def redact(text: str) -> str:
    """Replace credential-looking text with a marker."""
    for pattern in _GROUP_PATTERNS:
        text = pattern.sub(lambda match: f"{match.group(1)}{REDACTED}", text)
    for pattern in _PATTERNS[2:]:
        text = pattern.sub(REDACTED, text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for field in FIELDS:
            if hasattr(record, field):
                value = _clean(getattr(record, field))
                if field in _FIELD_LIMITS and isinstance(value, str):
                    value = value[: _FIELD_LIMITS[field]]
                entry[field] = value
        if record.exc_info and record.exc_info[1] is not None:
            entry["exception"] = _describe(record.exc_info[1])
        return json.dumps(entry, ensure_ascii=True)


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _describe(error: BaseException) -> list[dict[str, Any]]:
    """The error, then its causes and grouped errors: type and innermost frames of each."""
    described: list[dict[str, Any]] = []
    pending = [error]
    seen: set[int] = set()
    while pending and len(described) < _MAX_EXCEPTIONS:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        frames = traceback.extract_tb(current.__traceback__)[-_MAX_FRAMES:]
        described.append(
            {
                "type": type(current).__name__,
                "frames": [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames],
            }
        )
        cause = current.__cause__
        if cause is None and not current.__suppress_context__:
            cause = current.__context__
        if cause is not None:
            pending.append(cause)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    if pending:
        described.append({"type": "...truncated", "frames": []})
    return described


def configure_logging(level: str, stream: TextIO | None = None) -> logging.Handler:
    """Send JSON lines to `stream` (stdout by default). Returns the installed handler."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]:
        root.removeHandler(existing)
    root.addHandler(handler)
    logging.getLogger(APP_LOGGER).setLevel(level)
    for name in THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return handler
