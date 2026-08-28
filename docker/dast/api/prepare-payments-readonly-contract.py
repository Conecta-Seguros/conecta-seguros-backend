#!/usr/bin/env python3
"""Capture the sole approved Payments GET contract; this is not a scanner."""
import hashlib, json, os, sys
from pathlib import Path

CONSENT = "I_HAVE_FRESH_PAYMENTS_READONLY_DAST_AUTHORIZATION"
OUTPUT = Path("/dast/reports/payments-api-contract")
PATH = "/api/v1/payments/pagos/search"
URL = "http://api-gateway:8080" + PATH + "?page=0&size=10&sortBy=fechaPago&sortDirection=DESC&activo=true"

def blocked(message):
    print(json.dumps({"payments_contract": "blocked", "reason": message}, sort_keys=True), file=sys.stderr)
    raise SystemExit(1)

if os.environ.get("DAST_PAYMENTS_READONLY_CONSENT") != CONSENT:
    blocked("Payments contract preparation requires fresh specific consent; no request was sent.")

# The gateway intentionally has no OpenAPI aggregation. This local static contract is deliberately
# one operation, GET-only, and contains no financial identifiers, exports, reconciliations, or mutations.
contract = {"openapi":"3.1.0","info":{"title":"Conecta approved Payments DAST contract","version":"generated"},"servers":[{"url":"http://api-gateway:8080"}],"paths":{PATH:{"get":{"operationId":"payments__searchPagos","parameters":[{"name":"page","in":"query","required":True,"schema":{"type":"integer","const":0}},{"name":"size","in":"query","required":True,"schema":{"type":"integer","const":10}},{"name":"sortBy","in":"query","required":True,"schema":{"type":"string","const":"fechaPago"}},{"name":"sortDirection","in":"query","required":True,"schema":{"type":"string","const":"DESC"}},{"name":"activo","in":"query","required":True,"schema":{"type":"boolean","const":True}}],"responses":{"200":{"description":"Authorized synthetic empty page"},"403":{"description":"Forbidden"}}}}}}
content = (json.dumps(contract, sort_keys=True, separators=(",", ":")) + "\n").encode()
OUTPUT.mkdir(parents=True, exist_ok=True)
(OUTPUT / "eligible-openapi.json").write_bytes(content)
(OUTPUT / "manifest.json").write_text(json.dumps({"eligible_contract_sha256": hashlib.sha256(content).hexdigest(), "eligible_operations": 1, "method": "GET", "url": URL}, sort_keys=True) + "\n")
print(json.dumps({"eligible_operations": 1, "payments_contract": "prepared", "scanner": False}, sort_keys=True))
