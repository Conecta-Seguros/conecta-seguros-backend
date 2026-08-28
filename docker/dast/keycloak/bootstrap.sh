#!/bin/sh
set -eu

KCADM=/opt/keycloak/bin/kcadm.sh
KCADM_CONFIG=/tmp/kcadm.config
RETRY_LIMIT=60
DAST_REALM_PREFIX=conecta-seguros-dast-
REALM_MANAGED_ATTRIBUTE=conecta-seguros-dast-managed
REALM_MANAGED_VALUE=true
REALM_MANAGEMENT_TOKEN_ATTRIBUTE=conecta-seguros-dast-management-token

require_value() {
  eval "value=\${$1:-}"
  case "$value" in
    ""|CHANGE_ME*)
      printf '%s\n' "Missing completed local value: $1" >&2
      exit 1
      ;;
  esac
}

reject_realm() {
  printf '%s\n' "Refusing Keycloak realm '$KEYCLOAK_REALM': $1" >&2
  exit 1
}

validate_dast_realm() {
  case "$KEYCLOAK_REALM" in
    "") reject_realm "a realm name is required" ;;
    master) reject_realm "the master realm is never a DAST target" ;;
    "$DAST_REALM_PREFIX"*)
      realm_suffix=${KEYCLOAK_REALM#"$DAST_REALM_PREFIX"}
      case "$realm_suffix" in
        ""|-*|*-|*[!a-z0-9-]*) reject_realm "expected ${DAST_REALM_PREFIX}<lowercase-name>" ;;
      esac
      ;;
    *) reject_realm "expected ${DAST_REALM_PREFIX}<lowercase-name>" ;;
  esac
}

validate_management_token() {
  case "$DAST_REALM_MANAGEMENT_TOKEN" in
    *[!a-f0-9]*)
      printf '%s\n' "DAST_REALM_MANAGEMENT_TOKEN must be a 64-character lowercase hexadecimal local secret." >&2
      exit 1
      ;;
  esac

  if [ "${#DAST_REALM_MANAGEMENT_TOKEN}" -ne 64 ]; then
    printf '%s\n' "DAST_REALM_MANAGEMENT_TOKEN must be a 64-character lowercase hexadecimal local secret." >&2
    exit 1
  fi
}

validate_dast_role() {
  case "$DAST_API_REALM_ROLE" in
    *[!A-Za-z0-9._:-]*|"")
      printf '%s\n' "DAST_API_REALM_ROLE must use only letters, numbers, '.', '_', ':', or '-'." >&2
      exit 1
      ;;
  esac
}

# This is deliberately evaluated before waiting for, authenticating to, or mutating Keycloak.
# A typo must not convert an existing clients/products DAST identity into a News identity.
validate_news_identity_isolation() {
  for value in "$DAST_NEWS_CLIENT_ID" "$DAST_NEWS_CONSULTANT_CLIENT_ID" \
    "$DAST_NEWS_USERNAME" "$DAST_NEWS_CONSULTANT_USERNAME"; do
    [ -n "$value" ] || { printf '%s\n' "News DAST client IDs and usernames must be nonempty." >&2; exit 1; }
  done

  [ "$DAST_NEWS_CLIENT_ID" != "$DAST_NEWS_CONSULTANT_CLIENT_ID" ] || { printf '%s\n' "News DAST client IDs must be pairwise distinct." >&2; exit 1; }
  [ "$DAST_NEWS_USERNAME" != "$DAST_NEWS_CONSULTANT_USERNAME" ] || { printf '%s\n' "News DAST usernames must be pairwise distinct." >&2; exit 1; }
  for news_client in "$DAST_NEWS_CLIENT_ID" "$DAST_NEWS_CONSULTANT_CLIENT_ID"; do
    [ "$news_client" != "$DAST_API_CLIENT_ID" ] || { printf '%s\n' "News DAST client IDs must not collide with DAST_API_CLIENT_ID." >&2; exit 1; }
  done
  for news_username in "$DAST_NEWS_USERNAME" "$DAST_NEWS_CONSULTANT_USERNAME"; do
    [ "$news_username" != "$DAST_API_USERNAME" ] || { printf '%s\n' "News DAST usernames must not collide with DAST_API_USERNAME." >&2; exit 1; }
  done
}

