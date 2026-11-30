# Isolated local DAST environment

This Compose project is separate from `docker/docker-compose.yml`. It binds only the gateway to
`127.0.0.1`; PostgreSQL, Redis, Keycloak, Eureka, the microservices, and ZAP have no host ports.
It does not use K3s or any production resource.

Each business service and its PostgreSQL server share a dedicated internal data network. Database
servers do not join the shared application network, so another service cannot resolve or reach
them. The services still share the application network for required gateway, Eureka, Keycloak, and
Redis communication. Keycloak has an equivalent dedicated database network. Business services reach
it only through an internal relay on the application network; they do not join any Keycloak network.

## Phase 0: prepare local secrets and synthetic identity data

```bash
cp docker/dast/.env.example docker/dast/.env
chmod 600 docker/dast/.env
```

Replace every `CHANGE_ME` value with a unique local secret. Generate each one with
`openssl rand -hex 32`; do **not** use Base64 for `EUREKA_PASSWORD`. That value is interpolated
without URL encoding into an Eureka Basic Auth URL, while hexadecimal output contains only URL-safe
characters. Do not copy `docker/.env`, production values, realm exports, tokens, or client secrets.

For each database, set a distinct application username/password and a distinct
`*_DB_ADMIN_PASSWORD`. The admin password exists only inside its PostgreSQL container during
initialization; the service receives only its non-superuser application credentials. Initialization
makes the application role the owner of its single database so Flyway can create its schema, while
prohibiting role/database administration and revoking default public database/schema access.
Never reuse any database username or password. The PostgreSQL initialization script is applied only
to a new data volume.

The internal `keycloak-bootstrap` job provisions the local realm, gateway client, internal service
client, and one synthetic least-privilege DAST account from `docker/dast/.env`. Read and complete
[keycloak/README.md](keycloak/README.md) before starting the topology. Keycloak has no host port by
design: its admin console and browser login flow are unavailable from the host, and no temporary
port override is included here.

## Phase 1: validate without starting containers

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml config --quiet
```

This is a syntax/interpolation check only. It does not create, start, contact, or scan containers.

Before a collector or report sanitizer writes to the ignored host bind mount, prepare it for the
fixed non-root runtime identity (UID/GID `1000:1000`):

```bash
sh docker/dast/prepare-reports-directory.sh
```

The directory must be owned by `1000:1000` with mode `0700`. This permits the non-root helpers to
publish only their generated contracts and sanitized reports, while keeping other host users out.
If an earlier Docker run created it as root, repair it explicitly on the host; do not run a helper
as root or make the bind mount group/world-writable:

```bash
sudo install -d -o 1000 -g 1000 -m 0700 docker/dast/reports
```

## Phase 2: build and start the isolated topology

After authorization to operate Docker locally:

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml up --build --wait
```

The gateway is then available only at `http://127.0.0.1:18080` unless `DAST_GATEWAY_PORT` changes.
Wait for all health checks before proceeding. The topology intentionally uses empty DAST databases;
do not load production data. Flyway clean remains disabled by the service production profiles.

### Keycloak canonical issuer proof

Keycloak 26 uses the explicit hostname:v2 value `http://keycloak:8181` with strict hostname
resolution. The internal relay preserves that exact `Host` header, including port. It does not send
or enable proxy headers, so Keycloak does not trust caller-controlled forwarded headers. This keeps
the issuer, discovery URLs, JWK set URL, and token endpoint consistent with the service settings.

The relay uses the pinned `nginxinc/nginx-unprivileged` image, whose configured runtime identity is
UID/GID `101`. Its PID and temporary Nginx paths are under a UID/GID-101-owned `/tmp` tmpfs, so it
does not need an entrypoint `chown`. The relay remains non-root with a read-only root filesystem,
`cap_drop: [ALL]`, and `no-new-privileges`; it has no host port and remains limited to its existing
internal application, upstream, and issuer-validation networks. Do not replace this with the
standard Nginx image, run it as root, or add `CAP_CHOWN`.

After separately authorizing this local, non-scanner runtime proof, run:

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  build dast-keycloak-issuer-validation

