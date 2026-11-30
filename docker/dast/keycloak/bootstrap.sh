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

realm_details() {
  kcadm get "realms/$KEYCLOAK_REALM"
}

realm_exists() {
  realm_catalog=$(kcadm get realms --fields realm) || exit 1
  normalized_realm_catalog=$(printf '%s' "$realm_catalog" | tr -d '[:space:]')
  case "$normalized_realm_catalog" in
    *"\"realm\":\"$KEYCLOAK_REALM\""*) return 0 ;;
    *) return 1 ;;
  esac
}

realm_is_managed_by_this_environment() {
  realm_details=$(realm_details) || exit 1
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
  client_details=$(kcadm get clients -r "$KEYCLOAK_REALM" -q "clientId=$1" --fields id) || return 1
  CLIENT_UUID=$(printf '%s' "$client_details" \
    | tr -d '\n' \
    | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
}

client_secret() {
  client_details=$(kcadm get "clients/$1/client-secret" -r "$KEYCLOAK_REALM") || return 1
  CLIENT_SECRET_VALUE=$(printf '%s' "$client_details" \
    | tr -d '\n' \
    | sed -n 's/.*"value"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
}

require_client() {
  client_id=$1
  expected_secret=$2
  expected_direct_grants=$3
  expected_standard_flow=$4
  expected_service_accounts=$5
  client_uuid "$client_id" || exit 1
  client_id_value=$CLIENT_UUID
  [ -n "$client_id_value" ] || { printf '%s\n' "Keycloak client '$client_id' was not discovered." >&2; exit 1; }

  details=$(kcadm get "clients/$client_id_value" -r "$KEYCLOAK_REALM") || exit 1
  normalized_details=$(printf '%s' "$details" | tr -d '[:space:]')
  for required_property in \
    "\"clientId\":\"$client_id\"" \
    '"protocol":"openid-connect"' \
    '"clientAuthenticatorType":"client-secret"' \
    '"publicClient":false' \
    "\"directAccessGrantsEnabled\":$expected_direct_grants" \
    "\"standardFlowEnabled\":$expected_standard_flow" \
    "\"serviceAccountsEnabled\":$expected_service_accounts"; do
    case "$normalized_details" in
      *"$required_property"*) ;;
      *) printf '%s\n' "Keycloak client '$client_id' does not have the required configuration." >&2; exit 1 ;;
    esac
  done

  client_secret "$client_id_value" || exit 1
  actual_secret=$CLIENT_SECRET_VALUE
  [ "$actual_secret" = "$expected_secret" ] || { printf '%s\n' "Keycloak client '$client_id' is not bound to its configured secret." >&2; exit 1; }
}

ensure_client() {
  client_id=$1
  secret=$2
  settings=$3
  client_uuid "$client_id" || exit 1
  if [ -z "$CLIENT_UUID" ]; then
    set -- \
      -s "clientId=$client_id" \
      -s protocol=openid-connect \
      -s clientAuthenticatorType=client-secret \
      -s publicClient=false
    for setting in $settings; do
      set -- "$@" -s "$setting"
    done
    kcadm create clients -r "$KEYCLOAK_REALM" "$@" >/dev/null
  fi
  client_uuid "$client_id" || exit 1
  client_id_value=$CLIENT_UUID
  [ -n "$client_id_value" ] || { printf '%s\n' "Keycloak client '$client_id' was not created." >&2; exit 1; }

  set -- \
    -s "clientId=$client_id" \
    -s protocol=openid-connect \
    -s clientAuthenticatorType=client-secret \
    -s publicClient=false
  for setting in $settings; do
    set -- "$@" -s "$setting"
  done
  kcadm update "clients/$client_id_value" -r "$KEYCLOAK_REALM" "$@" >/dev/null
  kcadm update "clients/$client_id_value/client-secret" -r "$KEYCLOAK_REALM" \
    -s "value=$secret" >/dev/null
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
  client_uuid "$client_id" || exit 1
  client_id_value=$CLIENT_UUID
  mapper_details=$(kcadm get "clients/$client_id_value/protocol-mappers/models" -r "$KEYCLOAK_REALM") || exit 1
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

role_exists() {
  role_name=$1
  role_catalog=$(kcadm get roles -r "$KEYCLOAK_REALM" --fields name) || exit 1
  normalized_role_catalog=$(printf '%s' "$role_catalog" | tr -d '[:space:]')
  case "$normalized_role_catalog" in
    *"\"name\":\"$role_name\""*) return 0 ;;
    *) return 1 ;;
  esac
}

role_names() {
  printf '%s' "$1" \
    | tr '}' '\n' \
    | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9._:-]*\)".*/\1/p'
}

if ! role_exists "$DAST_API_REALM_ROLE"; then
  kcadm create roles -r "$KEYCLOAK_REALM" -s "name=$DAST_API_REALM_ROLE" >/dev/null
fi

