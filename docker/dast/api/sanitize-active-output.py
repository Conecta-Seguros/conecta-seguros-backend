#!/usr/bin/env python3
"""Remove likely secrets, HTTP material, and plausible PII from active-scan output.

This is defense in depth, not a claim of perfect redaction for arbitrary ZAP templates.
"""

import re
import sys
import os
import tempfile
from pathlib import Path


REDACTED = "[REDACTED]"
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
PATTERNS = (
    # Remove entire request/response blocks if a future template renders them.
    (re.compile(r"<(?:request|response)(?:header|body)[^>]*>.*?</(?:request|response)(?:header|body)>", re.IGNORECASE | re.DOTALL), REDACTED),
    (re.compile(r"(?im)^\s*(?:authorization|proxy-authorization)\s*:\s*.*$"), "Authorization: " + REDACTED),
    (re.compile(r"(?im)^\s*(?:x[-_]?api[-_]?key|api[-_]?key|cookie|set-cookie)\s*:\s*.*$"), "Sensitive HTTP header: " + REDACTED),
    (re.compile(r"(?i)\b(?:authorization|proxy-authorization)\s*(?:[:=]|&colon;)\s*(?:bearer\s+)?[^\s<\\\"]+"), "Authorization: " + REDACTED),
    (re.compile(r"(?i)\b(?:x[-_]?api[-_]?key|api[-_]?key|cookie|set-cookie)\s*(?:[:=]|&colon;)\s*[^\s<\\\"]+"), "Sensitive HTTP header: " + REDACTED),
    (re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]+=*"), "Bearer " + REDACTED),
    (re.compile(r"\beyJ[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\b"), REDACTED),
    (re.compile(r"(?i)([?&](?:access_?token|id_?token|refresh_?token|token|password|passwd|client_?secret|secret(?:[_-]?(?:key|token|value))?|x[-_]?api[-_]?key|api[-_]?key|cookie)=)[^&#\s<\\\"]+"), r"\1" + REDACTED),
    (re.compile(r"(?i)([\"'](?:access_?token|id_?token|refresh_?token|token|password|passwd|client_?secret|secret(?:[_-]?(?:key|token|value))?|x[-_]?api[-_]?key|api[-_]?key|cookie|authorization)[\"']\s*:\s*[\"'])[^\"']*"), r"\1" + REDACTED),
    (re.compile(r"(?i)(<(?:secret(?:[-_]?(?:key|token|value))?|x[-_]?api[-_]?key|api[-_]?key|cookie)[^>]*>)[^<]*"), r"\1" + REDACTED),
    (re.compile(r"(?i)\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b"), REDACTED),
    # Deliberately broad: output does not need numeric identifiers or phone numbers.
    (re.compile(r"(?<![\w.-])(?:\+?\d[\d .()/-]{6,}\d)(?![\w.-])"), REDACTED),
)


def sanitize(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def sanitize_file(path: Path) -> None:
    try:
        payload = path.read_bytes()
    except OSError as error:
        raise SystemExit(f"Expected active-scan output is missing or unreadable: {path.name}") from error
    if len(payload) > MAX_OUTPUT_BYTES:
        raise SystemExit(f"Refusing to sanitize {path.name}: each output is limited to {MAX_OUTPUT_BYTES} bytes.")
    sanitized = sanitize(payload.decode("utf-8", errors="replace")).encode("utf-8")
    if len(sanitized) > MAX_OUTPUT_BYTES:
        raise SystemExit(f"Refusing to write {path.name}: sanitized output exceeds {MAX_OUTPUT_BYTES} bytes.")
    temporary_name = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        with os.fdopen(descriptor, "wb") as temporary:
            temporary.write(sanitized)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)


def main() -> int:
    lifecycle = Path("/dast/reports/active-api-lifecycle.json")
    try:
        lifecycle_state = lifecycle.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemExit("Active-scan lifecycle receipt is missing or unreadable.") from error
    if lifecycle_state == '{"scan":"not_started"}\n':
        return 0
    if lifecycle_state != '{"scan":"started"}\n':
        raise SystemExit("Active-scan lifecycle receipt is invalid.")
    for name in sys.argv[1:]:
        path = Path(name)
        sanitize_file(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