DAST_ISSUER_VALIDATION_CONSENT=I_HAVE_FRESH_KEYCLOAK_ISSUER_VALIDATION_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-keycloak-issuer-validation run --rm dast-keycloak-issuer-validation
```

It verifies discovery `issuer`, authorization, token, and JWK endpoints, then verifies one
synthetic-account JWT **cryptographically through the relay** against the discovered `jwks_uri`.
The proof accepts only RS256 and a uniquely selected `kid`, rejects `none`, verifies the signature,
and requires the canonical issuer, audience `clients-service`, and `exp`/`nbf`/`iat` with an explicit
60-second clock-skew tolerance. It emits only sanitized verification evidence, never a token or
decoded claims. It never starts ZAP and is attached only to its relay-validation helper network.

The validator image is built locally as
`conecta-dast-keycloak-jwt-validator:python3.13.15-openssl3.5.7-r0`. Its Dockerfile pins the
Python 3.13.15 Alpine base image to
`sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d` and installs only
`openssl=3.5.7-r0` (with its version-locked Alpine `libssl3` and `libcrypto3` dependencies). The
Compose uses `pull_policy: build`, so it rebuilds this local image rather than pulling a mutable
validator tag. The build fails if that exact package is unavailable; do not replace the signature check with JWT
payload decoding. The image declares UID/GID `1000:1000`; Compose additionally enforces that user,
the read-only filesystem, `/tmp` tmpfs, `cap_drop: [ALL]`, and `no-new-privileges`. It contains no
copied source, credentials, tokens, or other secrets; source remains a read-only bind mount and
credentials are supplied only from ignored `docker/dast/.env` at runtime.

### Recreating database volumes after this isolation change

Existing DAST database volumes were initialized with the former shared role and cannot acquire the
new roles automatically. With the stack stopped and after confirming that the volumes contain only
disposable synthetic local data, remove **only** the five named DAST database volumes, then start
the stack again:

```bash
docker volume rm \
  conecta_dast_clients_db_data conecta_dast_products_db_data \
  conecta_dast_payments_db_data conecta_dast_news_db_data \
  conecta_dast_keycloak_db_data
```

Do not run this command against any non-DAST volume. It destroys the local Keycloak realm and all
local DAST database contents; `keycloak-bootstrap` recreates only the synthetic local realm.

### Isolation checks without ZAP or real data

After `up --build --wait`, verify every business service is healthy and inspect its network
attachments. For example, the clients service must appear only on `conecta_dast_network` and
`conecta_dast_clients_db_network`; `products-db` must not appear on either clients network.

```bash
docker inspect conecta-dast-clients-service-1 conecta-dast-products-db-1
```

Compose-generated container names can vary, so use `docker compose ... ps` to obtain the exact
names. A stronger synthetic check is to run a disposable PostgreSQL client on a service's dedicated
network using that service's application credentials: it should connect to its own `*-db` host, and
the other database hostnames must not resolve because their networks are not shared. Do not put
passwords in shell history; use a temporary local environment file and remove it afterward. These
checks must not enable the `zap-baseline` profile.

## Phase 3: default ZAP baseline (passive)

The only executable ZAP profile is an **unauthenticated passive baseline**. Its dedicated internal
scanner network contains only ZAP and the gateway, so it has no network path to a microservice. It is not an
authenticated API audit and must not be reported as one: it contains no credentials or Authorization
headers, and protected API routes can return `401`/redirects. It crawls with one thread, never
submits forms, limits depth and duration, runs passive rules only, and scopes requests to the
internal gateway DNS name. It excludes payments, policy renewal/reactivation/scheduler paths, file
upload and discount processing paths, actuator, and Eureka. There is no `activeScan` job in this
profile.

The baseline has an explicit local-consent gate. Authorization must be provided in the shell for
each run, rather than saved in `.env`:

```bash
DAST_BASELINE_CONSENT=I_HAVE_LOCAL_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile zap-baseline run --rm zap-baseline
```

The value confirms authorization to passively crawl the isolated local gateway only. Any other
value stops before ZAP starts. It does not authorize active, authenticated, API, remote, K3s, or
production testing.

The report is written to `docker/dast/reports/baseline-report.html`, which is ignored by Git.
Review it locally, remove it after the approved retention period, and never commit it. The baseline
plan contains no credentials or Authorization headers. Keep it unauthenticated and use only
synthetic data so reports cannot persist tokens or PII.

## Phase 4: authenticated read-only API contract preparation

Contract collection and API preflight are deliberately separate. Neither is ZAP or executes an API
or active scan. `dast-contract-collector` is explicitly a **non-scanner**: it is attached to one
dedicated internal collector network with the four service documentation endpoints and a separate
collector-and-Keycloak-only internal network. It cannot reach the gateway or any scanner network.
It retrieves the OpenAPI 3.1.0 documents and
records their hashes, then produces a hashed OpenAPI 3.1.0 eligible gateway contract containing
only explicit `GET`/`HEAD` allowlisted operations. No OpenAPI 3.1 components are placed beneath a
3.0 document.

Payments, all policy routes (including renewal and scheduler paths), files, discounts,
administration, actuator, and Eureka are excluded. The generated gateway server is
`http://api-gateway:8080`. The collector's service addresses exist only in its isolated source
allowlist because the gateway has no `/v3/api-docs` aggregation route; no scanner or API preflight
can access them. Every collector request, including the token request, is separated by at least one
second. A 4xx fails immediately; a 5xx is recorded, the third consecutive 5xx stops immediately,
and any earlier 5xx still makes collection fail closed after the remaining source reads.

