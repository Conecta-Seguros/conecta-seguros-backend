#!/usr/bin/env python3
"""Offline guardrail checks for the consent-gated active API artifacts."""

import base64
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import time
import stat
import re
import os

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "api" / "prepare-active-token.py"
spec = importlib.util.spec_from_file_location("prepare_active_token", MODULE_PATH)
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)

SANITIZER_PATH = ROOT / "api" / "sanitize-active-output.py"
sanitizer_spec = importlib.util.spec_from_file_location("sanitize_active_output", SANITIZER_PATH)
sanitizer = importlib.util.module_from_spec(sanitizer_spec)
assert sanitizer_spec.loader is not None
sanitizer_spec.loader.exec_module(sanitizer)

ISSUER_VALIDATOR_PATH = ROOT / "api" / "validate-keycloak-issuer.py"
issuer_validator_spec = importlib.util.spec_from_file_location("validate_keycloak_issuer", ISSUER_VALIDATOR_PATH)
issuer_validator = importlib.util.module_from_spec(issuer_validator_spec)
assert issuer_validator_spec.loader is not None
issuer_validator_spec.loader.exec_module(issuer_validator)

READONLY_CONTRACT_PATH = ROOT / "api" / "prepare-readonly-contract.py"
readonly_contract_spec = importlib.util.spec_from_file_location("prepare_readonly_contract", READONLY_CONTRACT_PATH)
readonly_contract = importlib.util.module_from_spec(readonly_contract_spec)
assert readonly_contract_spec.loader is not None
readonly_contract_spec.loader.exec_module(readonly_contract)


def contract(method: str = "get", count: int = 40) -> bytes:
    operations = module.APPROVED_OPERATIONS[:count]
    paths = {path: {} for _, path in operations}
    for approved_method, path in operations:
        paths[path][method if method != "get" else approved_method.lower()] = {"responses": {"200": {"description": "OK"}}}
    return json.dumps({"openapi": "3.1.0", "servers": [{"url": "http://api-gateway:8080"}], "paths": paths}, sort_keys=True).encode()


def assert_rejected(payload: bytes, manifest: dict) -> None:
    try:
        module.validate_contract(payload, manifest)
    except module.GuardrailError:
        return
    raise AssertionError("unsafe contract was accepted")