# This is deliberately evaluated before waiting for, authenticating to, or mutating Keycloak.
# Payments identities must not turn an existing general or News DAST principal into a Payments one.
validate_payments_identity_isolation() {
  for value in "$DAST_PAYMENTS_CLIENT_ID" "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID" \
    "$DAST_PAYMENTS_USERNAME" "$DAST_PAYMENTS_NONFINANCIAL_USERNAME"; do
    [ -n "$value" ] || { printf '%s\n' "Payments DAST client IDs and usernames must be nonempty." >&2; exit 1; }
  done

  [ "$DAST_PAYMENTS_CLIENT_ID" != "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID" ] || { printf '%s\n' "Payments DAST client IDs must be pairwise distinct." >&2; exit 1; }
  [ "$DAST_PAYMENTS_USERNAME" != "$DAST_PAYMENTS_NONFINANCIAL_USERNAME" ] || { printf '%s\n' "Payments DAST usernames must be pairwise distinct." >&2; exit 1; }
  for payments_client in "$DAST_PAYMENTS_CLIENT_ID" "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID"; do
    for existing_client in "$DAST_API_CLIENT_ID" "$DAST_NEWS_CLIENT_ID" "$DAST_NEWS_CONSULTANT_CLIENT_ID"; do
      [ "$payments_client" != "$existing_client" ] || { printf '%s\n' "Payments DAST client IDs must not collide with general or News DAST client IDs." >&2; exit 1; }
    done
  done
  for payments_username in "$DAST_PAYMENTS_USERNAME" "$DAST_PAYMENTS_NONFINANCIAL_USERNAME"; do
    for existing_username in "$DAST_API_USERNAME" "$DAST_NEWS_USERNAME" "$DAST_NEWS_CONSULTANT_USERNAME"; do
      [ "$payments_username" != "$existing_username" ] || { printf '%s\n' "Payments DAST usernames must not collide with general or News DAST usernames." >&2; exit 1; }
    done
  done
}

kcadm() {
  "$KCADM" "$@" --config "$KCADM_CONFIG"
}

keycloak_is_ready() {
  /bin/bash -c 'exec 3<>"/dev/tcp/$1/$2"; printf "HEAD /health/ready HTTP/1.0\r\n\r\n" >&3; grep -q "HTTP/1.0 200" <&3' \
    keycloak-health "$KEYCLOAK_HEALTH_HOST" "$KEYCLOAK_HEALTH_PORT"
}

for variable in \
  KEYCLOAK_URL KEYCLOAK_ADMIN_USERNAME KEYCLOAK_ADMIN_PASSWORD KEYCLOAK_REALM \
  KEYCLOAK_CLIENT_ID KEYCLOAK_CLIENT_SECRET CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET \
   DAST_API_CLIENT_ID DAST_API_CLIENT_SECRET DAST_API_USERNAME DAST_API_PASSWORD \
   DAST_API_REALM_ROLE DAST_NEWS_CLIENT_ID DAST_NEWS_CLIENT_SECRET DAST_NEWS_USERNAME \
    DAST_NEWS_PASSWORD DAST_NEWS_CONSULTANT_CLIENT_ID DAST_NEWS_CONSULTANT_CLIENT_SECRET \
    DAST_NEWS_CONSULTANT_USERNAME DAST_NEWS_CONSULTANT_PASSWORD DAST_GATEWAY_PORT DAST_REALM_MANAGEMENT_TOKEN \
    DAST_PAYMENTS_CLIENT_ID DAST_PAYMENTS_CLIENT_SECRET DAST_PAYMENTS_USERNAME DAST_PAYMENTS_PASSWORD \
    DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID DAST_PAYMENTS_NONFINANCIAL_CLIENT_SECRET DAST_PAYMENTS_NONFINANCIAL_USERNAME DAST_PAYMENTS_NONFINANCIAL_PASSWORD \
  KEYCLOAK_HEALTH_HOST KEYCLOAK_HEALTH_PORT
