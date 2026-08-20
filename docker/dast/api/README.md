# Authenticated read-only contract preparation

`prepare-readonly-contract.py` is a consent-gated **contract collector**, not a scanner or API
preflight. It runs on the dedicated internal `dast-contract-collector` network, which contains
only Keycloak, the collector, and the four service document endpoints. It has no gateway/scanner
network attachment and never invokes the gateway. Its explicit URL allowlist is limited to the
Keycloak token endpoint and the four `/v3/api-docs` endpoints. It receives credentials through
Compose environment variables and never writes credentials, access tokens, or decoded token claims
to disk or stdout.

It requests one Keycloak token and the four allowlisted service OpenAPI documents, at most once per
second. It requires `realm_access.roles` to equal exactly the configured realm role. A 4xx fails
immediately. A 5xx is recorded and collection continues only to establish whether there are three
consecutive 5xx responses; the third consecutive 5xx stops immediately, and any earlier 5xx still
makes the incomplete collection fail after the remaining reads. This is a read-only collection
rule, not an API scan.

Only OpenAPI `3.1.0` source documents are accepted and the generated contract remains `3.1.0`;
there is no implicit downgrade or mixed-version component graph. The contract targets the internal
gateway but allowlists only GET/HEAD operations for clients reference data and non-policy product
data. Payments, policies, renewals, schedulers, files, discounts, admin, actuator, and Eureka
cannot enter the contract. Component names are prefixed per service while references are rewritten,
so equal schema names cannot silently collide in the merged document. The manifest records SHA-256
hashes for every source and the eligible contract. Outputs belong under the ignored
`docker/dast/reports/api-contracts/` directory and must be reviewed freshly before any separately
authorized scan.

`validate-gateway-contract.py` is the distinct gateway-only API preflight. It reads the captured
contract and manifest, verifies the contract hash and GET/HEAD-only structure offline, obtains a
token, then makes exactly one GET authorization probe through `api-gateway:8080`. It is attached
only to the normal internal DAST network and has no direct service-document URLs. Its token and
gateway probe share the one-request-per-second limit. It is not ZAP and never invokes every
operation in the contract.

`prepare-active-token.py` is a separate active-scan gate, not ZAP. It refuses to contact Keycloak
without `DAST_ACTIVE_CONSENT=I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION`, validates the manifest hash,
the gateway target, OpenAPI 3.1.0, exactly 40 operations, and GET/HEAD-only methods, then verifies
the token's exact one-role claim. It writes the token only to the RAM-only `dast-active-token`
volume for the scanner to delete before ZAP starts. `monitor-active-scan.py` has neither Keycloak
nor gateway network access; it polls ZAP history over the isolated token bridge and requests ZAP
shutdown at three consecutive gateway 5xx responses. Neither script prints credentials or tokens.

`validate-keycloak-issuer.py` is a separately consented, relay-only runtime proof. It fetches the
canonical discovery document and its `jwks_uri`, then validates the acquired access token
cryptographically with the runtime image's OpenSSL command. The only accepted algorithm is `RS256`;
`none`, unsupported algorithms, a missing/ambiguous `kid`, an unusable JWK, or an invalid signature
block the proof. After signature verification it requires the canonical issuer, an audience that
includes `clients-service`, and numeric `exp` and `iat` claims. `nbf` is optional, as permitted by
JWT/Keycloak; when present, it must be a finite NumericDate. A documented 60-second clock skew
applies consistently: expiration is rejected after the skew window, while future `nbf` and `iat`
values are rejected beyond it. Its sanitized evidence contains only verification booleans,
the canonical issuer, and the required audience—never the bearer token or decoded claims.

`prepare-news-readonly-contract.py` and `validate-news-gateway-contract.py` are a separate
one-operation News phase. They use distinct `DAST_NEWS_*` clients and synthetic identities, verify
the RS256 signature, canonical issuer, and `news-service` audience with the same validator, and
require exactly `CONSULTA` or exactly `CONSULTANT` as applicable. The preflight requires the
`CONSULTANT` request to receive 403 through the gateway before the `CONSULTA` request may require
200. Both scripts are 1 RPS, retain no tokens or response bodies, and are not scanners.
