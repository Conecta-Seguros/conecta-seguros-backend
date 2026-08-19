#!/usr/bin/env python3
"""Validate a captured contract and one approved gateway-only read."""

import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


CONSENT_VALUE = "I_HAVE_FRESH_READONLY_DAST_AUTHORIZATION"
REQUEST_DELAY_SECONDS = 1
GATEWAY_PROBE = "http://api-gateway:8080/api/v1/clients/municipios"
CONTRACT_DIRECTORY = Path("/dast/reports/api-contracts")


class PreflightError(RuntimeError):
    pass


def require_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise PreflightError(f"Missing completed local value: {name}")
    return value


class RateLimitedClient:
    def __init__(self) -> None:
        self.last_request_at: float | None = None

    def request_json(self, url: str, *, data: bytes | None = None, token: str | None = None) -> tuple[int, dict]:
        if self.last_request_at is not None:
            time.sleep(max(0, REQUEST_DELAY_SECONDS - (time.monotonic() - self.last_request_at)))
        self.last_request_at = time.monotonic()
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if data:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = Request(url, data=data, headers=headers, method="POST" if data else "GET")
        try:
            with urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            return error.code, {}
        except (URLError, TimeoutError) as error:
            raise PreflightError(f"Read-only request failed for the allowlisted destination: {error}") from error


def token_roles(token: str) -> list[str]:
    parts = token.split(".")
    if len(parts) != 3:
        raise PreflightError("Keycloak returned a malformed access token.")
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        roles = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8")).get("realm_access", {}).get("roles", [])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreflightError("The access-token payload could not be decoded.") from error
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise PreflightError("Access-token realm roles are malformed.")
    return roles


def main() -> int:
    if os.environ.get("DAST_API_READONLY_CONSENT") != CONSENT_VALUE:
        raise PreflightError("Read-only API preflight requires a fresh per-run consent value; no request was sent.")
    role = require_environment("DAST_API_REALM_ROLE")
    contract_path = CONTRACT_DIRECTORY / "eligible-openapi.json"
    manifest_path = CONTRACT_DIRECTORY / "manifest.json"
    try:
        contract_bytes = contract_path.read_bytes()
        contract = json.loads(contract_bytes)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PreflightError("A complete captured contract and manifest are required before gateway validation.") from error
    if contract.get("openapi") != "3.1.0" or manifest.get("eligible_contract_sha256") != hashlib.sha256(contract_bytes).hexdigest():
        raise PreflightError("Captured OpenAPI 3.1.0 contract integrity validation failed.")
    paths = contract.get("paths")
    if (
        not isinstance(paths, dict)
        or any(not isinstance(item, dict) for item in paths.values())
        or any(method.lower() not in {"get", "head"} for item in paths.values() for method in item)
    ):
        raise PreflightError("Captured contract is not GET/HEAD-only.")

    client = RateLimitedClient()
    status, response = client.request_json(
        f"http://keycloak:8181/realms/{require_environment('KEYCLOAK_REALM')}/protocol/openid-connect/token",
        data=urlencode({"grant_type": "password", "client_id": require_environment("DAST_API_CLIENT_ID"), "client_secret": require_environment("DAST_API_CLIENT_SECRET"), "username": require_environment("DAST_API_USERNAME"), "password": require_environment("DAST_API_PASSWORD")}).encode(),
    )
    token = response.get("access_token")
    if status != 200 or not isinstance(token, str):
        raise PreflightError("Keycloak token request failed.")
    roles = token_roles(token)
    if set(roles) != {role} or len(roles) != 1:
        raise PreflightError("Access token realm roles are not exactly the configured DAST realm role.")
    status, _ = client.request_json(GATEWAY_PROBE, token=token)
    if status != 200:
        raise PreflightError(f"Gateway rejected the approved read-only authorization probe: HTTP {status}.")
    print(json.dumps({"captured_contract_sha256_verified": True, "gateway_readonly_probe_status": status, "role_claim_exact": True, "token_acquired": True}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PreflightError as error:
        print(json.dumps({"preflight": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