do
  require_value "$variable"
done

validate_dast_realm
validate_management_token
validate_dast_role
validate_news_identity_isolation
validate_payments_identity_isolation

attempt=1
until keycloak_is_ready >/dev/null 2>&1
do
  if [ "$attempt" -ge "$RETRY_LIMIT" ]; then
    printf '%s\n' "Keycloak health endpoint did not become ready after ${RETRY_LIMIT} attempts." >&2
    exit 1
  fi
  attempt=$((attempt + 1))
  sleep 2
done

kcadm config credentials \
  --server "$KEYCLOAK_URL" \
  --realm master \
  --user "$KEYCLOAK_ADMIN_USERNAME" \
  --password "$KEYCLOAK_ADMIN_PASSWORD" >/dev/null

realm_exists() {
  kcadm get "realms/$KEYCLOAK_REALM" >/dev/null 2>&1
}

realm_is_managed_by_this_environment() {
  realm_details=$(kcadm get "realms/$KEYCLOAK_REALM" 2>/dev/null) || return 1
  normalized_realm_details=$(printf '%s' "$realm_details" | tr -d '[:space:]')

  case "$normalized_realm_details" in
    *"\"$REALM_MANAGED_ATTRIBUTE\":\"$REALM_MANAGED_VALUE\""*) ;;
    *) return 1 ;;
  esac

  case "$normalized_realm_details" in
    *"\"$REALM_MANAGEMENT_TOKEN_ATTRIBUTE\":\"$DAST_REALM_MANAGEMENT_TOKEN\""*) return 0 ;;
    *) return 1 ;;
  esac
}

if realm_exists; then
  if ! realm_is_managed_by_this_environment; then
    reject_realm "existing realms must carry this environment's DAST management marker"
  fi
else
  kcadm create realms \
    -s "realm=$KEYCLOAK_REALM" \
    -s enabled=true >/dev/null
  kcadm update "realms/$KEYCLOAK_REALM" \
    -s "attributes.$REALM_MANAGED_ATTRIBUTE=$REALM_MANAGED_VALUE" \
    -s "attributes.$REALM_MANAGEMENT_TOKEN_ATTRIBUTE=$DAST_REALM_MANAGEMENT_TOKEN" >/dev/null
fi

client_uuid() {
  kcadm get clients -r "$KEYCLOAK_REALM" -q "clientId=$1" --fields id \
    | tr -d '\n' \
    | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
}

ensure_client() {
  client_id=$1
  secret=$2
  settings=$3
  if [ -z "$(client_uuid "$client_id")" ]; then
    set -- \
      -s "clientId=$client_id" \
      -s protocol=openid-connect \
      -s publicClient=false \
      -s "secret=$secret"
    for setting in $settings; do
      set -- "$@" -s "$setting"
    done
    kcadm create clients -r "$KEYCLOAK_REALM" "$@" >/dev/null
  fi
}

ensure_client "$KEYCLOAK_CLIENT_ID" "$KEYCLOAK_CLIENT_SECRET" \
  "standardFlowEnabled=true directAccessGrantsEnabled=false serviceAccountsEnabled=false redirectUris=[\"http://127.0.0.1:$DAST_GATEWAY_PORT/login/oauth2/code/keycloak\"] webOrigins=[\"http://127.0.0.1:$DAST_GATEWAY_PORT\"]"
ensure_client products-service-internal "$CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=false serviceAccountsEnabled=true"
ensure_client "$DAST_API_CLIENT_ID" "$DAST_API_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=true serviceAccountsEnabled=false"

