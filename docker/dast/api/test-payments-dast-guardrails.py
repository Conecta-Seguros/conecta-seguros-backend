#!/usr/bin/env python3
"""Offline regression checks for the inert, isolated Payments active DAST phase."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "api" / filename)
    loaded = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(loaded)
    return loaded

runner = module("prepare_payments_active_token", "prepare-payments-active-token.py")
preflight = module("validate_payments_gateway_contract", "validate-payments-gateway-contract.py")
issuer = module("validate_keycloak_issuer", "validate-keycloak-issuer.py")
plan = yaml.safe_load((ROOT / "zap" / "payments-active-api-scan.template.yaml").read_text(encoding="utf-8"))
compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
services = compose["services"]

assert runner.TARGET == "http://api-gateway:8080"
assert runner.PATH == "/api/v1/payments/pagos/search"
assert runner.QUERY == {"page": "0", "size": "10", "sortBy": "fechaPago", "sortDirection": "DESC", "activo": "true"}
assert hashlib.sha256((ROOT / "zap" / "payments-active-api-scan.template.yaml").read_bytes()).hexdigest() == runner.APPROVED_PLAN_SHA256
assert "I_HAVE_FRESH_PAYMENTS_ACTIVE_DAST_AUTHORIZATION" in (ROOT / "run-payments-active-api-scan.sh").read_text(encoding="utf-8")
assert "DAST_PAYMENTS_ACTIVE_RUN_ID" in (ROOT / "zap" / "run-payments-active-api.sh").read_text(encoding="utf-8")
assert "PAYMENTS_REQUIRED_AUDIENCES" in (ROOT / "api" / "prepare-payments-active-token.py").read_text(encoding="utf-8")
assert "PAGOS_CONSULTA" in (ROOT / "api" / "prepare-payments-active-token.py").read_text(encoding="utf-8")
assert "keycloak_json" in (ROOT / "api" / "validate-payments-gateway-contract.py").read_text(encoding="utf-8")
assert issuer.PAYMENTS_REQUIRED_AUDIENCES == frozenset({"payments-service"})

context = plan["env"]["contexts"][0]
approved = "http://api-gateway:8080/api/v1/payments/pagos/search?page=0&size=10&sortBy=fechaPago&sortDirection=DESC&activo=true"
assert context["urls"] == [runner.TARGET]
assert len(context["includePaths"]) == 1 and re.fullmatch(context["includePaths"][0], approved)
assert not any(re.fullmatch(pattern, approved) for pattern in context["excludePaths"]), "an exclusion removes the sole approved Payments GET"
assert any(re.fullmatch(pattern, "http://api-gateway:8080/api/v1/payments/pagos/42") for pattern in context["excludePaths"])
assert any(re.fullmatch(pattern, "http://api-gateway:8080/api/v1/payments/conciliaciones") for pattern in context["excludePaths"])
assert not any(pattern == "http://api-gateway:8080/.*" for pattern in context["excludePaths"])
jobs = plan["jobs"]
assert [job["type"] for job in jobs] == ["replacer", "openapi", "activeScan-config", "activeScan-policy", "activeScan", "report"]
assert jobs[1]["enabled"] is False and jobs[4]["enabled"] is False
assert jobs[4]["parameters"]["threadPerHost"] == 1 and jobs[4]["parameters"]["delayInMs"] == 1000
assert jobs[4]["parameters"]["defaultStrength"] == "Low" and jobs[4]["parameters"]["addQueryParam"] is False
assert jobs[2]["parameters"]["maxAlertsPerRule"] == 3
assert jobs[4]["parameters"]["maxAlertsPerRule"] == 3
assert {rule["id"] for rule in jobs[3]["policyDefinition"]["rules"]} == {6, 40018}
vectors = jobs[2]["inputVectors"]
assert vectors["postData"]["enabled"] is False and vectors["httpHeaders"]["enabled"] is False and vectors["cookieData"]["enabled"] is False and vectors["scripts"] is False
assert jobs[-1]["parameters"]["reportFile"] == "payments-active-api-report.html"

with tempfile.TemporaryDirectory() as directory:
    immutable_plan = Path(directory) / "payments-active-api-scan.template.yaml"
    immutable_plan.write_bytes((ROOT / "zap" / "payments-active-api-scan.template.yaml").read_bytes())
    runner.PLAN = immutable_plan
    assert runner.validate_plan() == runner.APPROVED_PLAN_SHA256
    immutable_plan.write_text(immutable_plan.read_text(encoding="utf-8").replace("maxAlertsPerRule: 3", "maxAlertsPerRule: 4"), encoding="utf-8")
    try: runner.validate_plan()
    except runner.Blocked: pass
    else: raise AssertionError("Payments immutable plan guard accepted a changed alert limit")

assert services["dast-payments-contract-collector"]["network_mode"] == "none"
payments_collector_service = services["dast-payments-contract-collector"]
assert payments_collector_service["user"] == "1000:1000"
assert payments_collector_service["volumes"] == ["./api:/dast/api:ro", "./reports:/dast/reports"]
assert payments_collector_service["read_only"] is True
assert payments_collector_service["tmpfs"] == ["/tmp"]
reports_setup = ROOT / "prepare-reports-directory.sh"
reports_setup_source = reports_setup.read_text(encoding="utf-8")
assert "required_uid=1000" in reports_setup_source and "required_gid=1000" in reports_setup_source
assert "mode 0700" in reports_setup_source and "must not be a symlink" in reports_setup_source
assert "sudo install -d -o $required_uid -g $required_gid -m 0700 $reports_dir" in reports_setup_source
assert 'OUTPUT.mkdir(parents=True, exist_ok=True)' in (ROOT / "api" / "prepare-payments-readonly-contract.py").read_text(encoding="utf-8")
payments_preflight_service = services["dast-payments-gateway-preflight"]
assert payments_preflight_service["image"] == "conecta-dast-keycloak-jwt-validator:python3.13.15-openssl3.5.7-r0"
assert payments_preflight_service["pull_policy"] == "build"
assert payments_preflight_service["build"] == {"context": "./api", "dockerfile": "Dockerfile.jwt-validator"}
assert payments_preflight_service["user"] == "1000:1000"
assert payments_preflight_service["read_only"] is True
assert payments_preflight_service["tmpfs"] == ["/tmp"]
assert payments_preflight_service["volumes"] == ["./api:/dast/api:ro", "./reports:/dast/reports:ro"]
assert payments_preflight_service["security_opt"] == ["no-new-privileges:true"]
assert payments_preflight_service["cap_drop"] == ["ALL"]
assert payments_preflight_service["networks"] == ["dast-payments-gateway-preflight", "dast-payments-gateway-preflight-keycloak"]
assert {name for name, service in services.items() if "dast-payments-gateway-preflight" in service.get("networks", [])} == {"api-gateway", "dast-payments-gateway-preflight"}
assert {name for name, service in services.items() if "dast-payments-gateway-preflight-keycloak" in service.get("networks", [])} == {"keycloak", "dast-payments-gateway-preflight"}
validator_dockerfile = (ROOT / "api" / "Dockerfile.jwt-validator").read_text(encoding="utf-8")
preflight_source = (ROOT / "api" / "validate-payments-gateway-contract.py").read_text(encoding="utf-8")
assert "FROM python@sha256:" in validator_dockerfile
assert "openssl=3.5.7-r0" in validator_dockerfile
assert 'expected_audiences=validator["PAYMENTS_REQUIRED_AUDIENCES"]' in preflight_source
assert 'claims.get("realm_access", {}).get("roles") != [expected_role]' in preflight_source
assert issuer.PAYMENTS_REQUIRED_AUDIENCES == frozenset({"payments-service"})
assert services["dast-payments-active-token-runner"]["networks"] == ["dast-payments-active-token-keycloak"]
assert {name for name, service in services.items() if "dast-payments-active-token-keycloak" in service.get("networks", [])} == {"keycloak", "dast-payments-active-token-runner"}
assert services["zap-payments-active"]["networks"] == ["dast-payments-scanner", "dast-payments-active-token-bridge"]
assert services["dast-payments-active-monitor"]["networks"] == ["dast-payments-active-token-bridge"]
assert services["dast-payments-active-output-keeper"]["network_mode"] == "none"
assert services["dast-payments-active-report-sanitizer"]["network_mode"] == "none"
for service in ("dast-payments-active-token-runner", "zap-payments-active", "dast-payments-active-monitor", "dast-payments-active-output-keeper", "dast-payments-active-report-sanitizer"):
    assert "dast-active-" not in str(services[service]) and "dast-news-active-" not in str(services[service])
for volume in ("dast-payments-active-token", "dast-payments-active-control", "dast-payments-active-output"):
    assert compose["volumes"][volume]["driver_opts"]["type"] == "tmpfs"
    assert "mode=0700" in compose["volumes"][volume]["driver_opts"]["o"]

with tempfile.TemporaryDirectory() as directory:
    setup_root = Path(directory) / "dast"
    setup_root.mkdir()
    setup = setup_root / "prepare-reports-directory.sh"
    setup.write_bytes(reports_setup.read_bytes())
    setup.chmod(0o755)
    result = subprocess.run(["/bin/sh", str(setup)], text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    reports = setup_root / "reports"
    assert reports.is_dir() and reports.stat().st_uid == 1000 and reports.stat().st_gid == 1000
    assert reports.stat().st_mode & 0o777 == 0o700

with tempfile.TemporaryDirectory() as directory:
    setup_root = Path(directory) / "dast"
    setup_root.mkdir()
    setup = setup_root / "prepare-reports-directory.sh"
    setup.write_bytes(reports_setup.read_bytes())
    setup.chmod(0o755)
    reports = setup_root / "reports"
    reports.mkdir(mode=0o700)
    fake_bin = Path(directory) / "bin"
    fake_bin.mkdir()
    (fake_bin / "stat").write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-c\" ] && [ \"$2\" = \"%u:%g\" ]; then\n"
        "  printf '%s\\n' '999:1000'\n"
        "else\n"
        f"  exec {shutil.which('stat')} \"$@\"\n"
        "fi\n",
        encoding="utf-8",
    )
    (fake_bin / "stat").chmod(0o755)
    result = subprocess.run(
        ["/bin/sh", str(setup)],
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "is 999:1000 mode 700; require UID/GID 1000:1000 mode 0700" in result.stderr

with tempfile.TemporaryDirectory() as directory:
    setup_root = Path(directory) / "dast"
    setup_root.mkdir()
    setup = setup_root / "prepare-reports-directory.sh"
    setup.write_bytes(reports_setup.read_bytes())
    setup.chmod(0o755)
    reports = setup_root / "reports"
    reports.mkdir(mode=0o755)
    result = subprocess.run(["/bin/sh", str(setup)], text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "mode 755; require UID/GID 1000:1000 mode 0700" in result.stderr

with tempfile.TemporaryDirectory() as directory:
    setup_root = Path(directory) / "dast"
    setup_root.mkdir()
    setup = setup_root / "prepare-reports-directory.sh"
    setup.write_bytes(reports_setup.read_bytes())
    setup.chmod(0o755)
    target = Path(directory) / "reports-target"
    target.mkdir()
    (setup_root / "reports").symlink_to(target, target_is_directory=True)
    result = subprocess.run(["/bin/sh", str(setup)], text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "must not be a symlink" in result.stderr

contract = {"openapi": "3.1.0", "servers": [{"url": runner.TARGET}], "paths": {runner.PATH: {"get": {"parameters": [{"name": name, "in": "query", "required": True, "schema": {"const": int(value) if value.isdigit() else value == "true" if value in {"true", "false"} else value}} for name, value in runner.QUERY.items()]}}}}
payload = json.dumps(contract, sort_keys=True).encode()
manifest = {"eligible_contract_sha256": hashlib.sha256(payload).hexdigest(), "eligible_operations": 1, "method": "GET", "url": approved}
preflight.validate_contract(payload, manifest)
for mutation in (("servers", [{"url": "http://payments-service:8035"}]), ("paths", {runner.PATH: {"post": {}}}), ("paths", {runner.PATH: {"get": {"parameters": []}}})):
    candidate = dict(contract); candidate[mutation[0]] = mutation[1]; changed = json.dumps(candidate, sort_keys=True).encode()
    try: preflight.validate_contract(changed, {**manifest, "eligible_contract_sha256": hashlib.sha256(changed).hexdigest()})
    except RuntimeError: pass
    else: raise AssertionError(f"unsafe Payments contract mutation was accepted: {mutation[0]}")

bootstrap = ROOT / "keycloak" / "bootstrap.sh"
bootstrap_source = bootstrap.read_text(encoding="utf-8")
assert '"clientAuthenticatorType":"client-secret"' in bootstrap_source
assert '-s clientAuthenticatorType=client-secret' in bootstrap_source
assert '"clients/$client_id_value/client-secret"' in bootstrap_source
assert '-s "value=$secret"' in bootstrap_source
bootstrap_environment = {
    "KEYCLOAK_URL": "http://keycloak:8181", "KEYCLOAK_ADMIN_USERNAME": "admin", "KEYCLOAK_ADMIN_PASSWORD": "secret",
    "KEYCLOAK_REALM": "conecta-seguros-dast-test", "KEYCLOAK_CLIENT_ID": "gateway-client", "KEYCLOAK_CLIENT_SECRET": "secret",
    "CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET": "secret", "DAST_API_CLIENT_ID": "api-client", "DAST_API_CLIENT_SECRET": "secret",
    "DAST_API_USERNAME": "api-user", "DAST_API_PASSWORD": "secret", "DAST_API_REALM_ROLE": "CONSULTA",
    "DAST_NEWS_CLIENT_ID": "news-client", "DAST_NEWS_CLIENT_SECRET": "secret", "DAST_NEWS_USERNAME": "news-user", "DAST_NEWS_PASSWORD": "secret",
    "DAST_NEWS_CONSULTANT_CLIENT_ID": "news-consultant-client", "DAST_NEWS_CONSULTANT_CLIENT_SECRET": "secret", "DAST_NEWS_CONSULTANT_USERNAME": "news-consultant-user", "DAST_NEWS_CONSULTANT_PASSWORD": "secret",
    "DAST_PAYMENTS_CLIENT_ID": "payments-client", "DAST_PAYMENTS_CLIENT_SECRET": "secret", "DAST_PAYMENTS_USERNAME": "payments-user", "DAST_PAYMENTS_PASSWORD": "secret",
    "DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID": "payments-nonfinancial-client", "DAST_PAYMENTS_NONFINANCIAL_CLIENT_SECRET": "secret", "DAST_PAYMENTS_NONFINANCIAL_USERNAME": "payments-nonfinancial-user", "DAST_PAYMENTS_NONFINANCIAL_PASSWORD": "secret",
    "DAST_GATEWAY_PORT": "18080", "DAST_REALM_MANAGEMENT_TOKEN": "a" * 64, "KEYCLOAK_HEALTH_HOST": "127.0.0.1", "KEYCLOAK_HEALTH_PORT": "1",
}

for variable in ("DAST_PAYMENTS_CLIENT_ID", "DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID", "DAST_PAYMENTS_USERNAME", "DAST_PAYMENTS_NONFINANCIAL_USERNAME"):
    rejected = {**bootstrap_environment, variable: ""}
    result = subprocess.run(["/bin/sh", str(bootstrap)], env={**os.environ, **rejected}, text=True, capture_output=True, check=False)
    assert result.returncode != 0 and "Missing completed local value" in result.stderr

collision_cases = [
    ("DAST_PAYMENTS_CLIENT_ID", "DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID"),
    ("DAST_PAYMENTS_USERNAME", "DAST_PAYMENTS_NONFINANCIAL_USERNAME"),
]
for payments_variable in ("DAST_PAYMENTS_CLIENT_ID", "DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID"):
    collision_cases.extend((payments_variable, existing_variable) for existing_variable in ("DAST_API_CLIENT_ID", "DAST_NEWS_CLIENT_ID", "DAST_NEWS_CONSULTANT_CLIENT_ID"))
for payments_variable in ("DAST_PAYMENTS_USERNAME", "DAST_PAYMENTS_NONFINANCIAL_USERNAME"):
    collision_cases.extend((payments_variable, existing_variable) for existing_variable in ("DAST_API_USERNAME", "DAST_NEWS_USERNAME", "DAST_NEWS_CONSULTANT_USERNAME"))

for variable, collision_with in collision_cases:
    rejected = {**bootstrap_environment, variable: bootstrap_environment[collision_with]}
    result = subprocess.run(["/bin/sh", str(bootstrap)], env={**os.environ, **rejected}, text=True, capture_output=True, check=False)
    assert result.returncode != 0 and "Payments DAST" in result.stderr
    assert "health endpoint" not in result.stderr

print("payments DAST guardrails: OK")
