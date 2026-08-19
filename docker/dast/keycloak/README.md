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

1. Realm: `KEYCLOAK_REALM`.
2. Confidential gateway client: `KEYCLOAK_CLIENT_ID`, with the secret from
   `KEYCLOAK_CLIENT_SECRET` and the sole redirect URI
   `http://127.0.0.1:<DAST_GATEWAY_PORT>/login/oauth2/code/keycloak`.
3. Confidential `products-service-internal` service-account client, with the secret from
   `CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET`.
4. Confidential direct-grant DAST client: `DAST_API_CLIENT_ID` and
   `DAST_API_CLIENT_SECRET`.
5. One enabled synthetic DAST user: `DAST_API_USERNAME` and `DAST_API_PASSWORD`, assigned only
   the realm role named by `DAST_API_REALM_ROLE`.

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

The job is repeat-safe when `.env` values are unchanged. Existing clients/users are left unchanged
on repeated runs so a changed secret cannot silently diverge from Keycloak. The realm-management
token also must remain unchanged: a mismatch deliberately refuses the realm. To rotate a value, use
a fresh explicitly reviewed local DAST Keycloak volume and run the bootstrap again. Do not export a
realm into this repository: exports can contain users and client secrets.

The baseline ZAP plan is unauthenticated and does not use this account. Authenticated API or active
testing requires a reviewed test account, verified OpenAPI connectivity/contract, and separate
written authorization.
