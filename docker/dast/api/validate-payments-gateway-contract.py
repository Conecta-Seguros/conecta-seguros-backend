#!/usr/bin/env python3
"""Fail closed on the exact denied then authorized Payments gateway proof at 1 RPS."""
import hashlib, json, os, runpy, sys, time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CONSENT = "I_HAVE_FRESH_PAYMENTS_READONLY_DAST_AUTHORIZATION"
TARGET = "http://api-gateway:8080"
PATH = "/api/v1/payments/pagos/search"
QUERY = {"page": "0", "size": "10", "sortBy": "fechaPago", "sortDirection": "DESC", "activo": "true"}
URL = TARGET + PATH + "?" + urlencode(QUERY)
DIRECTORY = Path("/dast/reports/payments-api-contract")
validator = runpy.run_path(str(Path(__file__).with_name("validate-keycloak-issuer.py")))
last = None
def request(url, data=None, token=None):
    global last
    if last is not None: time.sleep(max(0, 1 - (time.monotonic() - last)))
    last = time.monotonic(); headers = {"Accept":"application/json"}
    if data: headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token: headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(url, data=data, headers=headers, method="POST" if data else "GET"), timeout=10) as response: return response.status, json.loads(response.read().decode())
    except HTTPError as error: return error.code, {}
def required(name):
    value=os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"): raise RuntimeError("missing " + name)
    return value
def keycloak_json(url):
    status, payload = request(url)
    if status != 200 or not isinstance(payload, dict): raise RuntimeError("Keycloak discovery or JWK retrieval failed")
    return payload
def token(prefix):
    realm=required("KEYCLOAK_REALM")
    issuer = validator["expected_issuer"](realm)
    status,payload=request(issuer+"/protocol/openid-connect/token", urlencode({"grant_type":"password","client_id":required(prefix+"CLIENT_ID"),"client_secret":required(prefix+"CLIENT_SECRET"),"username":required(prefix+"USERNAME"),"password":required(prefix+"PASSWORD")}).encode())
    if status != 200 or not isinstance(payload.get("access_token"), str): raise RuntimeError("token acquisition failed")
    # The direct token response is never trusted by decoding alone: validate the canonical
    # issuer, signature, immutable audience, and one exact realm role before gateway use.
    discovery = keycloak_json(issuer + "/.well-known/openid-configuration")
    validator["validate_discovery"](discovery, issuer)
    validator["validate_access_token"](payload["access_token"], keycloak_json(discovery["jwks_uri"]), issuer, expected_audiences=validator["PAYMENTS_REQUIRED_AUDIENCES"])
    claims = validator["decode_json_segment"](payload["access_token"].split(".")[1], "access-token claims")
    expected_role = "PAGOS_CONSULTA" if prefix == "DAST_PAYMENTS_" else "CONSULTANT"
    if claims.get("realm_access", {}).get("roles") != [expected_role]: raise RuntimeError("token realm roles are not exactly the required Payments role")
    return payload["access_token"]

def validate_contract(content, manifest):
    try: contract = json.loads(content)
    except json.JSONDecodeError as error: raise RuntimeError("Payments contract is invalid JSON") from error
    operations = [(path, method.lower(), operation) for path, item in contract.get("paths", {}).items() if isinstance(item, dict) for method, operation in item.items() if isinstance(operation, dict)]
    parameters = {parameter.get("name"): parameter for parameter in operations[0][2].get("parameters", [])} if len(operations) == 1 else {}
    constants = {name: (str(value).lower() if isinstance(value := parameters.get(name, {}).get("schema", {}).get("const"), bool) else str(value)) for name in QUERY}
    if (hashlib.sha256(content).hexdigest() != manifest.get("eligible_contract_sha256") or manifest.get("eligible_operations") != 1
        or manifest.get("method") != "GET" or manifest.get("url") != URL or contract.get("openapi") != "3.1.0"
        or contract.get("servers") != [{"url": TARGET}] or len(operations) != 1 or operations[0][0:2] != (PATH, "get")
        or set(parameters) != set(QUERY) or constants != QUERY):
        raise RuntimeError("exact one-operation Payments GET contract validation failed")
def main():
  try:
    if os.environ.get("DAST_PAYMENTS_READONLY_CONSENT") != CONSENT: raise RuntimeError("fresh specific consent required")
    contract=(DIRECTORY/"eligible-openapi.json").read_bytes(); manifest=json.loads((DIRECTORY/"manifest.json").read_text())
    validate_contract(contract, manifest)
    denied,_=request(URL, token=token("DAST_PAYMENTS_NONFINANCIAL_"))
    if denied != 403: raise RuntimeError(f"nonfinancial identity was not forbidden: HTTP {denied}")
    allowed,_=request(URL, token=token("DAST_PAYMENTS_"))
    if allowed != 200: raise RuntimeError(f"PAGOS_CONSULTA identity was not authorized: HTTP {allowed}")
    print(json.dumps({"authorized_gateway_status":allowed,"nonfinancial_gateway_status":denied,"scope":"one GET"},sort_keys=True))
  except (RuntimeError,OSError,json.JSONDecodeError,validator["IssuerValidationError"]) as error:
      print(json.dumps({"payments_gateway_preflight":"blocked","reason":str(error)},sort_keys=True),file=sys.stderr); return 1
  return 0

if __name__ == "__main__":
    raise SystemExit(main())
