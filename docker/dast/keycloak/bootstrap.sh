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
  DAST_API_REALM_ROLE DAST_GATEWAY_PORT DAST_REALM_MANAGEMENT_TOKEN \
  KEYCLOAK_HEALTH_HOST KEYCLOAK_HEALTH_PORT
do
  require_value "$variable"
done

validate_dast_realm
validate_management_token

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

if ! kcadm get "roles/$DAST_API_REALM_ROLE" -r "$KEYCLOAK_REALM" >/dev/null 2>&1; then
  kcadm create roles -r "$KEYCLOAK_REALM" -s "name=$DAST_API_REALM_ROLE" >/dev/null
fi

user_id=$(kcadm get users -r "$KEYCLOAK_REALM" -q "username=$DAST_API_USERNAME" --fields id \
  | tr -d '\n' \
  | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
if [ -z "$user_id" ]; then
  user_id=$(kcadm create users -r "$KEYCLOAK_REALM" \
    -s "username=$DAST_API_USERNAME" \
    -s enabled=true \
    -s emailVerified=false \
    -i)
  kcadm set-password -r "$KEYCLOAK_REALM" --userid "$user_id" \
    --new-password "$DAST_API_PASSWORD" --temporary=false
  kcadm add-roles -r "$KEYCLOAK_REALM" --uusername "$DAST_API_USERNAME" \
    --rolename "$DAST_API_REALM_ROLE"
fi

printf '%s\n' "Local Keycloak bootstrap completed. No application authentication was verified."