def assert_plan_rejected(mutated: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        candidate = Path(directory) / "active-api-scan.template.yaml"
        candidate.write_text(mutated, encoding="utf-8")
        original_path = module.PLAN_PATH
        module.PLAN_PATH = candidate
        try:
            try:
                module.validated_plan()
            except module.GuardrailError:
                return
            raise AssertionError("unsafe active plan was accepted")
        finally:
            module.PLAN_PATH = original_path


def active_scan_coverage(plan: dict, imported_operations: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Model the reviewed AF target semantics without starting ZAP."""
    active_jobs = [job for job in plan["jobs"] if job.get("type") == "activeScan"]
    assert len(active_jobs) == 1
    parameters = active_jobs[0]["parameters"]
    target = parameters.get("url")
    if target is None:
        # ZAP AF scans every current URL in the selected context when url is omitted.
        return imported_operations
    covered_operations = {operation for operation in imported_operations if operation[1] == target}
    assert covered_operations, "activeScan target is not an imported contract URL"
    return covered_operations


def jwt(claims: dict) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


def assert_claims_rejected(claims: dict) -> None:
    try:
        decoded = module.decoded_jwt_payload(jwt(claims))
        module.exact_realm_role(decoded, "DAST_READONLY")
        module.required_audience(decoded)
    except module.GuardrailError:
        return
    raise AssertionError("unsafe token claims were accepted")


def base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    tag = data[offset]
    offset += 1
    length = data[offset]
    offset += 1
    if length & 0x80:
        size = length & 0x7F
        length = int.from_bytes(data[offset:offset + size], "big")
        offset += size
    return tag, data[offset:offset + length], offset + length


def rsa_jwk(public_key_der: bytes, key_id: str) -> dict:
    _, spki, _ = read_tlv(public_key_der, 0)
    _, _, offset = read_tlv(spki, 0)
    _, bit_string, _ = read_tlv(spki, offset)
    _, rsa_key, _ = read_tlv(bit_string[1:], 0)
    _, modulus, offset = read_tlv(rsa_key, 0)
    _, exponent, _ = read_tlv(rsa_key, offset)
    return {"kty": "RSA", "kid": key_id, "use": "sig", "alg": "RS256", "n": base64url(modulus.lstrip(b"\0")), "e": base64url(exponent.lstrip(b"\0"))}


def signed_jwt(claims: dict, *, header: dict | None = None, tamper: bool = False) -> tuple[str, dict]:
    actual_header = {"alg": "RS256", "kid": "offline-test-key"} if header is None else header
    signing_input = f"{base64url(json.dumps(actual_header, separators=(',', ':')).encode())}.{base64url(json.dumps(claims, separators=(',', ':')).encode())}"
    with tempfile.TemporaryDirectory() as directory:
        private_key = Path(directory) / "private.pem"
        public_key = Path(directory) / "public.der"
        signature = Path(directory) / "signature.bin"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(private_key)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-outform", "DER", "-out", str(public_key)], check=True, capture_output=True)
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key), "-out", str(signature)], input=signing_input.encode(), check=True, capture_output=True)
        jwt_signature = signature.read_bytes()
        if tamper:
            jwt_signature = b"\0" + jwt_signature[1:]
        return f"{signing_input}.{base64url(jwt_signature)}", {"keys": [rsa_jwk(public_key.read_bytes(), "offline-test-key")]}


def assert_issuer_token_rejected(token: str, jwks: dict, issuer: str, now: int) -> None:
    try:
        issuer_validator.validate_access_token(token, jwks, issuer, now=now)
    except issuer_validator.IssuerValidationError:
        return
    raise AssertionError("unsafe issuer-validation token was accepted")


def scanner_marker_matches(scanner_script: str, marker: Path, run_id: str) -> bool:
    function = re.search(r"marker_matches_run\(\) \{\n.*?\n\}", scanner_script, re.DOTALL)
    assert function is not None, "scanner marker matcher is missing"
    result = subprocess.run(
        ["/bin/sh", "-c", f'{function.group()}\nrun_id="$1"\nmarker_matches_run "$2"', "sh", run_id, str(marker)],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def runner_status(scan_status: int, sanitizer_status: int) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        fake_bin = Path(directory) / "bin"
        fake_bin.mkdir()
        fake_docker = fake_bin / "docker"
        fake_docker.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *\" wait zap-active\"*) exit \"${FAKE_SCAN_STATUS}\" ;;\n"
            "  *\" dast-active-report-sanitizer\"*) exit \"${FAKE_SANITIZER_STATUS}\" ;;\n"
            "esac\n"
            "exit 0\n",
            encoding="utf-8",
        )
        fake_docker.chmod(0o755)
        environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "DAST_ACTIVE_CONSENT": "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION",
            "FAKE_SCAN_STATUS": str(scan_status),
            "FAKE_SANITIZER_STATUS": str(sanitizer_status),
        }
        return subprocess.run([str(ROOT / "run-active-api-scan.sh")], env=environment, capture_output=True, text=True)


compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
scanner_script = (ROOT / "zap" / "run-active-api.sh").read_text(encoding="utf-8")
assert scanner_script.count('marker_matches_run "$runner_ready"') == 2
assert scanner_script.index('printf \'%s\\n\' "$run_id" > "$scanner_waiting"') < scanner_script.index('marker_matches_run "$runner_ready" && break')
assert 'marker_matches_run "$scanner_consumed" || printf' in scanner_script
assert "grep -E" not in scanner_script
assert 'zap.sh -cmd -autorun "$plan" >"$output_dir/zap-stdout.log" 2>"$output_dir/zap-stderr.log"' in scanner_script
assert 'cp /home/zap/.ZAP/zap.log "$output_dir/zap.log"' in scanner_script
assert 'ulimit -f $((max_artifact_bytes / 512))' in scanner_script
assert 'exit "$status"' in scanner_script
runner_script = (ROOT / "run-active-api-scan.sh").read_text(encoding="utf-8")
assert 'exit "$scan_status"' in runner_script
assert 'preserving ZAP status $scan_status' in runner_script
failed_scan = runner_status(23, 9)
assert failed_scan.returncode == 23
successful_scan_with_diagnostic_failure = runner_status(0, 9)
assert successful_scan_with_diagnostic_failure.returncode == 0
assert "preserving ZAP status 0" in successful_scan_with_diagnostic_failure.stderr
services = compose["services"]
keycloak_networks = {
    "dast-keycloak-app-proxy": "keycloak-proxy",
    "dast-keycloak-bootstrap": "keycloak-bootstrap",
    "dast-contract-collector-keycloak": "dast-contract-collector",
    "dast-api-gateway-preflight-keycloak": "dast-api-gateway-preflight",
    "dast-active-token-keycloak": "dast-active-token-runner",
}
for network, helper in keycloak_networks.items():
    attached = {name for name, service in services.items() if network in service.get("networks", [])}
    assert attached == {"keycloak", helper}, (network, attached)
assert "dast" not in services["keycloak"]["networks"]
for service in ("zap-active", "dast-active-monitor"):
    assert not set(services[service]["networks"]) & set(keycloak_networks)
assert services["dast-active-token-runner"]["networks"] == ["dast-active-token-keycloak"]
for service in ("dast-active-token-runner", "zap-active"):
    assert services[service]["user"] == "1000:1000"
token_volume = compose["volumes"]["dast-active-token"]
assert token_volume["driver_opts"]["type"] == "tmpfs"
assert "uid=1000,gid=1000,mode=0700" in token_volume["driver_opts"]["o"]
output_volume = compose["volumes"]["dast-active-output"]
assert output_volume["driver_opts"]["type"] == "tmpfs"
assert "uid=1000,gid=1000,mode=0700" in output_volume["driver_opts"]["o"]
assert "size=64m" in output_volume["driver_opts"]["o"]
assert sanitizer.MAX_CAPTURE_BYTES == 5 * sanitizer.MAX_ARTIFACT_BYTES
assert "dast-active-output:/zap/output" in services["zap-active"]["volumes"]
assert "dast-active-output:/dast/raw" in services["dast-active-report-sanitizer"]["volumes"]
assert services["dast-active-report-sanitizer"]["network_mode"] == "none"
for service in ("clients-service", "products-service", "payments-service", "news-service"):
    assert not set(services[service]["networks"]) & set(keycloak_networks)
assert "ports" not in services["keycloak"]
assert services["keycloak-proxy"]["networks"]["dast"]["aliases"] == ["keycloak"]
assert services["keycloak"]["networks"]["dast-keycloak-app-proxy"]["aliases"] == ["keycloak-upstream"]
relay = services["keycloak-proxy"]
assert relay["image"] == "nginxinc/nginx-unprivileged@sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0"
assert "user" not in relay  # The pinned image defines its non-root uid/gid 101 user.
assert relay["read_only"] is True
assert relay["security_opt"] == ["no-new-privileges:true"]
assert relay["cap_drop"] == ["ALL"]
assert relay["tmpfs"] == ["/tmp:mode=1777,uid=101,gid=101"]
assert "ports" not in relay
assert relay["healthcheck"]["test"] == ["CMD-SHELL", "wget -q --spider http://127.0.0.1:8181/realms/master"]
issuer_validation_network = "dast-keycloak-issuer-validation"
assert {
    name for name, service in services.items() if issuer_validation_network in service.get("networks", [])
} == {"keycloak-proxy", "dast-keycloak-issuer-validation"}
assert issuer_validation_network not in services["keycloak"]["networks"]
issuer_validator_service = services["dast-keycloak-issuer-validation"]
assert issuer_validator_service["image"] == "conecta-dast-keycloak-jwt-validator:python3.13.15-openssl3.5.7-r0"
assert issuer_validator_service["pull_policy"] == "build"
assert issuer_validator_service["build"] == {"context": "./api", "dockerfile": "Dockerfile.jwt-validator"}
assert issuer_validator_service["user"] == "1000:1000"
assert issuer_validator_service["read_only"] is True
assert issuer_validator_service["tmpfs"] == ["/tmp"]
assert issuer_validator_service["security_opt"] == ["no-new-privileges:true"]
assert issuer_validator_service["cap_drop"] == ["ALL"]
assert services["keycloak"]["environment"]["KC_HOSTNAME"] == "http://keycloak:8181"
assert services["keycloak"]["environment"]["KC_HOSTNAME_STRICT"] == "true"
assert "KC_PROXY_HEADERS" not in services["keycloak"]["environment"]
canonical_realm_url = "http://keycloak:8181/realms/${KEYCLOAK_REALM:?Set KEYCLOAK_REALM after creating the local test realm}"
service_environment = compose["x-service-environment"]
assert service_environment["KEYCLOAK_ISSUER_URI"] == canonical_realm_url
assert service_environment["KEYCLOAK_JWK_SET_URI"] == f"{canonical_realm_url}/protocol/openid-connect/certs"
assert service_environment["KEYCLOAK_TOKEN_URI"] == f"{canonical_realm_url}/protocol/openid-connect/token"
assert services["api-gateway"]["environment"]["KEYCLOAK_EXTERNAL_URI"] == canonical_realm_url
assert services["api-gateway"]["environment"]["KEYCLOAK_INTERNAL_URI"] == canonical_realm_url
proxy_conf = (ROOT / "keycloak" / "proxy.conf").read_text(encoding="utf-8")
assert "proxy_set_header Host keycloak:8181;" in proxy_conf
assert "X-Forwarded-" not in proxy_conf

issuer = "http://keycloak:8181/realms/conecta-seguros-dast-test"
issuer_validator.validate_discovery({
    "issuer": issuer,
    "authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
    "token_endpoint": f"{issuer}/protocol/openid-connect/token",
    "jwks_uri": f"{issuer}/protocol/openid-connect/certs",
}, issuer)
try:
    issuer_validator.validate_discovery({"issuer": issuer, "token_endpoint": "http://keycloak/realms/test/protocol/openid-connect/token"}, issuer)
except issuer_validator.IssuerValidationError:
    pass
else:
    raise AssertionError("non-canonical discovery was accepted")

now = int(time.time())
valid_issuer_claims = {"iss": issuer, "aud": ["account", "clients-service"], "exp": now + 300, "iat": now - 1}
valid_token, valid_jwks = signed_jwt(valid_issuer_claims)
issuer_validator.validate_access_token(valid_token, valid_jwks, issuer, now=now)
invalid_signature, _ = signed_jwt(valid_issuer_claims, tamper=True)
assert_issuer_token_rejected(invalid_signature, valid_jwks, issuer, now)
none_token, _ = signed_jwt(valid_issuer_claims, header={"alg": "none", "kid": "offline-test-key"})
assert_issuer_token_rejected(none_token, valid_jwks, issuer, now)
hs256_token, _ = signed_jwt(valid_issuer_claims, header={"alg": "HS256", "kid": "offline-test-key"})
assert_issuer_token_rejected(hs256_token, valid_jwks, issuer, now)
unknown_kid_token, _ = signed_jwt(valid_issuer_claims, header={"alg": "RS256", "kid": "unknown-key"})
assert_issuer_token_rejected(unknown_kid_token, valid_jwks, issuer, now)
duplicate_kid_jwks = {"keys": [valid_jwks["keys"][0], valid_jwks["keys"][0]]}
assert_issuer_token_rejected(valid_token, duplicate_kid_jwks, issuer, now)
for invalid_claims in (
    {**valid_issuer_claims, "aud": ["account"]},
    {**valid_issuer_claims, "iss": f"{issuer}-other"},
    {**valid_issuer_claims, "exp": now - issuer_validator.CLOCK_SKEW_SECONDS - 1},
    {**valid_issuer_claims, "nbf": now + issuer_validator.CLOCK_SKEW_SECONDS + 1},
    {**valid_issuer_claims, "nbf": "not-a-numeric-date"},
    {**valid_issuer_claims, "nbf": float("nan")},
    {**valid_issuer_claims, "nbf": float("inf")},
    {**valid_issuer_claims, "iat": now + issuer_validator.CLOCK_SKEW_SECONDS + 1},
    {**valid_issuer_claims, "nbf": now + issuer_validator.CLOCK_SKEW_SECONDS + 0.9},
    {**valid_issuer_claims, "iat": now + issuer_validator.CLOCK_SKEW_SECONDS + 0.9},
):
    candidate, candidate_jwks = signed_jwt(invalid_claims)
    assert_issuer_token_rejected(candidate, candidate_jwks, issuer, now)
fractional_boundary_claims = {
    **valid_issuer_claims,
    "exp": now - issuer_validator.CLOCK_SKEW_SECONDS + 0.1,
    "nbf": now + issuer_validator.CLOCK_SKEW_SECONDS,
    "iat": now + issuer_validator.CLOCK_SKEW_SECONDS,
}
fractional_boundary_token, fractional_boundary_jwks = signed_jwt(fractional_boundary_claims)
issuer_validator.validate_access_token(fractional_boundary_token, fractional_boundary_jwks, issuer, now=now)
for invalid_numeric_value in (Decimal("NaN"), Decimal("Infinity"), float("inf"), "123"):
    try:
        issuer_validator.numeric_claim({"nbf": invalid_numeric_value}, "nbf")
    except issuer_validator.IssuerValidationError:
        pass
    else:
        raise AssertionError("non-finite or imprecise NumericDate was accepted")

accepted_claims = {"aud": ["account", "clients-service"], "realm_access": {"roles": ["DAST_READONLY"]}}
decoded_claims = module.decoded_jwt_payload(jwt(accepted_claims))
module.exact_realm_role(decoded_claims, "DAST_READONLY")
module.required_audience(decoded_claims)
for claims in (
    {"realm_access": {"roles": ["DAST_READONLY"]}},
    {"aud": "other-service", "realm_access": {"roles": ["DAST_READONLY"]}},
    {"aud": ["clients-service", 1], "realm_access": {"roles": ["DAST_READONLY"]}},
    {"aud": "clients-service", "realm_access": {"roles": ["DAST_READONLY", "EXTRA"]}},
):
    assert_claims_rejected(claims)


safe = contract()
module.validate_contract(safe, {"eligible_contract_sha256": hashlib.sha256(safe).hexdigest(), "eligible_operations": 40})
assert_rejected(contract("post"), {"eligible_contract_sha256": hashlib.sha256(contract("post")).hexdigest(), "eligible_operations": 40})
assert_rejected(contract(count=39), {"eligible_contract_sha256": hashlib.sha256(contract(count=39)).hexdigest(), "eligible_operations": 39})
assert_rejected(safe, {"eligible_contract_sha256": "0" * 64, "eligible_operations": 40})
out_of_scope = contract().replace(b'"/api/v1/clients/municipios"', b'"/api/v1/payments/municipios"')
assert_rejected(out_of_scope, {"eligible_contract_sha256": hashlib.sha256(out_of_scope).hexdigest(), "eligible_operations": 40})

duplicate_operation_document = {
    "openapi": "3.1.0",
    "paths": {"/api/v1/clients/sedes": {"get": {"operationId": "list"}}},
}
assert readonly_contract.namespace_components(duplicate_operation_document, "clients")["paths"]["/api/v1/clients/sedes"]["get"]["operationId"] == "clients__list"
assert readonly_contract.namespace_components(duplicate_operation_document, "products")["paths"]["/api/v1/clients/sedes"]["get"]["operationId"] == "products__list"

module.PLAN_PATH = ROOT / "zap" / "active-api-scan.template.yaml"
plan_hash, scope_hash = module.validated_plan()
assert len(plan_hash) == len(scope_hash) == 64
approved_plan = module.PLAN_PATH.read_text(encoding="utf-8")
approved_plan_document = yaml.safe_load(approved_plan)
safe_contract = json.loads(safe)
imported_operations = {
    (method.upper(), f"http://api-gateway:8080{path}")
    for path, path_item in safe_contract["paths"].items()
    for method in path_item
}
assert len(imported_operations) == module.EXPECTED_OPERATIONS
openapi_job = next(job for job in approved_plan_document["jobs"] if job.get("type") == "openapi")
active_scan_job = next(job for job in approved_plan_document["jobs"] if job.get("type") == "activeScan")
assert approved_plan_document["jobs"].index(openapi_job) < approved_plan_document["jobs"].index(active_scan_job)
assert openapi_job["parameters"]["context"] == active_scan_job["parameters"]["context"]
assert active_scan_coverage(approved_plan_document, imported_operations) == imported_operations
assert all("url" not in job["parameters"] for job in approved_plan_document["jobs"] if job.get("type") == "activeScan")

# A collection URL is not an imported OpenAPI operation URL and must never become an active target.
invalid_target_plan = yaml.safe_load(approved_plan)
next(job for job in invalid_target_plan["jobs"] if job.get("type") == "activeScan")["parameters"]["url"] = "http://api-gateway:8080/api/v1/"
try:
    active_scan_coverage(invalid_target_plan, imported_operations)
except AssertionError as error:
    assert str(error) == "activeScan target is not an imported contract URL"
else:
    raise AssertionError("non-imported collection URL was accepted as an active target")

single_operation_plan = yaml.safe_load(approved_plan)
next(job for job in single_operation_plan["jobs"] if job.get("type") == "activeScan")["parameters"]["url"] = next(iter(imported_operations))[1]
assert active_scan_coverage(single_operation_plan, imported_operations) < imported_operations

for needle, replacement in (
    ("api-gateway:8080", "other-target:8080"),  # target/context family
    ("conecta-dast-active-gateway", "other-context"),
    ("- id: 6", "- id: 7"),  # rule family
    ("threadPerHost: 1", "threadPerHost: 2"),  # thread/delay/strength family
    ("delayInMs: 1000", "delayInMs: 1"),
    ("defaultStrength: Low", "defaultStrength: High"),
    ("enabled: false\n        allRequests", "enabled: true\n        allRequests"),  # header vector
    ("cookieData:\n        enabled: false", "cookieData:\n        enabled: true"),
    ("postData:\n        enabled: false", "postData:\n        enabled: true"),  # body/post family
    ("multiPartFormData: false", "multiPartFormData: true"),
    ("xml: false", "xml: true"),
    ("json:\n          enabled: false", "json:\n          enabled: true"),
    ("scripts: false", "scripts: true"),
    ("addQueryParam: false", "addQueryParam: true"),
):
    assert_plan_rejected(approved_plan.replace(needle, replacement, 1))

producer_source = MODULE_PATH.read_text(encoding="utf-8")
assert "while not matching_lifecycle(SCANNER_WAITING_PATH, run_id):" in producer_source
assert "Authorized scanner did not request the ephemeral token." not in producer_source

unsafe_output = """Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature
{"password":"correct-horse-battery-staple","access_token":"secret-token"}
X-Api-Key: api-key-value
Cookie: session=value
Set-Cookie: refresh=value
https://example.test/?secret=secret-value&secret_key=another-secret
customer@example.test CC 1020304050 phone +57 300 123 4567
<requestbody>private response body</requestbody>
"""
sanitized = sanitizer.sanitize(unsafe_output)
for forbidden in ("Bearer ey", "correct-horse", "secret-token", "api-key-value", "session=value", "refresh=value", "secret-value", "another-secret", "customer@example.test", "1020304050", "300 123 4567", "private response"):
    assert forbidden not in sanitized, forbidden

with tempfile.TemporaryDirectory() as directory:
    temporary_root = Path(directory)
    module.CONTRACT_DIRECTORY = temporary_root
    source = temporary_root / "clients.openapi.json"
    source.write_bytes(b'{"openapi":"3.1.0"}\n')
    source_hash = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
    assert module.verified_source_hashes({"services": {"clients": {"sha256": source_hash}}}) == {"clients": source_hash}
    source.write_bytes(b"changed")
    try:
        module.verified_source_hashes({"services": {"clients": {"sha256": source_hash}}})
    except module.GuardrailError:
        pass
    else:
        raise AssertionError("changed source contract was accepted")

    output = temporary_root / "active-api-execution.log"
    output.write_text(unsafe_output, encoding="utf-8")
    sanitizer.sanitize_file(output)
    assert "customer@example.test" not in output.read_text(encoding="utf-8")

    raw_output = temporary_root / "zap-stdout.log"
    persisted_output = temporary_root / "active-api-zap-stdout.log"
    raw_output.write_text(unsafe_output, encoding="utf-8")
    sanitizer.publish_sanitized(raw_output, persisted_output)
    assert "correct-horse" not in persisted_output.read_text(encoding="utf-8")

    oversized = temporary_root / "oversized.log"
    oversized.write_bytes(b"x" * sanitizer.MAX_ARTIFACT_BYTES)
    try:
        sanitizer.sanitize_file(oversized)
    except SystemExit:
        pass
    else:
        raise AssertionError("oversized output was accepted")

    raw_directory = temporary_root / "raw"
    report_directory = temporary_root / "reports"
    raw_directory.mkdir()
    report_directory.mkdir()
    for source_name, _, required in sanitizer.ARTIFACTS:
        if required:
            (raw_directory / source_name).write_text(unsafe_output, encoding="utf-8")
    (raw_directory / "active-api-report.html").write_text("safe report", encoding="utf-8")
    errors = sanitizer.publish_existing_artifacts(raw_directory, report_directory)
    assert not errors
    assert (report_directory / "active-api-zap-stdout.log").exists()

    (raw_directory / "zap.log").unlink()
    errors = sanitizer.publish_existing_artifacts(raw_directory, report_directory)
    assert "missing required artifact: zap.log" in errors
    assert (report_directory / "active-api-zap-stderr.log").exists()

    (raw_directory / "zap.log").write_text("safe ZAP log", encoding="utf-8")
    original_publish = sanitizer.publish_sanitized
    sanitizer.publish_sanitized = lambda source, destination: (_ for _ in ()).throw(OSError("simulated copy failure")) if source.name == "zap.log" else original_publish(source, destination)
    try:
        errors = sanitizer.publish_existing_artifacts(raw_directory, report_directory)
    finally:
        sanitizer.publish_sanitized = original_publish
    assert any("could not publish zap.log" in error for error in errors)
    assert (report_directory / "active-api-zap-stdout.log").exists()

    original_artifact_limit = sanitizer.MAX_ARTIFACT_BYTES
    original_capture_limit = sanitizer.MAX_CAPTURE_BYTES
    sanitizer.MAX_ARTIFACT_BYTES = 10
    sanitizer.MAX_CAPTURE_BYTES = 15
    try:
        for source_name, _, _ in sanitizer.ARTIFACTS:
            (raw_directory / source_name).write_bytes(b"safe")
        errors = sanitizer.publish_existing_artifacts(raw_directory, report_directory)
    finally:
        sanitizer.MAX_ARTIFACT_BYTES = original_artifact_limit
        sanitizer.MAX_CAPTURE_BYTES = original_capture_limit
    assert any("aggregate capture reached" in error for error in errors)

    atomic = temporary_root / "atomic.log"
    atomic.write_text("secret=original", encoding="utf-8")
    original_replace = sanitizer.os.replace
    sanitizer.os.replace = lambda source, destination: (_ for _ in ()).throw(OSError("simulated rename failure"))
    try:
        try:
            sanitizer.sanitize_file(atomic)
        except OSError:
            pass
        else:
            raise AssertionError("rename failure was accepted")
    finally:
        sanitizer.os.replace = original_replace
    assert atomic.read_text(encoding="utf-8") == "secret=original"
    assert not list(temporary_root.glob(".atomic.log.*.tmp"))

    lifecycle = temporary_root / "active-api-lifecycle.json"
    original_path = sanitizer.Path
    original_argv = sanitizer.sys.argv
    sanitizer.Path = lambda value: lifecycle if value == "/dast/reports/active-api-lifecycle.json" else original_path(value)
    lifecycle.write_text('{"scan":"not_started"}\n', encoding="utf-8")
    try:
        sanitizer.sys.argv = ["sanitize-active-output.py", str(temporary_root / "missing.log")]
        assert sanitizer.main() == 0
    finally:
        sanitizer.Path = original_path
        sanitizer.sys.argv = original_argv

    token_path = temporary_root / "access.token"
    token_path.write_text("offline-token", encoding="utf-8")
    token_path.chmod(0o600)
    claimed_path = temporary_root / "access.claimed"
    token_path.replace(claimed_path)
    assert not token_path.exists() and claimed_path.read_text(encoding="utf-8") == "offline-token"
    assert stat.S_IMODE(claimed_path.stat().st_mode) == 0o600

    ready_marker = temporary_root / "runner.ready"
    ready_marker.write_text("active-run\n", encoding="ascii")
    assert scanner_marker_matches(scanner_script, ready_marker, "active-run")
    for residual_marker in ("previous-run\n", "foreign-run\n", "active-run\n\n"):
        ready_marker.write_text(residual_marker, encoding="ascii")
        assert not scanner_marker_matches(scanner_script, ready_marker, "active-run"), residual_marker

    consumed_marker = temporary_root / "scanner.consumed"
    for foreign_marker in ("previous-run\n", "foreign-run\n", "active-run\n\n"):
        consumed_marker.write_text(foreign_marker, encoding="ascii")
        assert not scanner_marker_matches(scanner_script, consumed_marker, "active-run"), foreign_marker
print("active DAST guardrails: OK")