for required_role in CONSULTA CONSULTANT; do
  if ! role_exists "$required_role"; then
    kcadm create roles -r "$KEYCLOAK_REALM" -s "name=$required_role" >/dev/null
  fi
done

ensure_exact_user_role() {
  username=$1
  password=$2
  role=$3
  email=$4
  user_details=$(kcadm get users -r "$KEYCLOAK_REALM" -q "username=$username" --fields id) || exit 1
  user_id=$(printf '%s' "$user_details" \
    | tr -d '\n' \
    | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  if [ -z "$user_id" ]; then
    user_id=$(kcadm create users -r "$KEYCLOAK_REALM" \
      -s "username=$username" -s enabled=true -s "email=$email" \
      -s "firstName=DAST" -s "lastName=News Read Only" -s emailVerified=true -i) || exit 1
  fi
  [ -n "$user_id" ] || { printf '%s\n' "Keycloak user '$username' was not created." >&2; exit 1; }
  kcadm set-password -r "$KEYCLOAK_REALM" --userid "$user_id" --new-password "$password" --temporary=false
  kcadm update "users/$user_id" -r "$KEYCLOAK_REALM" -s enabled=true -s "email=$email" \
    -s "firstName=DAST" -s "lastName=News Read Only" -s emailVerified=true -s requiredActions=[] >/dev/null
  direct_roles=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$username") || exit 1
  role_names "$direct_roles" \
    | while IFS= read -r assigned_role; do
        [ -n "$assigned_role" ] || continue
        kcadm remove-roles -r "$KEYCLOAK_REALM" --uusername "$username" --rolename "$assigned_role" >/dev/null
      done
  kcadm add-roles -r "$KEYCLOAK_REALM" --uusername "$username" --rolename "$role" >/dev/null
  effective_role_details=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$username" --effective) || exit 1
  effective_roles=$(role_names "$effective_role_details")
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
if ! role_exists PAGOS_CONSULTA; then
  kcadm create roles -r "$KEYCLOAK_REALM" -s "name=PAGOS_CONSULTA" >/dev/null
fi
ensure_exact_user_role "$DAST_PAYMENTS_USERNAME" "$DAST_PAYMENTS_PASSWORD" PAGOS_CONSULTA "dast-payments-consulta@dast.invalid"
ensure_exact_user_role "$DAST_PAYMENTS_NONFINANCIAL_USERNAME" "$DAST_PAYMENTS_NONFINANCIAL_PASSWORD" CONSULTANT "dast-payments-nonfinancial@dast.invalid"

user_details=$(kcadm get users -r "$KEYCLOAK_REALM" -q "username=$DAST_API_USERNAME" --fields id) || exit 1
user_id=$(printf '%s' "$user_details" \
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
    -i) || exit 1
fi
[ -n "$user_id" ] || { printf '%s\n' "Keycloak user '$DAST_API_USERNAME' was not created." >&2; exit 1; }
kcadm set-password -r "$KEYCLOAK_REALM" --userid "$user_id" \
  --new-password "$DAST_API_PASSWORD" --temporary=false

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
direct_roles=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME") || exit 1
role_names "$direct_roles" \
  | while IFS= read -r assigned_role; do
      [ -n "$assigned_role" ] || continue
      kcadm remove-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" --rolename "$assigned_role" >/dev/null
    done
kcadm add-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" \
  --rolename "$DAST_API_REALM_ROLE" >/dev/null

effective_role_details=$(kcadm get-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" --effective) || exit 1
effective_roles=$(role_names "$effective_role_details")
if [ "$effective_roles" != "$DAST_API_REALM_ROLE" ]; then
  printf '%s\n' "DAST user effective realm roles are not exactly DAST_API_REALM_ROLE; bootstrap is blocked." >&2
  exit 1
fi

# Completion is a receipt, not an optimistic log line: every object required by dependent
# services must still be discoverable and have its intended confidential/direct-grant binding.
realm_is_managed_by_this_environment || reject_realm "realm discovery or management markers are absent after bootstrap"
require_client "$KEYCLOAK_CLIENT_ID" "$KEYCLOAK_CLIENT_SECRET" false true false
require_client products-service-internal "$CLIENTS_SERVICE_INTERNAL_CLIENT_SECRET" false false true
require_client "$DAST_API_CLIENT_ID" "$DAST_API_CLIENT_SECRET" true false false
require_client "$DAST_NEWS_CLIENT_ID" "$DAST_NEWS_CLIENT_SECRET" true false false
require_client "$DAST_NEWS_CONSULTANT_CLIENT_ID" "$DAST_NEWS_CONSULTANT_CLIENT_SECRET" true false false
require_client "$DAST_PAYMENTS_CLIENT_ID" "$DAST_PAYMENTS_CLIENT_SECRET" true false false
require_client "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_ID" "$DAST_PAYMENTS_NONFINANCIAL_CLIENT_SECRET" true false false

printf '%s\n' "Local Keycloak bootstrap completed. No application authentication was verified."
