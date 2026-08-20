#!/usr/bin/env python3
"""Offline checks for the inert one-operation News DAST phase."""

from pathlib import Path
import yaml
import runpy
from decimal import Decimal

ROOT = Path(__file__).resolve().parents[1]
collector = (ROOT / "api" / "prepare-news-readonly-contract.py").read_text(encoding="utf-8")
preflight = (ROOT / "api" / "validate-news-gateway-contract.py").read_text(encoding="utf-8")
bootstrap = (ROOT / "keycloak" / "bootstrap.sh").read_text(encoding="utf-8")
active_runner = (ROOT / "api" / "prepare-news-active-token.py").read_text(encoding="utf-8")
plan = yaml.safe_load((ROOT / "zap" / "news-active-api-scan.template.yaml").read_text(encoding="utf-8"))
compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

assert 'PATH = "/api/v1/news/descuentos/procesados/resumen"' in collector
assert 'PERIOD = "2099/12"' in collector and "SECCIONAL_ID = 900001" in collector
assert 'ROLE = "CONSULTA"' in collector
assert 'expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"]' in collector
assert 'DAST_NEWS_CLIENT_ID' in collector and 'DAST_API_CLIENT_ID' not in collector
assert 'CONSULTANT was not forbidden by the gateway/News route' in preflight
assert 'if denied != 403' in preflight and 'if allowed != 200' in preflight
assert 'expected_role, client' in preflight and 'roles") != [expected_role]' in preflight
assert '"DAST_NEWS_CONSULTANT_"' in preflight
assert "validate_news_identity_isolation" in bootstrap
assert bootstrap.index("validate_news_identity_isolation") < bootstrap.index("until keycloak_is_ready")
assert "DAST_NEWS_CLIENT_ID" in bootstrap and "DAST_NEWS_CONSULTANT_CLIENT_ID" in bootstrap
assert "DAST_NEWS_USERNAME" in bootstrap and "DAST_NEWS_CONSULTANT_USERNAME" in bootstrap
assert "DAST_API_CLIENT_ID" in bootstrap and "DAST_API_USERNAME" in bootstrap
assert "I_HAVE_FRESH_NEWS_ACTIVE_DAST_AUTHORIZATION" in active_runner
assert "APPROVED_PLAN_SHA256" in active_runner and "validate_contract" in active_runner
assert "expected_audiences=validator[\"NEWS_REQUIRED_AUDIENCES\"]" in active_runner
assert "scanner.waiting" in active_runner and "scanner.consumed" in active_runner

context = plan["env"]["contexts"][0]
assert context["urls"] == ["http://api-gateway:8080"]
assert context["includePaths"] == ["http://api-gateway:8080/api/v1/news/descuentos/procesados/resumen.*"]
assert any("archivos" in value and "(?!procesados/resumen)" in value for value in context["excludePaths"])
jobs = plan["jobs"]
assert [job["type"] for job in jobs] == ["replacer", "openapi", "activeScan-config", "activeScan-policy", "activeScan", "report"]
assert jobs[1]["enabled"] is False and jobs[4]["enabled"] is False
assert jobs[4]["parameters"]["threadPerHost"] == 1
assert jobs[4]["parameters"]["delayInMs"] == 1000
assert jobs[4]["parameters"]["defaultStrength"] == "Low"
assert jobs[4]["parameters"]["addQueryParam"] is False
assert {rule["id"] for rule in jobs[3]["policyDefinition"]["rules"]} == {6, 40018}
assert jobs[2]["inputVectors"]["postData"]["enabled"] is False
assert jobs[2]["inputVectors"]["httpHeaders"]["enabled"] is False
assert jobs[2]["inputVectors"]["cookieData"]["enabled"] is False
assert "__DAST_NEWS_ACTIVE_TOKEN__" in plan["env"]["vars"]["newsActiveToken"]
services = compose["services"]
assert services["dast-news-contract-collector"]["networks"] == ["dast-news-contract-collector", "dast-news-contract-collector-keycloak"]
assert services["dast-news-gateway-preflight"]["networks"] == ["dast-news-gateway-preflight", "dast-news-gateway-preflight-keycloak"]
assert {name for name, service in services.items() if "dast-news-contract-collector" in service.get("networks", [])} == {"news-service", "dast-news-contract-collector"}
assert {name for name, service in services.items() if "dast-news-gateway-preflight" in service.get("networks", [])} == {"api-gateway", "dast-news-gateway-preflight"}
assert {name for name, service in services.items() if "dast-news-contract-collector-keycloak" in service.get("networks", [])} == {"keycloak", "keycloak-proxy", "dast-news-contract-collector"}
assert {name for name, service in services.items() if "dast-news-gateway-preflight-keycloak" in service.get("networks", [])} == {"keycloak", "keycloak-proxy", "dast-news-gateway-preflight"}
assert services["dast-news-active-token-runner"]["networks"] == ["dast-news-active-token-keycloak"]
assert services["zap-news-active"]["networks"] == ["dast-news-scanner", "dast-news-active-token-bridge"]
assert services["dast-news-active-monitor"]["networks"] == ["dast-news-active-token-bridge"]
assert services["dast-news-active-output-keeper"]["network_mode"] == "none"
assert services["dast-news-active-report-sanitizer"]["network_mode"] == "none"
assert "dast-active-token" not in str(services["dast-news-active-token-runner"])
assert "dast-active-output" not in str(services["zap-news-active"])

validator = runpy.run_path(str(ROOT / "api" / "validate-keycloak-issuer.py"))
claims = {"iss": "issuer", "aud": ["news-service"], "exp": Decimal("200"), "iat": Decimal("100")}
validator["validate_claims"](claims, "issuer", Decimal("150"), expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"])
for audience in (["account", "news-service"], ["news-service", "clients-service"], ["news-service", "news-service"]):
    try:
        validator["validate_claims"]({**claims, "aud": audience}, "issuer", Decimal("150"), expected_audiences=validator["NEWS_REQUIRED_AUDIENCES"])
    except validator["IssuerValidationError"]:
        pass
    else:
        raise AssertionError(f"News audience was incorrectly accepted: {audience}")
print("news DAST guardrails: OK")
