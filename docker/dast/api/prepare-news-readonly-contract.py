#!/usr/bin/env python3
"""Export the one-operation News contract offline; this is not a scanner."""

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
OUTPUT = Path("/dast/reports/news-api-contract")
ISSUER = "http://keycloak:8181"
# The gateway does not aggregate OpenAPI. This is the only direct-service address in the
# News workflow, isolated to the non-scanning offline exporter network.
NEWS_OPENAPI = "http://news-service:8034/v3/api-docs"
GATEWAY = "http://api-gateway:8080"
PATH = "/api/v1/news/descuentos/procesados/resumen"
PERIOD = "2099/12"
SECCIONAL_ID = 900001
ROLE = "CONSULTA"
DELAY = 1
validator = runpy.run_path(str(Path(__file__).with_name("validate-keycloak-issuer.py")))


class Blocked(RuntimeError):
    pass


def required(name):
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise Blocked(f"Missing completed local value: {name}")
    return value


class Client:
    def __init__(self): self.last = None
    def request(self, url, *, data=None, token=None):
        if self.last is not None:
            time.sleep(max(0, DELAY - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        headers = {"Accept": "application/json"}
        if data is not None: headers["Content-Type"] = "application/x-www-form-urlencoded"
        if token: headers["Authorization"] = f"Bearer {token}"
        try:
            with urlopen(Request(url, data=data, headers=headers, method="POST" if data is not None else "GET"), timeout=10) as response:
                return response.status, json.loads(response.read().decode())
        except HTTPError as error:
            return error.code, {}
        except (URLError, TimeoutError, json.JSONDecodeError) as error:
            raise Blocked("News contract preflight request failed without retaining response content.") from error


def token(client, realm):
    status, payload = client.request(
        f"{ISSUER}/realms/{realm}/protocol/openid-connect/token",
        data=urlencode({"grant_type": "password", "client_id": required("DAST_NEWS_CLIENT_ID"), "client_secret": required("DAST_NEWS_CLIENT_SECRET"), "username": required("DAST_NEWS_USERNAME"), "password": required("DAST_NEWS_PASSWORD")}).encode(),
    )
    access_token = payload.get("access_token")
    if status != 200 or not isinstance(access_token, str): raise Blocked("Dedicated News DAST token acquisition failed.")
    return access_token


def exact_consulta(token_value):
    claims = validator["decode_json_segment"](token_value.split(".")[1], "access-token claims")
    roles = claims.get("realm_access", {}).get("roles")
    if roles != [ROLE]: raise Blocked("Dedicated News DAST token does not have exactly CONSULTA.")


def main():
    if os.environ.get("DAST_NEWS_READONLY_CONSENT") != CONSENT: raise Blocked("News contract preparation requires fresh specific consent; no request was sent.")
    realm = required("KEYCLOAK_REALM")
    client = Client()
    access_token = token(client, realm)
    issuer = validator["expected_issuer"](realm)
    status, discovery = client.request(f"{issuer}/.well-known/openid-configuration")
    if status != 200: raise Blocked("Canonical Keycloak discovery failed.")
    validator["validate_discovery"](discovery, issuer)
    status, jwks = client.request(discovery["jwks_uri"])
    if status != 200: raise Blocked("Keycloak JWKS retrieval failed.")
    validator["validate_access_token"](access_token, jwks, issuer, expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"])
    exact_consulta(access_token)
    status, source = client.request(NEWS_OPENAPI, token=access_token)
    if status != 200 or source.get("openapi") != "3.1.0": raise Blocked("News OpenAPI source is unavailable or not OpenAPI 3.1.0.")
    source_bytes = (json.dumps(source, sort_keys=True, separators=(",", ":")) + "\n").encode()
    contract = {"openapi": "3.1.0", "info": {"title": "Conecta Seguros approved News DAST contract", "version": "generated"}, "servers": [{"url": GATEWAY}], "paths": {PATH: {"get": {"operationId": "news__obtenerResumenDescuentosProcesados", "parameters": [{"name": "periodo", "in": "query", "required": True, "schema": {"type": "string", "pattern": "^[0-9]{4}/[0-9]{2}$"}, "example": PERIOD}, {"name": "seccionalId", "in": "query", "required": True, "schema": {"type": "integer", "minimum": 1}, "example": SECCIONAL_ID}], "responses": {"200": {"description": "Synthetic empty summary"}, "403": {"description": "Forbidden"}}}}}}
    contract_bytes = (json.dumps(contract, sort_keys=True, separators=(",", ":")) + "\n").encode()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "news.openapi.json").write_bytes(source_bytes)
    (OUTPUT / "eligible-openapi.json").write_bytes(contract_bytes)
    (OUTPUT / "manifest.json").write_text(json.dumps({"eligible_contract_sha256": hashlib.sha256(contract_bytes).hexdigest(), "eligible_operations": 1, "service": "news", "source_contract_sha256": hashlib.sha256(source_bytes).hexdigest(), "synthetic_period": PERIOD, "synthetic_seccional_id": SECCIONAL_ID}, sort_keys=True) + "\n")
    print(json.dumps({"eligible_operations": 1, "jwt_audiences_verified": sorted(validator["NEWS_REQUIRED_AUDIENCES"]), "jwt_issuer_verified": True, "jwt_signature_verified": True, "role_claim_exact": True}, sort_keys=True))


if __name__ == "__main__":
    try: main()
    except (Blocked, validator["IssuerValidationError"], KeyError, IndexError) as error:
        print(json.dumps({"news_contract": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr); raise SystemExit(1)
