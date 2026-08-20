#!/usr/bin/env python3
"""Verify the single News contract and its allowed and denied gateway outcomes."""

import hashlib
import json
import os
import runpy
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CONSENT = "I_HAVE_FRESH_NEWS_READONLY_DAST_AUTHORIZATION"
DIRECTORY = Path("/dast/reports/news-api-contract")
URL = "http://api-gateway:8080/api/v1/news/descuentos/procesados/resumen?periodo=2099%2F12&seccionalId=900001"
validator = runpy.run_path(str(Path(__file__).with_name("validate-keycloak-issuer.py")))

class Blocked(RuntimeError): pass
def required(name):
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"): raise Blocked(f"Missing completed local value: {name}")
    return value
class Client:
    def __init__(self): self.last = None
    def request(self, url, *, data=None, token=None):
        if self.last is not None: time.sleep(max(0, 1 - (time.monotonic() - self.last)))
        self.last = time.monotonic(); headers = {"Accept": "application/json"}
        if data is not None: headers["Content-Type"] = "application/x-www-form-urlencoded"
        if token: headers["Authorization"] = f"Bearer {token}"
        try:
            with urlopen(Request(url, data=data, headers=headers, method="POST" if data is not None else "GET"), timeout=10) as response: return response.status, json.loads(response.read().decode())
        except HTTPError as error: return error.code, {}
        except (URLError, TimeoutError, json.JSONDecodeError) as error: raise Blocked("Gateway preflight request failed without retaining response content.") from error
def obtain(client, realm, prefix):
    status, payload = client.request(f"http://keycloak:8181/realms/{realm}/protocol/openid-connect/token", data=urlencode({"grant_type":"password", "client_id":required(prefix + "CLIENT_ID"), "client_secret":required(prefix + "CLIENT_SECRET"), "username":required(prefix + "USERNAME"), "password":required(prefix + "PASSWORD")}).encode())
    token = payload.get("access_token")
    if status != 200 or not isinstance(token, str): raise Blocked("Dedicated News preflight token acquisition failed.")
    return token
def verify(token, realm, expected_role, client):
    issuer = validator["expected_issuer"](realm); status, discovery = client.request(f"{issuer}/.well-known/openid-configuration")
    if status != 200: raise Blocked("Canonical Keycloak discovery failed.")
    validator["validate_discovery"](discovery, issuer); status, jwks = client.request(discovery["jwks_uri"])
    if status != 200: raise Blocked("Keycloak JWKS retrieval failed.")
    validator["validate_access_token"](token, jwks, issuer, expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"])
    claims = validator["decode_json_segment"](token.split(".")[1], "access-token claims")
    if claims.get("realm_access", {}).get("roles") != [expected_role]: raise Blocked("News preflight role claim is not exact.")
def main():
    if os.environ.get("DAST_NEWS_READONLY_CONSENT") != CONSENT: raise Blocked("News gateway preflight requires fresh specific consent; no request was sent.")
    contract = (DIRECTORY / "eligible-openapi.json").read_bytes(); manifest = json.loads((DIRECTORY / "manifest.json").read_text())
    expected = {"/api/v1/news/descuentos/procesados/resumen": {"get"}}
    if hashlib.sha256(contract).hexdigest() != manifest.get("eligible_contract_sha256") or {path: set(item) for path, item in json.loads(contract).get("paths", {}).items()} != expected: raise Blocked("News contract integrity or one-operation scope validation failed.")
    realm = required("KEYCLOAK_REALM"); client = Client()
    consultant = obtain(client, realm, "DAST_NEWS_CONSULTANT_"); verify(consultant, realm, "CONSULTANT", client)
    denied, _ = client.request(URL, token=consultant)
    if denied != 403: raise Blocked(f"CONSULTANT was not forbidden by the gateway/News route: HTTP {denied}.")
    consulta = obtain(client, realm, "DAST_NEWS_"); verify(consulta, realm, "CONSULTA", client)
    allowed, _ = client.request(URL, token=consulta)
    if allowed != 200: raise Blocked(f"CONSULTA was not authorized for the approved News route: HTTP {allowed}.")
    print(json.dumps({"consultant_gateway_news_status": denied, "consulta_gateway_news_status": allowed, "contract_sha256_verified": True, "jwt_signature_issuer_audience_verified": True, "roles_exact": True}, sort_keys=True))
if __name__ == "__main__":
    try: main()
    except (Blocked, validator["IssuerValidationError"], OSError, json.JSONDecodeError, KeyError, IndexError) as error:
        print(json.dumps({"news_gateway_preflight": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr); raise SystemExit(1)
