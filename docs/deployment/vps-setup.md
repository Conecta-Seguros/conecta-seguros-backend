# VPS setup guide

How to configure a new VPS and re-enable deployments. State as of 2026-11-30.

## Short path

1. Check that the production zip holds database dumps, every `docker-compose-<service>.yml`, every `.env-<service>`, and the identity provider and Redis data you need. Those compose and env files are in no repository.
2. Restore them on the new VPS under `/opt/conecta-seguros-backend` and start the databases, Redis and the identity provider.
3. Set the GitHub secrets in each repository (section 1).
4. Enable the workflow of one service (section 5), **then** merge its pull request. Merging while the workflow is disabled deploys nothing.
5. Verify the service (section 6) before moving to the next one, in this order:

| Order | Pull request | Merge into |
|---|---|---|
| 1 | discovery-server #25 | `main` |
| 2 | clients-service #111 (no file changes, only triggers the deployment) | `develop` |
| 3 | products-service #97 | `develop` |
| 4 | payments-service #32 | `develop` |
| 5 | news-service #25 | `develop` |
| 6 | api-gateway #25 | `develop` |

Merge conecta-seguros-backend #4 last. It deploys nothing.

Use a merge commit, not squash, so the root repository's submodule pointers stay valid.

## Known issues

- The pull requests of `news-service`, `payments-service` and `products-service` show a failing security check. Two to four critical Spring Framework advisories remain, fixed only in Spring Framework 7 (Spring Boot 4). The deploy workflows report vulnerabilities without blocking, so the merge still deploys. Plan that migration.
- GitHub may require a review or a bypass to merge some pull requests.
- `discovery-server` deploys to k3s using `infrastructure/k3s`, while the other services use Docker Compose. Decide which model the new server follows before step 4. The k3s templates configure FusionAuth, while the services expect Keycloak variables.
- Runtime images were not built or started during preparation.

## 1. GitHub secrets

Set these in each service repository:

| Secret | Used for |
|---|---|
| `VPS_HOST` | Server address |
| `VPS_PORT` | SSH port |
| `VPS_USERNAME` | SSH user |
| `VPS_SSH_KEY` | SSH private key |
| `GHCR_PAT` | Pulling images from GitHub Container Registry (not needed by `discovery-server`) |

Verify access with the manual **Test SSH Connection** workflow.

## 2. Environment variables

Common to `clients`, `news`, `payments` and `products`:

```text
APP_VERSION DEPLOYMENT_ENV DEPLOYMENT_REGION ZONE HOSTNAME
DB_HOST DB_PORT DB_NAME DB_USERNAME DB_PASSWORD DB_USERNAME_DEV DB_PASSWORD_DEV
REDIS_HOST REDIS_PORT REDIS_PASSWORD
KEYCLOAK_ISSUER_URI KEYCLOAK_JWK_SET_URI JWT_EXPIRATION
EUREKA_SERVER_URL CORS_ALLOWED_ORIGINS RATE_LIMIT_ENABLED RATE_LIMIT_RPS
```

Additional per service:

| Service | Variables |
|---|---|
| clients | `CACHE_TTL_MINUTES` |
| products | `KEYCLOAK_TOKEN_URI`, `CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET` |
| api-gateway | `ALLOWED_ORIGINS`, `EUREKA_HOST`, `EUREKA_USERNAME`, `EUREKA_PASSWORD`, `EUREKA_ZONE`, `EUREKA_SERVER_URL`, `GATEWAY_HOSTNAME`, `GATEWAY_REDIRECT_URI`, `HOSTNAME`, `KEYCLOAK_CLIENT_ID`, `KEYCLOAK_CLIENT_SECRET`, `KEYCLOAK_EXTERNAL_URI`, `KEYCLOAK_INTERNAL_URI`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `SPRING_OAUTH2_CLIENT_ID`, `SPRING_OAUTH2_CLIENT_SECRET`, `SPRING_OAUTH2_ISSUER_URI` |
| discovery-server | `EUREKA_HOSTNAME`, `EUREKA_USERNAME`, `EUREKA_PASSWORD`, `EUREKA_ZONE` (see its `.env.template`) |

## 3. Databases

- One PostgreSQL database per service, plus Redis and the identity provider.
- Flyway runs the migrations when each service starts.
- Restore the latest backup **before** starting the services, if there is data to recover.
- Migration ranges: clients V1–V7, news V1–V2, payments V1–V17, products V1–V24.
- Products V21–V24 arrive with `integration/cuota-esperada-full` and have not run on `develop` builds. Test them against a copy of real data first.

## 4. Deployment order

1. Databases, Redis and the identity provider.
2. `discovery-server`
3. `clients-service`
4. `products-service`
5. `payments-service`
6. `news-service`
7. `api-gateway`

## 5. Enable and trigger the workflows

Enable one service at a time, following the order above:

| Repository | Command |
|---|---|
| discovery-server | `gh workflow enable 251501227 -R Conecta-Seguros/discovery-server` |
| clients-service | `gh workflow enable 197626209 -R Conecta-Seguros/clients-service` |
| products-service | `gh workflow enable 198127611 -R Conecta-Seguros/products-service` |
| payments-service | `gh workflow enable 208850282 -R Conecta-Seguros/payments-service` |
| news-service | `gh workflow enable 198160058 -R Conecta-Seguros/news-service` |
| api-gateway | `gh workflow enable 196914009 -R Conecta-Seguros/api-gateway` |

Enabling a workflow does not run it. For the Docker Compose services, the image build and the deploy job run only on a **push** to `develop` or `main` (the deploy job only on `develop`). A manual `workflow_dispatch` run does not deploy. Plan a new push, for example the merge of a pull request.

`discovery-server` deploys after its CI workflow succeeds, or manually. It expects an existing k3s deployment; the first setup uses `infrastructure/k3s/scripts/deploy.sh`.

## 6. Verify

For each service, check `/actuator/health`, its registration in Eureka and its container logs. Then call it through the API gateway with a valid token.
