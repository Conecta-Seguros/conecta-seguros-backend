#!/usr/bin/env python3
"""Guard and hand one Payments-only active-scan token to ZAP through a private tmpfs."""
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

CONSENT = "I_HAVE_FRESH_PAYMENTS_ACTIVE_DAST_AUTHORIZATION"
CONTRACT = Path("/dast/reports/payments-api-contract/eligible-openapi.json")
MANIFEST = CONTRACT.with_name("manifest.json")
PLAN = Path("/dast/zap/payments-active-api-scan.template.yaml")
TOKEN = Path("/dast/token/access.token")
RECEIPT = Path("/dast/reports/payments-active-consent-receipt.json")
TARGET = "http://api-gateway:8080"
PATH = "/api/v1/payments/pagos/search"
QUERY = {"page": "0", "size": "10", "sortBy": "fechaPago", "sortDirection": "DESC", "activo": "true"}
RULE_IDS = [6, 40018]
APPROVED_PLAN_SHA256 = "055c07c55fedd3a9d6baf783e6817de2341b1381ffce13ecd3536996d1283fbd"
validator = runpy.run_path(str(Path(__file__).with_name("validate-keycloak-issuer.py")))

class Blocked(RuntimeError): pass

def clear():
    for name in ("access.token", "access.tmp", "access.claimed", "eligible-contract.sha256", "active-plan.sha256", "runner.ready", "scanner.waiting", "scanner.consumed", "scanner.cancelled"):
        (TOKEN.parent / name).unlink(missing_ok=True)

def marker(name, run_id):
    path = TOKEN.parent / name
    path.write_text(run_id + "\n", encoding="ascii")
    path.chmod(0o600)
    return path

def matches(path, run_id):
    try: return path.read_text(encoding="ascii") == run_id + "\n"
    except OSError: return False

def validate_contract():
    try:
        content, manifest = CONTRACT.read_bytes(), json.loads(MANIFEST.read_text(encoding="utf-8"))
        contract = json.loads(content)
    except (OSError, json.JSONDecodeError) as error: raise Blocked("A captured, hash-verified Payments contract is required.") from error
    operations = [(path, method.lower(), operation) for path, item in contract.get("paths", {}).items() if isinstance(item, dict) for method, operation in item.items() if isinstance(operation, dict)]
    parameters = {parameter.get("name"): parameter for parameter in operations[0][2].get("parameters", [])} if len(operations) == 1 else {}
    constants = {name: (str(value).lower() if isinstance(value := parameters.get(name, {}).get("schema", {}).get("const"), bool) else str(value)) for name in QUERY}
    if (hashlib.sha256(content).hexdigest() != manifest.get("eligible_contract_sha256") or manifest.get("eligible_operations") != 1 or manifest.get("method") != "GET" or manifest.get("url") != TARGET + PATH + "?page=0&size=10&sortBy=fechaPago&sortDirection=DESC&activo=true" or contract.get("openapi") != "3.1.0" or contract.get("servers") != [{"url": TARGET}] or len(operations) != 1 or operations[0][0:2] != (PATH, "get") or set(parameters) != set(QUERY) or constants != QUERY):
        raise Blocked("Payments contract integrity or exact GET scope validation failed.")
    return hashlib.sha256(content).hexdigest()

def validate_plan():
    try: content = PLAN.read_bytes()
    except OSError as error: raise Blocked("Reviewed Payments active-scan plan is unavailable.") from error
    digest = hashlib.sha256(content).hexdigest()
    if digest != APPROVED_PLAN_SHA256: raise Blocked("Payments active-scan plan differs from the reviewed immutable structure.")
    markers = (TARGET, PATH, "delayInMs: 1000", "threadPerHost: 1", "defaultStrength: Low", "maxAlertsPerRule: 3", "enabled: false # PAYMENTS_ACTIVE_CONSENT_REQUIRED")
    if any(value not in content.decode("utf-8", errors="replace") for value in markers): raise Blocked("Payments active-scan plan omits a required guardrail.")
    return digest

def required(name):
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"): raise Blocked(f"Missing completed local value: {name}")
    return value

