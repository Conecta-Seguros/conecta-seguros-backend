# Isolated local DAST environment

This Compose project is separate from `docker/docker-compose.yml`. It binds only the gateway to
`127.0.0.1`; PostgreSQL, Redis, Keycloak, Eureka, the microservices, and ZAP have no host ports.
It does not use K3s or any production resource.

Each business service and its PostgreSQL server share a dedicated internal data network. Database
servers do not join the shared application network, so another service cannot resolve or reach
them. The services still share the application network for required gateway, Eureka, Keycloak, and
Redis communication. Keycloak has an equivalent dedicated database network.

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

## Phase 2: build and start the isolated topology

After authorization to operate Docker locally:

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml up --build --wait
```

The gateway is then available only at `http://127.0.0.1:18080` unless `DAST_GATEWAY_PORT` changes.
Wait for all health checks before proceeding. The topology intentionally uses empty DAST databases;
do not load production data. Flyway clean remains disabled by the service production profiles.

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

The only executable ZAP profile is an **unauthenticated passive baseline**. It is not an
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

## Phase 4: API and active testing require separate approval

`zap/api-scan.disabled.yaml` is a versioned guardrail, not an executable scan. Both its OpenAPI
import and active-scan jobs are `enabled: false`. No aggregated OpenAPI document was found in the
gateway build, so this repository makes **no promise of an authenticated API scan**. The plan omits
`apiUrl` and cannot be enabled until an approved service OpenAPI URL, its gateway reachability, its
authentication contract, and the selected DAST account's least-privilege role are verified in the
running local topology. Only then may the security owner separately review scope, test-data reset,
endpoints, rate limits, and written authorization. Active testing remains disabled by default.

## Cleanup

The default cleanup is non-destructive: stop the stack without deleting volumes.

```bash
docker compose --env-file docker/dast/.env -f docker/dast/docker-compose.yml down
```

Deleting the explicitly named `conecta_dast_*` volumes destroys local DAST data and must be an
intentional, separately reviewed operation.
