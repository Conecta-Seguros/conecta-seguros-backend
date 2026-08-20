#!/usr/bin/env python3
"""Validate the approved API contract and place one short-lived token in tmpfs."""

import base64
import hashlib
import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


CONSENT_VALUE = "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION"
EXPECTED_OPERATIONS = 40
CONTRACT_DIRECTORY = Path("/dast/reports/api-contracts")
TOKEN_PATH = Path("/dast/token/access.token")
RUNNER_READY_PATH = TOKEN_PATH.parent / "runner.ready"
SCANNER_WAITING_PATH = TOKEN_PATH.parent / "scanner.waiting"
SCANNER_CONSUMED_PATH = TOKEN_PATH.parent / "scanner.consumed"
SCANNER_CANCELLED_PATH = TOKEN_PATH.parent / "scanner.cancelled"
RECEIPT_PATH = Path("/dast/reports/active-consent-receipt.json")
PLAN_PATH = Path("/dast/zap/active-api-scan.template.yaml")
TARGET = "http://api-gateway:8080"
RULE_IDS = (6, 40018)
EXPECTED_AUDIENCE = "clients-service"
# This is the reviewed, inert source plan. Any edit requires an explicit security review and
# an update to this value; accepting a plan merely because it contains a few safe substrings is unsafe.
APPROVED_PLAN_SHA256 = "352d7f6c7eb29e223283f9ab40ff8bc15d74040cdf2487240375f5f91f802f07"
ALLOWED_PATH_PREFIXES = (
    "/api/v1/clients/aseguradoras", "/api/v1/clients/departamentos", "/api/v1/clients/juzgados",
    "/api/v1/clients/municipios", "/api/v1/clients/sedes", "/api/v1/clients/seccionales",
    "/api/v1/products/estadisticas", "/api/v1/products/notificaciones", "/api/v1/products/planes",
    "/api/v1/products/productos", "/api/v1/products/productos-cliente", "/api/v1/products/vehiculos",
)
FORBIDDEN_PATH_FRAGMENTS = ("/admin", "/actuator", "/archivos", "/descuentos", "/eureka", "/pagos", "/payments", "/polizas", "/renovar", "/scheduler")
APPROVED_OPERATIONS = (
    ("GET", "/api/v1/clients/aseguradoras"), ("HEAD", "/api/v1/clients/aseguradoras/nit/{nit}"), ("GET", "/api/v1/clients/aseguradoras/search"), ("GET", "/api/v1/clients/aseguradoras/{id}"),
    ("GET", "/api/v1/clients/departamentos"), ("GET", "/api/v1/clients/departamentos/search"), ("GET", "/api/v1/clients/departamentos/{id}"),
    ("GET", "/api/v1/clients/juzgados"), ("GET", "/api/v1/clients/juzgados/search"), ("GET", "/api/v1/clients/juzgados/{id}"),
    ("GET", "/api/v1/clients/municipios"), ("GET", "/api/v1/clients/municipios/search"), ("GET", "/api/v1/clients/municipios/{id}"),
    ("GET", "/api/v1/clients/seccionales"), ("GET", "/api/v1/clients/seccionales/search"), ("GET", "/api/v1/clients/seccionales/{id}"),
    ("GET", "/api/v1/clients/sedes"), ("GET", "/api/v1/clients/sedes/search"), ("GET", "/api/v1/clients/sedes/{id}"),
    ("GET", "/api/v1/products/estadisticas/ingresos"), ("GET", "/api/v1/products/estadisticas/productos-planes"), ("GET", "/api/v1/products/estadisticas/seccionales"), ("GET", "/api/v1/products/estadisticas/tendencia-valor-cartera"),
    ("GET", "/api/v1/products/notificaciones"), ("GET", "/api/v1/products/planes"), ("GET", "/api/v1/products/planes/search"), ("GET", "/api/v1/products/planes/{id}"),
    ("GET", "/api/v1/products/productos"), ("GET", "/api/v1/products/productos-cliente"), ("GET", "/api/v1/products/productos-cliente/asegurado/{aseguradoCedula}/activos"),
    ("GET", "/api/v1/products/productos-cliente/cliente/{clienteCedula}/activos"), ("GET", "/api/v1/products/productos-cliente/cliente/{clienteCedula}/historico"), ("GET", "/api/v1/products/productos-cliente/search"), ("GET", "/api/v1/products/productos-cliente/{id}"), ("HEAD", "/api/v1/products/productos-cliente/{id}"),
    ("GET", "/api/v1/products/productos/search"), ("GET", "/api/v1/products/productos/{id}"), ("GET", "/api/v1/products/vehiculos"), ("GET", "/api/v1/products/vehiculos/search"), ("GET", "/api/v1/products/vehiculos/{id}"),
)


