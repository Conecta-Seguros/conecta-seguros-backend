# Internal local Keycloak bootstrap

This repository does not contain a Keycloak realm export. The existing Docker configuration starts
Keycloak but does not identify a realm, clients, roles, users, or credentials that can safely be
recreated here. Do not import a production realm or reuse production users, passwords, client
secrets, signing keys, or data.

`keycloak-bootstrap` is a one-shot, internal-only Compose job. It waits for the unexposed Keycloak
server and uses only values from `docker/dast/.env`; it neither publishes Keycloak nor requires a
host browser/admin-console session. `KEYCLOAK_REALM` must match
`conecta-seguros-dast-<lowercase-name>`; `master`, empty names, and other names are rejected before
any realm mutation. On creation it records a fixed DAST marker and the secret
`DAST_REALM_MANAGEMENT_TOKEN`. On repeated runs it mutates only a realm carrying both markers, and
refuses every other existing realm. It creates the following local-only objects idempotently on a
new DAST volume:

## Canonical hostname and relay

The Keycloak 26 server uses `KC_HOSTNAME=http://keycloak:8181` and
`KC_HOSTNAME_STRICT=true`. This is a full canonical hostname:v2 URL, so generated frontend URLs do
not depend on incoming request headers. The application-side relay forwards `Host: keycloak:8181`
exactly and does not emit `Forwarded` or `X-Forwarded-*` headers. Consequently, no
`KC_PROXY_HEADERS` or `KC_PROXY_TRUSTED_ADDRESSES` setting is enabled: there is no proxy-header
trust boundary to configure. This avoids trusting client-supplied forwarding metadata while keeping
the issuer and OIDC discovery endpoints equal to the service `KEYCLOAK_*_URI` values.

The relay is the digest-pinned `nginxinc/nginx-unprivileged` image, which runs as UID/GID `101`.
It uses a UID/GID-101-owned `/tmp` tmpfs for Nginx runtime files, while its root filesystem remains
read-only and all Linux capabilities remain dropped. It has no published host port. This prevents
the standard Nginx entrypoint from needing `chown`; do not run the relay as root or add `CAP_CHOWN`.

This follows the Keycloak 26 hostname and reverse-proxy guidance: configure a full hostname URL for
fixed URLs, and enable proxy-header parsing only when the proxy correctly overwrites the selected
header family and its source is trusted. See
<https://www.keycloak.org/server/hostname> and
<https://www.keycloak.org/server/reverseproxy>.

1. Realm: `KEYCLOAK_REALM`.
2. Confidential gateway client: `KEYCLOAK_CLIENT_ID`, with the secret from
   `KEYCLOAK_CLIENT_SECRET` and the sole redirect URI
   `http://127.0.0.1:<DAST_GATEWAY_PORT>/login/oauth2/code/keycloak`.
3. Confidential `products-service-internal` service-account client, with the secret from
   `CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET`.
4. Confidential direct-grant DAST client: `DAST_API_CLIENT_ID` and
   `DAST_API_CLIENT_SECRET`, with only the `clients-service` token audience required by the
   approved gateway authorization probe. It does not add audiences for excluded services.
5. One enabled synthetic DAST user: `DAST_API_USERNAME` and `DAST_API_PASSWORD`, assigned exactly
   the realm role named by `DAST_API_REALM_ROLE`. On every run it revokes every direct realm-role
   mapping, assigns the configured role, and fails unless the effective realm-role set is exactly
   that one role. The bootstrap supplies a fixed `.invalid` email and synthetic name because
    Keycloak's default user profile requires those fields for a direct grant; it does not send email
    or create external identities.
6. Dedicated Payments direct-grant clients and synthetic users for `PAGOS_CONSULTA` and the
   nonfinancial `CONSULTANT` negative proof. Before any Keycloak wait, authentication, or mutation,
   bootstrap rejects empty Payments client IDs/usernames, collisions between the two Payments
   identities, and collisions with general DAST API or either News identity.

All passwords, client secrets, and `DAST_REALM_MANAGEMENT_TOKEN` must be generated locally with
`openssl rand -hex 32`. Do not use production administrative credentials: `KEYCLOAK_ADMIN_*` is a
newly generated administrator for this isolated Keycloak database only.

## Required operator input: role template

No local realm export exists, and source-level authorization varies by endpoint. Therefore the
bootstrap intentionally does not guess a role model. Before startup, the operator must replace
`DAST_API_REALM_ROLE=CHANGE_ME_CONFIRMED_LEAST_PRIVILEGE_REALM_ROLE` with the **exact realm-role
name** confirmed for the one approved, read-only endpoint group. The script creates that role and
assigns it only to the synthetic DAST user; it grants no realm-management or client-management
roles. Do not use `ADMIN`, `CARTERA`, or any mutating permission merely to make a scan succeed.

This provisions Keycloak objects only. It does **not** prove that the application accepts the role,
that a token reaches the gateway, or that an authenticated API scan is valid. Those are separate
runtime validations required before any disabled API/active plan can be considered.

## Reproducibility and rotation

The job is repeat-safe and declarative: each run reconciles client configuration and configured
secrets, user passwords and profiles, and direct realm-role mappings before checking a terminal
receipt. The receipt fails if the managed realm or any required client cannot be rediscovered, if a
client is not confidential OIDC with its required flow flags, or if its configured secret does not
match. The realm-management token must remain unchanged: a mismatch deliberately refuses the realm.
To rotate a value, update the reviewed local `.env` value and rerun the bootstrap. Do not export a
realm into this repository: exports can contain users and client secrets.

The baseline ZAP plan is unauthenticated and does not use this account. Authenticated API or active
testing requires a reviewed test account, verified OpenAPI connectivity/contract, and separate
written authorization.
