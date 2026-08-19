#!/usr/bin/env python3
"""Stop the isolated ZAP process after three consecutive gateway 5xx responses."""

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


CONSENT_VALUE = "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION"
ZAP_API = "http://zap-active:8080"
TARGET = "http://api-gateway:8080"
MAX_CONSECUTIVE_5XX = 3


def request(path: str) -> dict:
    with urlopen(f"{ZAP_API}{path}", timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    if os.environ.get("DAST_ACTIVE_CONSENT") != CONSENT_VALUE:
        print(json.dumps({"active_monitor": "blocked", "reason": "missing specific active-scan consent"}), file=sys.stderr)
        return 64
    run_id = os.environ.get("DAST_ACTIVE_RUN_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", run_id):
        print(json.dumps({"active_monitor": "blocked", "reason": "missing valid active-scan run identifier"}), file=sys.stderr)
        return 65
    abort_reason = Path(f"/dast/control/{run_id}.abort.reason")
    start = 0
    consecutive_5xx = 0
    while True:
        try:
            messages = request("/JSON/core/view/messages/?" + urlencode({"baseurl": TARGET, "start": start, "count": 100})).get("messages", [])
        except Exception:
            time.sleep(1)
            continue
        start += len(messages)
        for message in messages:
            response_header = message.get("responseHeader", "")
            status_line = response_header.split("\r\n", 1)[0]
            try:
                status = int(status_line.split()[1])
            except (IndexError, ValueError):
                continue
            consecutive_5xx = consecutive_5xx + 1 if 500 <= status <= 599 else 0
            if consecutive_5xx >= MAX_CONSECUTIVE_5XX:
                abort_reason.write_text("three consecutive gateway 5xx responses\n", encoding="utf-8")
                request("/JSON/core/action/shutdown/")
                print(json.dumps({"active_monitor": "stopped", "reason": "three consecutive gateway 5xx responses"}, sort_keys=True))
                return 1
        time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