class GuardrailError(RuntimeError):
    pass


def require_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise GuardrailError(f"Missing completed local value: {name}")
    return value


def validate_contract(contract_bytes: bytes, manifest: dict) -> None:
    try:
        contract = json.loads(contract_bytes)
    except json.JSONDecodeError as error:
        raise GuardrailError("The approved contract is not valid JSON.") from error
    if manifest.get("eligible_contract_sha256") != hashlib.sha256(contract_bytes).hexdigest():
        raise GuardrailError("Approved contract hash validation failed.")
    if contract.get("openapi") != "3.1.0" or contract.get("servers") != [{"url": "http://api-gateway:8080"}]:
        raise GuardrailError("Approved contract target or OpenAPI version validation failed.")
    paths = contract.get("paths")
    if not isinstance(paths, dict):
        raise GuardrailError("Approved contract has no path map.")
    methods = [method.lower() for path_item in paths.values() if isinstance(path_item, dict) for method in path_item]
    if len(methods) != EXPECTED_OPERATIONS or manifest.get("eligible_operations") != EXPECTED_OPERATIONS:
        raise GuardrailError("Approved contract must contain exactly 40 operations.")
    if any(method not in {"get", "head"} for method in methods):
        raise GuardrailError("Approved contract contains a non-GET/HEAD operation.")
    if any(
        not isinstance(path, str)
        or not path.startswith(ALLOWED_PATH_PREFIXES)
        or any(fragment in path for fragment in FORBIDDEN_PATH_FRAGMENTS)
        for path in paths
    ):
        raise GuardrailError("Approved contract contains a path outside the reviewed active-scan scope.")
    operations = tuple(sorted((method.upper(), path) for path, path_item in paths.items() for method in path_item))
    if operations != tuple(sorted(APPROVED_OPERATIONS)):
        raise GuardrailError("Approved contract operations differ from the reviewed active-scan scope.")


def verified_source_hashes(manifest: dict) -> dict[str, str]:
    services = manifest.get("services")
    if not isinstance(services, dict) or not services:
        raise GuardrailError("Approved contract manifest has no source-contract hashes.")
    verified = {}
    for service, details in sorted(services.items()):
        expected = details.get("sha256") if isinstance(details, dict) else None
        source = CONTRACT_DIRECTORY / f"{service}.openapi.json"
        if not isinstance(expected, str) or len(expected) != 64 or not source.is_file():
            raise GuardrailError("Approved source-contract evidence is incomplete.")
        actual = hashlib.sha256(source.read_bytes()).hexdigest()
        if actual != expected:
            raise GuardrailError("Approved source-contract hash validation failed.")
        verified[service] = actual
    return verified


