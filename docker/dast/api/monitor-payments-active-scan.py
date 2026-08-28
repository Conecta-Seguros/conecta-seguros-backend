#!/usr/bin/env python3
"""Stop Payments ZAP after three consecutive gateway 5xx responses."""
import json, os, re, sys, time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

CONSENT = "I_HAVE_FRESH_PAYMENTS_ACTIVE_DAST_AUTHORIZATION"
TARGET = "http://api-gateway:8080"

def main():
    run_id = os.environ.get("DAST_PAYMENTS_ACTIVE_RUN_ID", "")
    if os.environ.get("DAST_PAYMENTS_ACTIVE_CONSENT") != CONSENT or not re.fullmatch(r"[A-Za-z0-9-]+", run_id):
        print(json.dumps({"payments_active_monitor": "blocked"}), file=sys.stderr); return 64
    start = consecutive = 0
    while True:
        try:
            with urlopen("http://zap-payments-active:8080/JSON/core/view/messages/?" + urlencode({"baseurl": TARGET, "start": start, "count": 100}), timeout=3) as response:
                messages = json.loads(response.read().decode()).get("messages", [])
        except Exception:
            time.sleep(1); continue
        start += len(messages)
        for message in messages:
            try: status = int(message.get("responseHeader", "").split("\r\n", 1)[0].split()[1])
            except (IndexError, ValueError): continue
            consecutive = consecutive + 1 if 500 <= status <= 599 else 0
            if consecutive >= 3:
                Path(f"/dast/control/{run_id}.abort.reason").write_text("three consecutive gateway 5xx responses\n", encoding="utf-8")
                urlopen("http://zap-payments-active:8080/JSON/core/action/shutdown/", timeout=3).read()
                return 1
        time.sleep(1)

raise SystemExit(main())
