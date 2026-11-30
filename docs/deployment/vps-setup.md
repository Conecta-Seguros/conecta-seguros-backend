# VPS setup guide

How to configure a new VPS and re-enable deployments. State as of 2026-11-30.

## Before you start

- Every deploy workflow is **disabled** in GitHub. Keep it that way until the server is ready.
- Check that the pending pull requests are merged. At the time of writing they were open because the dependency security scan failed.
- **Missing files:** the workflows expect `docker-compose-<service>.yml` and `.env-<service>` in `/opt/conecta-seguros-backend` on the server. Those files are not in any repository. Recover them from a backup of the old server or write them again. `docker/docker-compose.yml` only describes local infrastructure.
- **Open decision:** the services deploy with Docker Compose, but `discovery-server` deploys to k3s using `infrastructure/k3s`. Decide which model the new server follows. The k3s templates also configure FusionAuth, while the services expect Keycloak variables.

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
