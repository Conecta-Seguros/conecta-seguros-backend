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
MAX_ARTIFACT_BYTES = 10 * 1024 * 1024
MAX_CAPTURE_BYTES = 5 * MAX_ARTIFACT_BYTES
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


def sanitized_bytes(path: Path) -> bytes:
    try:
        payload = path.read_bytes()
    except OSError as error:
        raise SystemExit(f"Expected active-scan output is missing or unreadable: {path.name}") from error
    if len(payload) >= MAX_ARTIFACT_BYTES:
        raise SystemExit(f"Refusing to sanitize {path.name}: each artifact must be smaller than {MAX_ARTIFACT_BYTES} bytes.")
    sanitized = sanitize(payload.decode("utf-8", errors="replace")).encode("utf-8")
    if len(sanitized) >= MAX_ARTIFACT_BYTES:
        raise SystemExit(f"Refusing to write {path.name}: sanitized output reaches the {MAX_ARTIFACT_BYTES}-byte artifact limit.")
    return sanitized


def write_sanitized(path: Path, sanitized: bytes) -> None:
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


def sanitize_file(path: Path) -> None:
    write_sanitized(path, sanitized_bytes(path))


def publish_sanitized(source: Path, destination: Path) -> None:
    write_sanitized(destination, sanitized_bytes(source))


ARTIFACTS = (
    ("zap-stdout.log", "active-api-zap-stdout.log", True),
    ("zap-stderr.log", "active-api-zap-stderr.log", True),
    ("zap.log", "active-api-zap.log", True),
    ("zap-capture-errors.log", "active-api-zap-capture-errors.log", False),
    ("active-api-report.html", "active-api-report.html", False),
)

NEWS_ARTIFACTS = tuple(
    (
        "news-active-api-report.html" if source == "active-api-report.html" else source,
        "news-" + destination,
        required,
    )
    for source, destination, required in ARTIFACTS
)

PAYMENTS_ARTIFACTS = tuple(
    (
        "payments-active-api-report.html" if source == "active-api-report.html" else source,
        "payments-" + destination,
        required,
    )
    for source, destination, required in ARTIFACTS
)


def publish_existing_artifacts(
    raw_directory: Path,
    report_directory: Path,
    artifacts: tuple[tuple[str, str, bool], ...] = ARTIFACTS,
) -> list[str]:
    existing: list[tuple[Path, Path]] = []
    errors: list[str] = []
    for source_name, destination_name, required in artifacts:
        source = raw_directory / source_name
        if not source.exists():
            if required:
                errors.append(f"missing required artifact: {source_name}")
            continue
        if not source.is_file():
            errors.append(f"unreadable artifact: {source_name}")
            continue
        try:
            size = source.stat().st_size
        except OSError:
            errors.append(f"unreadable artifact: {source_name}")
            continue
        if size >= MAX_ARTIFACT_BYTES:
            errors.append(f"artifact reached the {MAX_ARTIFACT_BYTES}-byte limit: {source_name}")
            continue
        existing.append((source, report_directory / destination_name))
    if sum(source.stat().st_size for source, _ in existing) >= MAX_CAPTURE_BYTES:
        errors.append(f"aggregate capture reached the {MAX_CAPTURE_BYTES}-byte limit")
        return errors
    for source, destination in existing:
        try:
            publish_sanitized(source, destination)
        except (OSError, SystemExit) as error:
            errors.append(f"could not publish {source.name}: {error}")
    return errors


def main() -> int:
    pipeline = sys.argv[3] if len(sys.argv) == 4 else "general"
    if pipeline not in {"general", "news", "payments"}:
        raise SystemExit("Expected a known active-scan pipeline.")
    lifecycle_names = {"general": "active-api-lifecycle.json", "news": "news-active-api-lifecycle.json", "payments": "payments-active-api-lifecycle.json"}
    lifecycle = Path("/dast/reports/" + lifecycle_names[pipeline])
    try:
        lifecycle_state = lifecycle.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemExit("Active-scan lifecycle receipt is missing or unreadable.") from error
    if lifecycle_state == '{"scan":"not_started"}\n':
        return 0
    if lifecycle_state != '{"scan":"started"}\n':
        raise SystemExit("Active-scan lifecycle receipt is invalid.")
    if len(sys.argv) != (3 if pipeline == "general" else 4):
        raise SystemExit("Expected RAM-only source and persistent report directories.")
    raw_directory = Path(sys.argv[1])
    report_directory = Path(sys.argv[2])
    artifacts = {"general": ARTIFACTS, "news": NEWS_ARTIFACTS, "payments": PAYMENTS_ARTIFACTS}[pipeline]
    errors = publish_existing_artifacts(raw_directory, report_directory, artifacts)
    if errors:
        raise SystemExit("Active-scan diagnostic capture incomplete: " + "; ".join(errors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
