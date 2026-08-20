#!/usr/bin/env python3
"""Offline behavioral regression test for active DAST token-runner readiness."""

import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "run-active-api-scan.sh"
PREPARER = ROOT / "api" / "prepare-active-token.py"


def jwt() -> str:
    payload = base64.urlsafe_b64encode(json.dumps({
        "aud": ["clients-service"],
        "realm_access": {"roles": ["DAST_READONLY"]},
    }).encode("utf-8")).decode("ascii").rstrip("=")
    return f"header.{payload}.signature"


def wait_for(predicate, *, timeout: float, message: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(message)


with tempfile.TemporaryDirectory() as directory:
    temporary_root = Path(directory)
    token_directory = temporary_root / "token"
    token_directory.mkdir()
    (token_directory / "eligible-openapi.json").write_text("{}", encoding="utf-8")
    (token_directory / "manifest.json").write_text("{}", encoding="utf-8")
    state = temporary_root / "state.log"
    ticks = temporary_root / "ticks"
    producer = temporary_root / "producer.py"
    producer.write_text(
        f'''import importlib.util
import os
import time
from pathlib import Path

real_sleep = time.sleep

spec = importlib.util.spec_from_file_location("prepare_active_token", {str(PREPARER)!r})
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)

token_directory = Path(os.environ["TEST_TOKEN_DIRECTORY"])
state = Path(os.environ["TEST_STATE"])
ticks = Path(os.environ["TEST_TICKS"])
module.TOKEN_PATH = token_directory / "access.token"
module.RUNNER_READY_PATH = token_directory / "runner.ready"
module.SCANNER_WAITING_PATH = token_directory / "scanner.waiting"
module.SCANNER_CONSUMED_PATH = token_directory / "scanner.consumed"
module.SCANNER_CANCELLED_PATH = token_directory / "scanner.cancelled"
module.CONTRACT_DIRECTORY = token_directory
module.validate_contract = lambda contract, manifest: None
module.verified_source_hashes = lambda manifest: {{}}
module.validated_plan = lambda: ("a" * 64, "b" * 64)
module.write_receipt = lambda *args: None
def obtain_token():
    state.write_text(state.read_text() + "token-obtained\\n" if state.exists() else "token-obtained\\n")
    return os.environ["TEST_JWT"]

module.obtain_token = obtain_token

def accelerated_sleep(seconds):
    count = int(ticks.read_text() if ticks.exists() else "0") + 1
    ticks.write_text(str(count))
    real_sleep(0.005)

module.time.sleep = accelerated_sleep
raise SystemExit(module.main())
''',
        encoding="utf-8",
    )
    fake_bin = temporary_root / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        '''#!/bin/sh
set -eu

case "$*" in
  *"up -d --no-deps dast-active-token-runner"*)
    python3 "$TEST_PRODUCER" &
    printf '%s\\n' "$!" > "$TEST_PRODUCER_PID"
    ;;
  *"exec -T dast-active-token-runner /bin/sh -c [ -f /dast/token/runner.ready ]"*)
    [ -f "$TEST_TOKEN_DIRECTORY/runner.ready" ]
    ;;
  *"up -d zap-active dast-active-monitor"*)
    printf '%s\\n' "foreign-run" > "$TEST_TOKEN_DIRECTORY/scanner.waiting"
    printf '%s\\n' "foreign-marker" >> "$TEST_STATE"
    deadline=$(( $(date +%s) + 5 ))
    while [ "$(cat "$TEST_TICKS" 2>/dev/null || printf 0)" -le 60 ]; do
      [ "$(date +%s)" -lt "$deadline" ] || exit 91
      sleep 0.01
    done
    [ ! -e "$TEST_TOKEN_DIRECTORY/access.token" ] || exit 92
    printf '%s\\n' "$DAST_ACTIVE_RUN_ID" > "$TEST_TOKEN_DIRECTORY/scanner.waiting"
    printf '%s\\n' "exact-marker" >> "$TEST_STATE"
    while [ ! -s "$TEST_TOKEN_DIRECTORY/access.token" ]; do
      [ "$(date +%s)" -lt "$deadline" ] || exit 93
      sleep 0.01
    done
    ;;
  *"wait zap-active"*) exit 0 ;;
  *"dast-active-report-sanitizer"*) exit 0 ;;
  *"rm -sf dast-active-token-runner"*)
    kill -TERM "$(cat "$TEST_PRODUCER_PID")" 2>/dev/null || true
    printf '%s\\n' "runner-terminated" >> "$TEST_STATE"
    ;;
  *" -c rm -f /dast/token/access.token"*)
    rm -f "$TEST_TOKEN_DIRECTORY"/access.token "$TEST_TOKEN_DIRECTORY"/access.tmp \\
      "$TEST_TOKEN_DIRECTORY"/access.claimed "$TEST_TOKEN_DIRECTORY"/eligible-contract.sha256 \\
      "$TEST_TOKEN_DIRECTORY"/active-plan.sha256 "$TEST_TOKEN_DIRECTORY"/runner.ready \\
      "$TEST_TOKEN_DIRECTORY"/scanner.waiting "$TEST_TOKEN_DIRECTORY"/scanner.consumed \\
      "$TEST_TOKEN_DIRECTORY"/scanner.cancelled
    printf '%s\\n' "artifacts-removed" >> "$TEST_STATE"
    ;;
esac
''',
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "DAST_ACTIVE_CONSENT": "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION",
        "DAST_API_REALM_ROLE": "DAST_READONLY",
        "DAST_ACTIVE_RUN_ID": "",  # The wrapper must generate and export its own run ID.
        "TEST_JWT": jwt(),
        "TEST_PRODUCER": str(producer),
        "TEST_PRODUCER_PID": str(temporary_root / "producer.pid"),
        "TEST_STATE": str(state),
        "TEST_TICKS": str(ticks),
        "TEST_TOKEN_DIRECTORY": str(token_directory),
    }
    environment.pop("DAST_ACTIVE_RUN_ID")
    completed = subprocess.run([str(RUNNER)], env=environment, capture_output=True, text=True, timeout=10)
    assert completed.returncode == 0, completed.stderr
    assert int(ticks.read_text()) > 60, (ticks.read_text(), state.read_text() if state.exists() else "")
    events = state.read_text(encoding="utf-8").splitlines()
    assert events == ["foreign-marker", "exact-marker", "token-obtained", "runner-terminated", "artifacts-removed"], events
    producer_pid = int((temporary_root / "producer.pid").read_text())
    wait_for(
        lambda: subprocess.run(["/bin/sh", "-c", f"! kill -0 {producer_pid} 2>/dev/null"]).returncode == 0,
        timeout=2,
        message="wrapper cleanup did not terminate the waiting token runner",
    )
    token_flow_artifacts = (
        "access.token", "access.tmp", "access.claimed", "eligible-contract.sha256", "active-plan.sha256",
        "runner.ready", "scanner.waiting", "scanner.consumed", "scanner.cancelled",
    )
    assert not any((token_directory / artifact).exists() for artifact in token_flow_artifacts)

print("active DAST token readiness race: OK")