Run it only when a fresh authorization specifically covers this read-only preflight:

```bash
DAST_API_READONLY_CONSENT=I_HAVE_FRESH_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-contract-collector run --rm dast-contract-collector
```

Generated documents, hashes, and sanitized evidence are written under
`docker/dast/reports/api-contracts/` and are ignored by Git. A failed token, missing role, missing
OpenAPI endpoint, invalid document, or sustained 5xx response is a blocker: do not create a
replacement token, broaden the role, or enable any scan.

Only after a successful collection, the distinct `dast-api-gateway-preflight` profile reads that
captured artifact, verifies its hash and GET/HEAD-only structure locally, obtains a token, verifies
the exact one-role claim, and sends one fixed `GET /api/v1/clients/municipios` through
`api-gateway:8080`. Its gateway network
has no direct service-document URL or network path, while its separate Keycloak network contains only
Keycloak and the preflight helper. The token and probe are
rate-limited to one request per second; any non-200 probe blocks the workflow.

```bash
DAST_API_READONLY_CONSENT=I_HAVE_FRESH_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-api-gateway-preflight run --rm dast-api-gateway-preflight
```

## Phase 5: separately consented authenticated active API pass

## Phase 4.2: Payments search contract preparation (no scan)

This isolated contract is exactly `GET /api/v1/payments/pagos/search?page=0&size=10&sortBy=fechaPago&sortDirection=DESC&activo=true`.
Bootstrap creates separate synthetic identities and clients with the exact `PAGOS_CONSULTA` role and
`payments-service` audience; a separate nonfinancial `CONSULTANT` identity is used only to require
403 before the authorized 200 proof. Before it waits for, authenticates to, or mutates Keycloak, it
rejects empty Payments IDs/accounts, Payments-to-Payments collisions, and reuse of general DAST API
or News IDs/accounts. The collector is offline and non-scanning. The preflight reaches only Keycloak
and the gateway, at 1 RPS, and never calls a service directly.

```bash
sh docker/dast/prepare-reports-directory.sh && \
  DAST_PAYMENTS_READONLY_CONSENT=I_HAVE_FRESH_PAYMENTS_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-payments-contract-collector run --rm dast-payments-contract-collector
```

The gateway-only preflight validates the SHA-256 receipt, exact server
`http://api-gateway:8080`, exactly one `GET`, exact path, and every required fixed query value
before it requests either gateway probe. It cryptographically verifies canonical issuer, signature,
the immutable audience set `{payments-service}`, and exact roles: `CONSULTANT` must receive 403,
then `PAGOS_CONSULTA` must receive 200. Every Keycloak and gateway request is limited to 1 RPS;
the helper has no direct Payments-service route.

```bash
DAST_PAYMENTS_READONLY_CONSENT=I_HAVE_FRESH_PAYMENTS_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-payments-gateway-preflight run --rm dast-payments-gateway-preflight
```

`zap/payments-active-api-scan.template.yaml` is an auditable, inert Payments-only plan. Its sole
include is the fixed search GET; a narrow negative-lookahead exclusion removes every other Payments
route but cannot match that included URL. The offline regression test proves this explicitly. The
plan has one thread, 1 RPS, Low strength, rules 6/40018 only, a three-alert-per-rule maximum, and no
body/header/cookie/script, added-query, mutation, or prohibited vectors.

The dedicated Payments active pipeline has fresh Payments-only consent and run ID, immutable
contract/plan hash receipt, a cryptographically validated exact-role/audience token producer, a
Payments-only tmpfs token bridge, gateway-only scanner, 3x5xx monitor, RAM-only output keeper,
networkless sanitizer, and cleanup. It shares no credential, consent, token/control/output volume,
report filename, or service profile with general or News pipelines.

Do not execute the following without separately recorded authorization:

