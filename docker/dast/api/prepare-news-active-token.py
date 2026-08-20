#!/usr/bin/env python3
"""Guard and hand one News-only active-scan token to ZAP through a private tmpfs."""

import hashlib
import json
import os
import re
import runpy
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CONSENT = "I_HAVE_FRESH_NEWS_ACTIVE_DAST_AUTHORIZATION"
CONTRACT = Path("/dast/reports/news-api-contract/eligible-openapi.json")
MANIFEST = CONTRACT.with_name("manifest.json")
PLAN = Path("/dast/zap/news-active-api-scan.template.yaml")
TOKEN = Path("/dast/token/access.token")
RECEIPT = Path("/dast/reports/news-active-consent-receipt.json")
TARGET = "http://api-gateway:8080"
PATH = "/api/v1/news/descuentos/procesados/resumen"
RULE_IDS = [6, 40018]
# Replaced only when this reviewed template intentionally changes.
APPROVED_PLAN_SHA256 = "8cd69c8b230740eb382d532270230d67fbc3463ee90b51e2e10b728b66af6600"
validator = runpy.run_path(str(Path(__file__).with_name("validate-keycloak-issuer.py")))


class Blocked(RuntimeError):
    pass


def required(name):
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise Blocked(f"Missing completed local value: {name}")
    return value


def lifecycle(name, run_id):
    path = TOKEN.parent / name
    path.write_text(run_id + "\n", encoding="ascii")
    path.chmod(0o600)
    return path


def matches(path, run_id):
    try:
        return path.read_text(encoding="ascii") == run_id + "\n"
    except OSError:
        return False


def clear(*, keep_claimed=False):
    names = ["access.token", "access.tmp", "eligible-contract.sha256", "active-plan.sha256", "runner.ready", "scanner.waiting", "scanner.consumed", "scanner.cancelled"]
    if not keep_claimed:
        names.append("access.claimed")
    for name in names:
        (TOKEN.parent / name).unlink(missing_ok=True)


def validate_contract():
    try:
        content = CONTRACT.read_bytes()
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        contract = json.loads(content)
    except (OSError, json.JSONDecodeError) as error:
        raise Blocked("A captured, hash-verified News contract is required.") from error
    expected = {PATH: {"get"}}
    actual = {path: set(item) for path, item in contract.get("paths", {}).items() if isinstance(item, dict)}
    if (hashlib.sha256(content).hexdigest() != manifest.get("eligible_contract_sha256")
            or contract.get("openapi") != "3.1.0" or contract.get("servers") != [{"url": TARGET}]
            or actual != expected or manifest.get("eligible_operations") != 1):
        raise Blocked("News contract integrity or GET-only one-operation scope validation failed.")
    return hashlib.sha256(content).hexdigest()


def validate_plan():
    try:
        content = PLAN.read_bytes()
    except OSError as error:
        raise Blocked("Reviewed News active-scan plan is unavailable.") from error
    digest = hashlib.sha256(content).hexdigest()
    if digest != APPROVED_PLAN_SHA256:
        raise Blocked("News active-scan plan differs from the reviewed immutable structure.")
    required_markers = ("http://api-gateway:8080", "/api/v1/news/descuentos/procesados/resumen", "delayInMs: 1000", "threadPerHost: 1", "defaultStrength: Low", "enabled: false # NEWS_ACTIVE_CONSENT_REQUIRED")
    if any(marker not in content.decode("utf-8", errors="replace") for marker in required_markers):
        raise Blocked("News active-scan plan omits a required guardrail.")
    return digest


def request_json(url, *, data=None):
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with urlopen(Request(url, data=data, headers=headers, method="POST" if data else "GET"), timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Blocked("Dedicated News token acquisition or verification failed without retaining response content.") from error
    if not isinstance(result, dict):
        raise Blocked("Dedicated News token endpoint returned malformed JSON.")
    return result


def acquire_and_verify():
    realm = required("KEYCLOAK_REALM")
    issuer = validator["expected_issuer"](realm)
    discovery = request_json(f"{issuer}/.well-known/openid-configuration")
    validator["validate_discovery"](discovery, issuer)
    jwks = request_json(discovery["jwks_uri"])
    response = request_json(discovery["token_endpoint"], data=urlencode({"grant_type": "password", "client_id": required("DAST_NEWS_CLIENT_ID"), "client_secret": required("DAST_NEWS_CLIENT_SECRET"), "username": required("DAST_NEWS_USERNAME"), "password": required("DAST_NEWS_PASSWORD")}).encode())
    token = response.get("access_token")
    if not isinstance(token, str):
        raise Blocked("Dedicated News token endpoint returned no access token.")
    validator["validate_access_token"](token, jwks, issuer, expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"])
    claims = validator["decode_json_segment"](token.split(".")[1], "access-token claims")
    if claims.get("realm_access", {}).get("roles") != ["CONSULTA"]:
        raise Blocked("Dedicated News active token does not have exactly CONSULTA.")
    return token


def main():
    if os.environ.get("DAST_NEWS_ACTIVE_CONSENT") != CONSENT:
        raise Blocked("News active scanning requires fresh specific consent; no token was requested.")
    run_id = os.environ.get("DAST_NEWS_ACTIVE_RUN_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", run_id):
        raise Blocked("News active scanning requires a valid run identifier.")
    contract_hash, plan_hash = validate_contract(), validate_plan()
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(json.dumps({"authorization": "local_operator_specific_news_active_consent_verified", "consent_sha256": hashlib.sha256(CONSENT.encode()).hexdigest(), "contract_sha256": contract_hash, "plan_sha256": plan_hash, "rule_ids": RULE_IDS, "scope_sha256": hashlib.sha256(json.dumps({"target": TARGET, "methods": ["GET"], "path": PATH}, sort_keys=True).encode()).hexdigest(), "target": TARGET, "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z")}, sort_keys=True) + "\n", encoding="utf-8")
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    clear(); lifecycle("runner.ready", run_id)
    waiting = TOKEN.parent / "scanner.waiting"
    for _ in range(60):
        if matches(waiting, run_id):
            (TOKEN.parent / "eligible-contract.sha256").write_text(contract_hash + "\n", encoding="ascii")
            (TOKEN.parent / "active-plan.sha256").write_text(plan_hash + "\n", encoding="ascii")
            token = acquire_and_verify()
            temporary = TOKEN.with_suffix(".tmp"); temporary.write_text(token, encoding="utf-8"); temporary.chmod(0o600); temporary.replace(TOKEN)
            for _ in range(60):
                if matches(TOKEN.parent / "scanner.consumed", run_id):
                    clear(); print(json.dumps({"news_active_contract_verified": True, "eligible_operations": 1, "token_consumed": True}, sort_keys=True)); return
                if matches(TOKEN.parent / "scanner.cancelled", run_id):
                    raise Blocked("Authorized News scanner cancelled before consuming the ephemeral token.")
                time.sleep(1)
            raise Blocked("Authorized News scanner did not consume the ephemeral token.")
        time.sleep(1)
    raise Blocked("Authorized News scanner did not prove readiness before token acquisition.")


if __name__ == "__main__":
    try:
        main()
    except (Blocked, validator["IssuerValidationError"]):
        clear()
        print(json.dumps({"news_active_token_runner": "blocked"}, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