def request_json(url, *, data=None):
    headers = {"Accept": "application/json"}
    if data is not None: headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with urlopen(Request(url, data=data, headers=headers, method="POST" if data else "GET"), timeout=10) as response: result = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as error: raise Blocked("Dedicated Payments token acquisition or verification failed.") from error
    if not isinstance(result, dict): raise Blocked("Dedicated Payments token endpoint returned malformed JSON.")
    return result

def acquire_and_verify():
    issuer = validator["expected_issuer"](required("KEYCLOAK_REALM"))
    discovery = request_json(issuer + "/.well-known/openid-configuration")
    validator["validate_discovery"](discovery, issuer)
    response = request_json(discovery["token_endpoint"], data=urlencode({"grant_type": "password", "client_id": required("DAST_PAYMENTS_CLIENT_ID"), "client_secret": required("DAST_PAYMENTS_CLIENT_SECRET"), "username": required("DAST_PAYMENTS_USERNAME"), "password": required("DAST_PAYMENTS_PASSWORD")}).encode())
    token = response.get("access_token")
    if not isinstance(token, str): raise Blocked("Dedicated Payments token endpoint returned no access token.")
    validator["validate_access_token"](token, request_json(discovery["jwks_uri"]), issuer, expected_audiences=validator["PAYMENTS_REQUIRED_AUDIENCES"])
    claims = validator["decode_json_segment"](token.split(".")[1], "access-token claims")
    if claims.get("realm_access", {}).get("roles") != ["PAGOS_CONSULTA"]: raise Blocked("Dedicated Payments active token does not have exactly PAGOS_CONSULTA.")
    return token

def main():
    if os.environ.get("DAST_PAYMENTS_ACTIVE_CONSENT") != CONSENT: raise Blocked("Payments active scanning requires fresh specific consent; no token was requested.")
    run_id = os.environ.get("DAST_PAYMENTS_ACTIVE_RUN_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", run_id): raise Blocked("Payments active scanning requires a valid run identifier.")
    contract_hash, plan_hash = validate_contract(), validate_plan()
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(json.dumps({"authorization": "local_operator_specific_payments_active_consent_verified", "consent_sha256": hashlib.sha256(CONSENT.encode()).hexdigest(), "contract_sha256": contract_hash, "plan_sha256": plan_hash, "rule_ids": RULE_IDS, "scope_sha256": hashlib.sha256(json.dumps({"target": TARGET, "methods": ["GET"], "path": PATH, "query": QUERY}, sort_keys=True).encode()).hexdigest(), "target": TARGET, "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z")}, sort_keys=True) + "\n", encoding="utf-8")
    TOKEN.parent.mkdir(parents=True, exist_ok=True); clear(); marker("runner.ready", run_id)
    for _ in range(60):
        if matches(TOKEN.parent / "scanner.waiting", run_id):
            (TOKEN.parent / "eligible-contract.sha256").write_text(contract_hash + "\n", encoding="ascii")
            (TOKEN.parent / "active-plan.sha256").write_text(plan_hash + "\n", encoding="ascii")
            temporary = TOKEN.with_suffix(".tmp"); temporary.write_text(acquire_and_verify(), encoding="utf-8"); temporary.chmod(0o600); temporary.replace(TOKEN)
            for _ in range(60):
                if matches(TOKEN.parent / "scanner.consumed", run_id): clear(); print(json.dumps({"payments_active_contract_verified": True, "eligible_operations": 1, "token_consumed": True}, sort_keys=True)); return
                if matches(TOKEN.parent / "scanner.cancelled", run_id): raise Blocked("Authorized Payments scanner cancelled before consuming the ephemeral token.")
                time.sleep(1)
            raise Blocked("Authorized Payments scanner did not consume the ephemeral token.")
        time.sleep(1)
    raise Blocked("Authorized Payments scanner did not prove readiness before token acquisition.")

if __name__ == "__main__":
    try: main()
    except (Blocked, validator["IssuerValidationError"]):
        clear(); print(json.dumps({"payments_active_token_runner": "blocked"}, sort_keys=True), file=sys.stderr); raise SystemExit(1)