ensure_audience_mapper() {
  client_id=$1
  audience=$2
  mapper_name="dast-audience-$audience"
  client_id_value=$(client_uuid "$client_id")
  mapper_details=$(kcadm get "clients/$client_id_value/protocol-mappers/models" -r "$KEYCLOAK_REALM")
  normalized_mapper_details=$(printf '%s' "$mapper_details" | tr -d '[:space:]')
  case "$normalized_mapper_details" in
    *"\"name\":\"$mapper_name\""*) return 0 ;;
  esac

  kcadm create "clients/$client_id_value/protocol-mappers/models" -r "$KEYCLOAK_REALM" \
    -s "name=$mapper_name" \
    -s protocol=openid-connect \
    -s protocolMapper=oidc-audience-mapper \
    -s "config.\"included.client.audience\"=$audience" \
    -s "config.\"access.token.claim\"=true" \
    -s "config.\"id.token.claim\"=false" >/dev/null
}

# clients-service validates the audience before serving the approved gateway probe and its OpenAPI.
# Do not add audiences for excluded services: audience is part of this synthetic account's scope.
ensure_audience_mapper "$DAST_API_CLIENT_ID" clients-service

# News DAST uses separate clients and synthetic identities. Do not add news-service to the
# existing clients/products DAST client: its audience is part of its least-privilege boundary.
ensure_client "$DAST_NEWS_CLIENT_ID" "$DAST_NEWS_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=true serviceAccountsEnabled=false"
ensure_client "$DAST_NEWS_CONSULTANT_CLIENT_ID" "$DAST_NEWS_CONSULTANT_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=true serviceAccountsEnabled=false"
ensure_audience_mapper "$DAST_NEWS_CLIENT_ID" news-service
ensure_audience_mapper "$DAST_NEWS_CONSULTANT_CLIENT_ID" news-service

if ! kcadm get "roles/$DAST_API_REALM_ROLE" -r "$KEYCLOAK_REALM" >/dev/null 2>&1; then
  kcadm create roles -r "$KEYCLOAK_REALM" -s "name=$DAST_API_REALM_ROLE" >/dev/null
fi

for required_role in CONSULTA CONSULTANT; do
  if ! kcadm get "roles/$required_role" -r "$KEYCLOAK_REALM" >/dev/null 2>&1; then
    kcadm create roles -r "$KEYCLOAK_REALM" -s "name=$required_role" >/dev/null
  fi
done