```bash
DAST_PAYMENTS_ACTIVE_CONSENT=I_HAVE_FRESH_PAYMENTS_ACTIVE_DAST_AUTHORIZATION \
  sh docker/dast/run-payments-active-api-scan.sh
```

## Phase 4.1: News summary contract preparation (no scan)

This isolated phase is separate from the clients/products contract. It creates exactly one News
operation: `GET /api/v1/news/descuentos/procesados/resumen?periodo=2099/12&seccionalId=900001`.
The period and positive seccional identifier are synthetic and future-oriented; empty DAST data is
expected and no fixtures are loaded. Files, cédulas, errors, previews, mutable discounts,
processing, payments, reports, admin, actuator, and Eureka remain excluded.

Keycloak bootstrap creates two new synthetic News-only clients and identities: the authorized account
has exactly `CONSULTA`; a separate `CONSULTANT` account exists only for the negative proof. Neither
reuses or changes the clients/products DAST identity or audience. Before Keycloak is contacted or a
realm can be mutated, bootstrap rejects empty IDs/accounts, News-to-News collisions, and collisions
with `DAST_API_CLIENT_ID` or `DAST_API_USERNAME`.

The gateway does not expose an OpenAPI aggregation endpoint. Consequently, the News collector is
explicitly an **offline contract exporter**, not scanner or gateway traffic: it alone may read the
News service's documentation endpoint on a private two-member network, then emits a captured,
hash-verified one-operation contract. The scanner and gateway preflight never join that network and
can reach application traffic only through `api-gateway`. The exporter has no gateway or scanner
route; its separate Keycloak route is limited to obtaining and cryptographically checking its
synthetic token. It verifies RS256, canonical issuer, exact `CONSULTA`, and the immutable audience
set `{news-service}`. **Any additional audience, including another service audience, blocks the
phase**.

```bash
DAST_NEWS_READONLY_CONSENT=I_HAVE_FRESH_NEWS_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-news-contract-collector run --rm dast-news-contract-collector
```

The gateway-only preflight revalidates signature, issuer, audience, and exact roles. It first sends
the fixed synthetic GET as `CONSULTANT` and requires HTTP 403 through gateway/News; only then does it
send the same GET as `CONSULTA` and require HTTP 200. It remains 1 RPS and performs no other gateway
request.

```bash
DAST_NEWS_READONLY_CONSENT=I_HAVE_FRESH_NEWS_READONLY_DAST_AUTHORIZATION \
  docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml \
  --profile dast-news-gateway-preflight run --rm dast-news-gateway-preflight
```

`zap/news-active-api-scan.template.yaml` is an auditable, inert News-only plan: gateway-only,
GET-only contract import, one thread, 1 RPS, Low strength, rules 6 and 40018, and no body/header/
cookie/script vectors. Its dedicated pipeline is inert until **News-specific** guards pass: the
News token runner validates the captured contract hash, immutable plan hash, exact role/audiences,
and fresh `DAST_NEWS_ACTIVE_CONSENT`; it records a News-only consent/hash receipt and hands its token
through a News-only tmpfs after ZAP proves run-bound readiness. News ZAP, 3×5xx monitor, output
keeper, and sanitizer each use their own network/volumes/output names and never share a token,
consent, output volume, or control volume with the clients/products pipeline. ZAP has only its
gateway network and News token bridge; the monitor sees only ZAP's local API bridge; keeper and
sanitizer have no network. The sanitizer publishes only prefixed sanitized News diagnostics.

Do not execute the following without a separately recorded authorization. It is intentionally not
run by any normal Compose profile:

```bash
DAST_NEWS_ACTIVE_CONSENT=I_HAVE_FRESH_NEWS_ACTIVE_DAST_AUTHORIZATION \
  sh docker/dast/run-news-active-api-scan.sh
```

`zap/api-scan.disabled.yaml` remains the previous disabled general API plan. It is not changed or
enabled by this pass. `zap/active-api-scan.template.yaml` is a separate, auditable active plan that
is deliberately inert in version control: its OpenAPI and Active Scan jobs are disabled and its
bearer-token marker is not a credential. Only `run-active-api.sh` can create the enabled copy in
container tmpfs after the token runner validates the generated contract hash, the exact count of
40 operations, and the GET/HEAD-only method set.