def validated_plan() -> tuple[str, str]:
    try:
        plan = PLAN_PATH.read_bytes()
    except OSError as error:
        raise GuardrailError("The reviewed active-scan plan is unavailable.") from error
    try:
        text = plan.decode("utf-8")
    except UnicodeDecodeError as error:
        raise GuardrailError("The reviewed active-scan plan is not valid UTF-8.") from error
    plan_hash = hashlib.sha256(plan).hexdigest()
    if plan_hash != APPROVED_PLAN_SHA256:
        raise GuardrailError("Active-scan plan differs from the reviewed immutable structure.")
    # Retain explicit assertions so the approved security contract remains obvious in this gate.
    required = (
        "name: conecta-dast-active-gateway", "context: conecta-dast-active-gateway",
        "targetUrl: http://api-gateway:8080", "This fresh ZAP session populates it only through the eligible OpenAPI import",
        "delayInMs: 1000", "threadPerHost: 1", "defaultStrength: Low", "addQueryParam: false",
        "enabled: false # ACTIVE_CONSENT_REQUIRED", "postData:", "httpHeaders:", "cookieData:",
    )
    if any(value not in text for value in required):
        raise GuardrailError("Active-scan plan omits a required reviewed guardrail.")
    scope = {"target": TARGET, "methods": ["GET", "HEAD"], "rule_ids": list(RULE_IDS), "vectors": ["query", "path"]}
    return plan_hash, hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def write_receipt(contract_hash: str, source_hashes: dict[str, str], plan_hash: str, scope_hash: str) -> None:
    receipt = {
        "authorization": "local_operator_specific_active_consent_verified",
        "consent_sha256": hashlib.sha256(CONSENT_VALUE.encode()).hexdigest(),
        "contract_sha256": contract_hash,
        "plan_sha256": plan_hash,
        "rule_ids": list(RULE_IDS),
        "scope_sha256": scope_hash,
        "source_contract_sha256": source_hashes,
        "target": TARGET,
        "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    RECEIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT_PATH.write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")


def write_ephemeral_approval(name: str, value: str) -> None:
    path = TOKEN_PATH.parent / name
    path.write_text(value + "\n", encoding="ascii")
    path.chmod(0o600)


