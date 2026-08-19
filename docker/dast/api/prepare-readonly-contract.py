#!/usr/bin/env python3
"""Collect a sanitized, read-only OpenAPI contract; this is not a scanner."""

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
MAX_CONSECUTIVE_5XX = 3
REQUEST_DELAY_SECONDS = 1
OUTPUT_DIRECTORY = Path("/dast/reports/api-contracts")
# This collector is intentionally isolated from the gateway and every scanner network.
# Its only application destinations are the explicit service-document allowlist below.
GATEWAY_SERVER = "http://api-gateway:8080"
OPENAPI_ENDPOINTS = {
    "clients": "http://clients-service:8032/v3/api-docs",
    "products": "http://products-service:8033/v3/api-docs",
    "payments": "http://payments-service:8035/v3/api-docs",
    "news": "http://news-service:8034/v3/api-docs",
}
ALLOWED_PATH_PREFIXES = (
    "/api/v1/clients/aseguradoras",
    "/api/v1/clients/departamentos",
    "/api/v1/clients/juzgados",
    "/api/v1/clients/municipios",
    "/api/v1/clients/sedes",
    "/api/v1/clients/seccionales",
    "/api/v1/products/estadisticas",
    "/api/v1/products/notificaciones",
    "/api/v1/products/planes",
    "/api/v1/products/productos",
    "/api/v1/products/productos-cliente",
    "/api/v1/products/vehiculos",
)
FORBIDDEN_PATH_FRAGMENTS = (
    "/admin",
    "/actuator",
    "/archivos",
    "/descuentos",
    "/eureka",
    "/pagos",
    "/payments",
    "/polizas",
    "/renovar",
    "/scheduler",
)


class PreflightError(RuntimeError):
    """A controlled preflight failure that must keep API scanning disabled."""


def require_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise PreflightError(f"Missing completed local value: {name}")
    return value


class RateLimitedClient:
    """Enforce the minimum interval before every remote request."""

    def __init__(self) -> None:
        self.last_request_at: float | None = None

    def request_json(self, url: str, *, data: bytes | None = None, token: str | None = None) -> tuple[int, dict]:
        if self.last_request_at is not None:
            time.sleep(max(0, REQUEST_DELAY_SECONDS - (time.monotonic() - self.last_request_at)))
        self.last_request_at = time.monotonic()
        return request_json(url, data=data, token=token)


def request_json(url: str, *, data: bytes | None = None, token: str | None = None) -> tuple[int, dict]:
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
        body = error.read().decode("utf-8", errors="replace")
        try:
            return error.code, json.loads(body)
        except json.JSONDecodeError:
            return error.code, {}
    except (URLError, TimeoutError) as error:
        raise PreflightError(f"Read-only request failed for {url}: {error.reason if isinstance(error, URLError) else error}") from error


def decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise PreflightError("Keycloak returned a malformed access token.")
    encoded_payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(encoded_payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreflightError("The access-token payload could not be decoded.") from error


def is_eligible_path(path: str) -> bool:
    return path.startswith(ALLOWED_PATH_PREFIXES) and not any(fragment in path for fragment in FORBIDDEN_PATH_FRAGMENTS)


def canonical_json(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def filter_document(document: dict) -> tuple[dict, int]:
    paths = document.get("paths")
    if document.get("openapi") != "3.1.0" or not isinstance(paths, dict):
        raise PreflightError("Retrieved document must be a valid OpenAPI 3.1.0 document.")

    eligible_paths = {}
    eligible_operations = 0
    for path, path_item in paths.items():
        if not isinstance(path_item, dict) or not is_eligible_path(path):
            continue
        methods = {method: operation for method, operation in path_item.items() if method.lower() in {"get", "head"}}
        if methods:
            eligible_paths[path] = methods
            eligible_operations += len(methods)

    filtered = {
        "openapi": document["openapi"],
        "info": document.get("info", {"title": "Conecta Seguros DAST read-only contract", "version": "unknown"}),
        "servers": [{"url": GATEWAY_SERVER}],
        "paths": eligible_paths,
    }
    if "components" in document:
        filtered["components"] = document["components"]
    return filtered, eligible_operations


def namespace_components(document: dict, service: str) -> dict:
    """Avoid component and operation identifier collisions in a merged service contract."""
    namespaced = json.loads(json.dumps(document))
    components = namespaced.get("components", {})
    reference_map = {
        f"#/components/{component_type}/{component_name}": f"#/components/{component_type}/{service}__{component_name}"
        for component_type, component_values in components.items()
        if isinstance(component_values, dict)
        for component_name in component_values
    }

    def rewrite_references(value):
        if isinstance(value, dict):
            return {
                key: reference_map.get(nested_value, nested_value) if key == "$ref" else rewrite_references(nested_value)
                for key, nested_value in value.items()
            }
        if isinstance(value, list):
            return [rewrite_references(item) for item in value]
        return value

    namespaced = rewrite_references(namespaced)
    for component_type, component_values in namespaced.get("components", {}).items():
        if isinstance(component_values, dict):
            namespaced["components"][component_type] = {
                f"{service}__{component_name}": component_value
                for component_name, component_value in component_values.items()
            }
    for path_item in namespaced.get("paths", {}).values():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method.lower() not in {"get", "head"} or not isinstance(operation, dict):
                continue
            operation_id = operation.get("operationId")
            if isinstance(operation_id, str) and operation_id:
                operation["operationId"] = f"{service}__{operation_id}"
    return namespaced


def validate_eligible_contract(paths: dict) -> None:
    for path, path_item in paths.items():
        if not is_eligible_path(path):
            raise PreflightError(f"Generated contract contains a disallowed path: {path}")
        if not isinstance(path_item, dict) or any(method.lower() not in {"get", "head"} for method in path_item):
            raise PreflightError(f"Generated contract contains a non-read-only operation: {path}")


def main() -> int:
    if os.environ.get("DAST_API_READONLY_CONSENT") != CONSENT_VALUE:
        raise PreflightError("Read-only API preflight requires a fresh per-run consent value; no request was sent.")

    realm = require_environment("KEYCLOAK_REALM")
    role = require_environment("DAST_API_REALM_ROLE")
    client = RateLimitedClient()
    token_response_status, token_response = client.request_json(
        f"http://keycloak:8181/realms/{realm}/protocol/openid-connect/token",
        data=urlencode({
            "grant_type": "password",
            "client_id": require_environment("DAST_API_CLIENT_ID"),
            "client_secret": require_environment("DAST_API_CLIENT_SECRET"),
            "username": require_environment("DAST_API_USERNAME"),
            "password": require_environment("DAST_API_PASSWORD"),
        }).encode("utf-8"),
    )
    token = token_response.get("access_token")
    if token_response_status != 200 or not isinstance(token, str):
        error = token_response.get("error", "unknown_error")
        description = token_response.get("error_description", "no_description")
        raise PreflightError(f"Keycloak token request failed: {error}: {description}")

    roles = decode_jwt_payload(token).get("realm_access", {}).get("roles", [])
    if not isinstance(roles, list) or set(roles) != {role} or len(roles) != 1:
        raise PreflightError("Access token realm roles are not exactly the configured DAST realm role.")

    OUTPUT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    manifest = {"gateway_server": GATEWAY_SERVER, "services": {}, "eligible_operations": 0}
    merged_paths = {}
    merged_components = {}
    eligible_operation_lines = []
    consecutive_5xx = 0
    failed_sources = []
    for service, url in OPENAPI_ENDPOINTS.items():
        status, document = client.request_json(url, token=token)
        if 500 <= status <= 599:
            consecutive_5xx += 1
            failed_sources.append(f"{service}: HTTP {status}")
            if consecutive_5xx >= MAX_CONSECUTIVE_5XX:
                raise PreflightError("Stopped after three consecutive 5xx responses while retrieving OpenAPI documents.")
            continue
        else:
            consecutive_5xx = 0
        if status != 200:
            raise PreflightError(f"OpenAPI document retrieval failed for {service}: HTTP {status}.")

        source_bytes = canonical_json(document)
        (OUTPUT_DIRECTORY / f"{service}.openapi.json").write_bytes(source_bytes)
        filtered, count = filter_document(namespace_components(document, service))
        merged_paths.update(filtered["paths"])
        eligible_operation_lines.extend(
            f"{service}\t{method.upper()}\t{path}"
            for path, path_item in sorted(filtered["paths"].items())
            for method in sorted(path_item)
        )
        for component_type, component_values in filtered.get("components", {}).items():
            if not isinstance(component_values, dict):
                continue
            target_values = merged_components.setdefault(component_type, {})
            for component_name, component_value in component_values.items():
                target_values[component_name] = component_value
        manifest["services"][service] = {"sha256": hashlib.sha256(source_bytes).hexdigest(), "eligible_operations": count}
        manifest["eligible_operations"] += count
    if failed_sources:
        raise PreflightError("OpenAPI collection was incomplete: " + "; ".join(failed_sources))

    eligible_contract = {
        "openapi": "3.1.0",
        "info": {"title": "Conecta Seguros approved DAST read-only gateway contract", "version": "generated"},
        "servers": [{"url": GATEWAY_SERVER}],
        "paths": merged_paths,
    }
    if merged_components:
        eligible_contract["components"] = merged_components
    validate_eligible_contract(eligible_contract["paths"])
    eligible_bytes = canonical_json(eligible_contract)
    manifest["openapi"] = "3.1.0"
    manifest["eligible_contract_sha256"] = hashlib.sha256(eligible_bytes).hexdigest()
    (OUTPUT_DIRECTORY / "eligible-openapi.json").write_bytes(eligible_bytes)
    (OUTPUT_DIRECTORY / "manifest.json").write_bytes(canonical_json(manifest))
    (OUTPUT_DIRECTORY / "eligible-operations.tsv").write_text("\n".join(eligible_operation_lines) + "\n", encoding="utf-8")
    print(json.dumps({"token_acquired": True, "role_claim_present": True, "eligible_operations": manifest["eligible_operations"], "output_directory": str(OUTPUT_DIRECTORY)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PreflightError as error:
        print(json.dumps({"preflight": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