The active token runner is separate from ZAP. It alone can contact Keycloak through a dedicated
runner-and-Keycloak-only internal network, verifies the exact one-role token claim and that `aud`
includes the configured minimum `clients-service` audience, and places the short-lived token in a
RAM-only Docker tmpfs volume only after ZAP writes a run-bound waiting marker. ZAP atomically claims,
reads, and deletes the token before starting; the runner cannot delete an unclaimed token while ZAP
can read it. ZAP joins only `dast-scanner` (gateway) and the token bridge;
it has no Keycloak, microservice, database, Eureka, or host-network route. The monitor joins only
the token bridge and uses ZAP's local API to stop ZAP after three consecutive gateway 5xx responses.
No token is written to a versioned file, report, or container log. ZAP's stdout, stderr, own log,
and generated report first remain in a dedicated RAM-only output volume. After ZAP exits, the
network-isolated sanitizer reads that volume and atomically publishes only sanitized copies under
ignored `reports/`; it never persists raw diagnostics. This retains complete Automation Framework
errors instead of filtering them by line prefix, while preserving the scanner exit code. The report
template avoids request/response sections. The sanitizer removes Authorization/Bearer values,
JWT-shaped values, password/token fields, emails, and plausible document or telephone numbers.
This is defense in depth, not a claim of perfect redaction for arbitrary report formats: do not
change templates or retain/export reports without local review.

The runtime policy is intentionally narrow: one thread, one request per second, Low strength,
eight minutes total, one minute per rule, and three alerts per rule. Its allowlist enables only
Path Traversal (rule 6) and SQL Injection (rule 40018), and only query/path input vectors. All
bodies, multipart, XML, JSON, headers, cookies, scripts, added query parameters, fuzzing, SSRF/OAST,
DoS, RCE, brute-force behavior, and non-GET/HEAD operations remain out of scope. Payments, all
policies/renewals/schedulers, files, discounts, admin, actuator, and Eureka remain excluded twice:
by generated contract and by the ZAP context.

The activeScan job deliberately has no collection-level `url`. In the Automation Framework this
selects all current URLs in its context. The fresh ZAP session has no spider or replay job and the
eligible OpenAPI import is its only URL producer, so this resolves to the exact 40 approved
GET/HEAD imported operations rather than the non-imported `/api/v1/` collection URL.

The offline sanitizer is defense in depth, not a guarantee for arbitrary ZAP templates. It redacts
Authorization/Bearer/JWT material, `X-Api-Key`, cookies, token/password/`secret` fields and common
PII patterns. It accepts five artifacts, each strictly below **10 MiB**, for a **50 MiB** aggregate
budget. Their RAM-only tmpfs is **64 MiB**, leaving write headroom. A file at its limit, an oversized
aggregate, or a failed capture is reported explicitly and is never published; existing safe artifacts
are still sanitized atomically. This limit is intentionally honest: larger raw output requires local
security review rather than claiming it was safely redacted.

Run this **only** with fresh explicit consent for this exact active pass; it is distinct from the
baseline and read-only collector consents, and must not be saved in `.env`:

```bash
DAST_ACTIVE_CONSENT=I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION \
  docker/dast/run-active-api-scan.sh
```

The deterministic runner first validates the contract and starts the isolated producer, then starts
ZAP and its monitor without `--abort-on-container-exit`. ZAP first publishes its run-bound waiting
marker; the credential-free producer keeps its readiness marker until wrapper cleanup, then requests
and publishes a token only after that proof. It waits for ZAP's consumption receipt before cleaning
lifecycle files. ZAP's exit status is returned even if sanitization has an independent
failure. Before token acquisition it writes ignored `reports/active-consent-receipt.json`, recording local-operator
authorization verification, UTC timestamp, gateway target, source/merged-contract hashes, plan and
scope hashes, and rule IDs. It fails closed if the consent, contracts, plan, scope, or rule IDs do
not match the reviewed values. The runner always returns ZAP's actual exit status; diagnostic capture
errors are emitted separately and never replace it. Do not execute this command without a newly
recorded authorization
for the active pass. A trap stops ZAP before removing every token-flow artifact from the RAM-only
volume, including on consent or hash failures. The scanner writes a non-secret lifecycle receipt;
the network-isolated sanitizer treats a confirmed `not_started` receipt as informational, preserving
the original scanner error. Each execution also supplies a unique run identifier, so the 5xx monitor
and scanner use a namespaced abort marker and cannot consume a prior run's abort. Reports remain
ignored, require local review for redaction, and must never be committed.

## Cleanup

The default cleanup is non-destructive: stop the stack without deleting volumes.

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml down
```

Deleting the explicitly named `conecta_dast_*` volumes destroys local DAST data and must be an
intentional, separately reviewed operation.