ensure_exact_user_role() {
  username=$1
  password=$2
  role=$3
  email=$4
  user_id=$(kcadm get users -r "$KEYCLOAK_REALM" -q "username=$username" --fields id \
    | tr -d '\n' \
    | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  if [ -z "$user_id" ]; then
    user_id=$(kcadm create users -r "$KEYCLOAK_REALM" \
      -s "username=$username" -s enabled=true -s "email=$email" \
      -s "firstName=DAST" -s "lastName=News Read Only" -s emailVerified=true -i)
    kcadm set-password -r "$KEYCLOAK_REALM" --userid "$user_id" --new-password "$password" --temporary=false
  fi
  kcadm update "users/$user_id" -r "$KEYCLOAK_REALM" -s enabled=true -s "email=$email" \
    -s "firstName=DAST" -s "lastName=News Read Only" -s emailVerified=true -s requiredActions=[] >/dev/null
  kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$username" \
    | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._:-]*\)".*/\1/p' \
    | while IFS= read -r assigned_role; do
        [ -n "$assigned_role" ] || continue
        kcadm remove-roles -r "$KEYCLOAK_REALM" --uusername "$username" --rolename "$assigned_role" >/dev/null
      done
  kcadm add-roles -r "$KEYCLOAK_REALM" --uusername "$username" --rolename "$role" >/dev/null
  effective_roles=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$username" --effective \
    | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._:-]*\)".*/\1/p')
  [ "$effective_roles" = "$role" ] || { printf '%s\n' "DAST user effective realm roles are not exactly the required role; bootstrap is blocked." >&2; exit 1; }
}

ensure_exact_user_role "$DAST_NEWS_USERNAME" "$DAST_NEWS_PASSWORD" CONSULTA "dast-news-consulta@dast.invalid"
ensure_exact_user_role "$DAST_NEWS_CONSULTANT_USERNAME" "$DAST_NEWS_CONSULTANT_PASSWORD" CONSULTANT "dast-news-consultant@dast.invalid"

# Payments receives its own identities and exact audience; never reuse the general or News accounts.
ensure_client "$DAST_PAYMENTS_CLIENT_ID" "$DAST_PAYMENTS_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=true serviceAccountsEnabled=false"
ensure_client "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID" "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_SECRET" \
  "standardFlowEnabled=false directAccessGrantsEnabled=true serviceAccountsEnabled=false"
ensure_audience_mapper "$DAST_PAYMENTS_CLIENT_ID" payments-service
ensure_audience_mapper "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID" payments-service
if ! kcadm get "roles/PAGOS_CONSULTA" -r "$KEYCLOAK_REALM" >/dev/null 2>&1; then
  kcadm create roles -r "$KEYCLOAK_REALM" -s "name=PAGOS_CONSULTA" >/dev/null
fi
ensure_exact_user_role "$DAST_PAYMENTS_USERNAME" "$DAST_PAYMENTS_PASSWORD" PAGOS_CONSULTA "dast-payments-consulta@dast.invalid"
ensure_exact_user_role "$DAST_PAYMENTS_NONFINANCIAL_USERNAME" "$DAST_PAYMENTS_NONFINANCIAL_PASSWORD" CONSULTANT "dast-payments-nonfinancial@dast.invalid"

user_id=$(kcadm get users -r "$KEYCLOAK_REALM" -q "username=$DAST_API_USERNAME" --fields id \
  | tr -d '\n' \
  | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
if [ -z "$user_id" ]; then
  user_id=$(kcadm create users -r "$KEYCLOAK_REALM" \
    -s "username=$DAST_API_USERNAME" \
    -s enabled=true \
    -s "email=dast-api-readonly@dast.invalid" \
    -s "firstName=DAST" \
    -s "lastName=Read Only" \
    -s emailVerified=true \
    -i)
  kcadm set-password -r "$KEYCLOAK_REALM" --userid "$user_id" \
    --new-password "$DAST_API_PASSWORD" --temporary=false
fi

# Keycloak's default user profile requires these fields for direct grants. Keep the identity
# synthetic and stable, and repair pre-existing users created by earlier bootstrap versions.
kcadm update "users/$user_id" -r "$KEYCLOAK_REALM" \
  -s enabled=true \
  -s "email=dast-api-readonly@dast.invalid" \
  -s "firstName=DAST" \
  -s "lastName=Read Only" \
  -s emailVerified=true \
  -s requiredActions=[] >/dev/null
# Reconcile role mappings instead of merely adding the approved role. Direct mappings inherited
# from an older run are revoked; then effective mappings must be exactly the configured role.
kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" \
  | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._:-]*\)".*/\1/p' \
  | while IFS= read -r assigned_role; do
      [ -n "$assigned_role" ] || continue
      kcadm remove-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" --rolename "$assigned_role" >/dev/null
    done
kcadm add-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" \
  --rolename "$DAST_API_REALM_ROLE" >/dev/null

effective_roles=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" --effective \
  | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._:-]*\)".*/\1/p')
if [ "$effective_roles" != "$DAST_API_REALM_ROLE" ]; then
  printf '%s\n' "DAST user effective realm roles are not exactly DAST_API_REALM_ROLE; bootstrap is blocked." >&2
  exit 1
fi

printf '%s\n' "Local Keycloak bootstrap completed. No application authentication was verified."