def require_run_id() -> str:
    run_id = os.environ.get("DAST_ACTIVE_RUN_ID", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", run_id):
        raise GuardrailError("Active API scanning requires a valid run identifier.")
    return run_id


def write_lifecycle(path: Path, run_id: str) -> None:
    path.write_text(run_id + "\n", encoding="ascii")
    path.chmod(0o600)


def matching_lifecycle(path: Path, run_id: str) -> bool:
    try:
        return path.read_text(encoding="ascii") == run_id + "\n"
    except OSError:
        return False


def remove_token_flow_artifacts(*, keep_claimed: bool = False) -> None:
    paths = [TOKEN_PATH, TOKEN_PATH.with_suffix(".tmp"),
                 TOKEN_PATH.parent / "eligible-contract.sha256", TOKEN_PATH.parent / "active-plan.sha256",
                 RUNNER_READY_PATH, SCANNER_WAITING_PATH, SCANNER_CONSUMED_PATH, SCANNER_CANCELLED_PATH]
    if not keep_claimed:
        paths.append(TOKEN_PATH.with_suffix(".claimed"))
    for path in paths:
        path.unlink(missing_ok=True)


def decoded_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise GuardrailError("Keycloak returned a malformed access token.")
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise GuardrailError("The access-token payload could not be decoded.") from error
    if not isinstance(claims, dict):
        raise GuardrailError("The access-token payload is malformed.")
    return claims


def exact_realm_role(claims: dict, expected_role: str) -> None:
    roles = claims.get("realm_access", {}).get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise GuardrailError("Access token realm roles are malformed.")
    if set(roles) != {expected_role} or len(roles) != 1:
        raise GuardrailError("Access token realm roles are not exactly the configured DAST realm role.")


def required_audience(claims: dict, expected_audience: str = EXPECTED_AUDIENCE) -> None:
    audience = claims.get("aud")
    if isinstance(audience, str):
        audiences = [audience]
    elif isinstance(audience, list) and all(isinstance(value, str) for value in audience):
        audiences = audience
    else:
        raise GuardrailError("Access token audience claim is missing or malformed.")
    if expected_audience not in audiences:
        raise GuardrailError("Access token audience does not include the required clients-service audience.")


def obtain_token() -> str:
    data = urlencode({
        "grant_type": "password",
        "client_id": require_environment("DAST_API_CLIENT_ID"),
        "client_secret": require_environment("DAST_API_CLIENT_SECRET"),
        "username": require_environment("DAST_API_USERNAME"),
        "password": require_environment("DAST_API_PASSWORD"),
    }).encode("utf-8")
    request = Request(
        f"http://keycloak:8181/realms/{require_environment('KEYCLOAK_REALM')}/protocol/openid-connect/token",
        data=data,
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        # Do not persist or emit the response body: it can contain sensitive diagnostics.
        oauth_error = "unknown_oauth_error"
        try:
            body = json.loads(error.read().decode("utf-8"))
            candidate = body.get("error") if isinstance(body, dict) else None
            if candidate in {"invalid_client", "invalid_grant", "invalid_request", "unauthorized_client"}:
                oauth_error = candidate
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        raise GuardrailError(f"Keycloak token acquisition failed: HTTP {error.code}; {oauth_error}.") from error
    except (URLError, TimeoutError) as error:
        raise GuardrailError("Keycloak token acquisition failed: transport error.") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise GuardrailError("Keycloak token acquisition failed: invalid JSON response.") from error
    token = payload.get("access_token")
    if not isinstance(token, str):
        raise GuardrailError("Keycloak token acquisition returned no access token.")
    return token


def main() -> int:
    if os.environ.get("DAST_ACTIVE_CONSENT") != CONSENT_VALUE:
        raise GuardrailError("Active API scanning requires fresh, specific consent; no token was requested.")
    run_id = require_run_id()
    try:
        contract_bytes = (CONTRACT_DIRECTORY / "eligible-openapi.json").read_bytes()
        manifest = json.loads((CONTRACT_DIRECTORY / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise GuardrailError("A complete verified contract and manifest are required.") from error
    validate_contract(contract_bytes, manifest)
    source_hashes = verified_source_hashes(manifest)
    plan_hash, scope_hash = validated_plan()
    contract_hash = hashlib.sha256(contract_bytes).hexdigest()
    write_receipt(contract_hash, source_hashes, plan_hash, scope_hash)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    remove_token_flow_artifacts()
    write_lifecycle(RUNNER_READY_PATH, run_id)
    # Do not acquire a credential until the scanner has proved it is alive and bound to this run.
    # This state is credential-free. Keep it until wrapper cleanup rather than
    # making ZAP startup race an arbitrary producer timeout.
    while not matching_lifecycle(SCANNER_WAITING_PATH, run_id):
        time.sleep(1)
    write_ephemeral_approval("eligible-contract.sha256", contract_hash)
    write_ephemeral_approval("active-plan.sha256", plan_hash)
    token = obtain_token()
    try:
        claims = decoded_jwt_payload(token)
        exact_realm_role(claims, require_environment("DAST_API_REALM_ROLE"))
        required_audience(claims)
        temporary = TOKEN_PATH.with_suffix(".tmp")
        temporary.write_text(token, encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(TOKEN_PATH)
    finally:
        token = ""
    # The scanner atomically claims the token before reading it. Until then, this producer never
    # removes it; cancellation/expiry can only remove an unclaimed file.
    for _ in range(60):
        if matching_lifecycle(SCANNER_CONSUMED_PATH, run_id):
            remove_token_flow_artifacts()
            print(json.dumps({"active_contract_verified": True, "eligible_operations": EXPECTED_OPERATIONS, "token_consumed": True}, sort_keys=True))
            return 0
        if matching_lifecycle(SCANNER_CANCELLED_PATH, run_id):
            remove_token_flow_artifacts()
            raise GuardrailError("Authorized scanner cancelled before consuming the ephemeral token.")
        time.sleep(1)
    # A claimed token may still be open in ZAP, so timeout cleanup must not race its read.
    if TOKEN_PATH.with_suffix(".claimed").exists():
        # Do not unlink a claimed file: ZAP may still be reading it. The wrapper removes it only
        # after stopping ZAP, and the scanner's EXIT trap removes it in ordinary termination.
        remove_token_flow_artifacts(keep_claimed=True)
        print(json.dumps({"active_token_runner": "blocked", "reason": "scanner claim was not confirmed"}, sort_keys=True), file=sys.stderr)
        return 1
    remove_token_flow_artifacts()
    raise GuardrailError("Authorized scanner did not consume the ephemeral token.")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GuardrailError as error:
        remove_token_flow_artifacts()
        print(json.dumps({"active_token_runner": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
