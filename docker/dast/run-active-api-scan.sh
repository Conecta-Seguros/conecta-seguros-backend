#!/bin/sh
# Deterministically orchestrate the separately consented active API scan.
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
compose() {
  docker compose --env-file "$script_dir/.env" -f "$script_dir/docker-compose.yml" "$@"
}
cleanup() {
  # Stop the only reader before removing any token-flow artifact. This also makes SIGINT/SIGTERM
  # fail closed rather than racing ZAP's atomic claim.
  compose stop zap-active dast-active-monitor dast-active-output-keeper >/dev/null 2>&1 || true
  compose rm -sf dast-active-token-runner >/dev/null 2>&1 || true
  # The token volume is RAM-only, but remove all lifecycle artifacts after its reader has stopped.
  compose --profile dast-active-token run --rm --no-deps --entrypoint /bin/sh dast-active-token-runner \
    -c 'rm -f /dast/token/access.token /dast/token/access.tmp /dast/token/access.claimed /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256 /dast/token/runner.ready /dast/token/scanner.waiting /dast/token/scanner.consumed /dast/token/scanner.cancelled' \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

if [ "${DAST_ACTIVE_CONSENT:-}" != "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION" ]; then
  printf '%s\n' "Refusing active scan: fresh specific active-scan consent is required." >&2
  exit 64
fi

DAST_ACTIVE_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
export DAST_ACTIVE_RUN_ID

# Start the Keycloak-isolated producer first. It validates the contract but cannot request or
# publish a token until the authorized scanner writes its run-bound waiting marker.
compose --profile dast-active-token up -d --no-deps dast-active-token-runner
for _ in $(seq 1 30); do
  if compose exec -T dast-active-token-runner /bin/sh -c '[ -f /dast/token/runner.ready ]'; then
    break
  fi
  sleep 1
done
compose exec -T dast-active-token-runner /bin/sh -c '[ -f /dast/token/runner.ready ]' >/dev/null

# Do not use --abort-on-container-exit: monitor and scanner have independent lifecycles.
compose --profile dast-active-api up -d zap-active dast-active-monitor
set +e
compose wait zap-active
scan_status=$?
set -e

# The sanitizer has no network route and receives only finished output files. Its failures are
# diagnostic: ZAP's status is always the process result returned to the caller.
set +e
compose --profile dast-active-api run --rm --no-deps dast-active-report-sanitizer
sanitize_status=$?
set -e
if [ "$sanitize_status" -ne 0 ]; then
  printf '%s\n' "Active-scan diagnostic capture failed with status $sanitize_status; preserving ZAP status $scan_status." >&2
fi
exit "$scan_status"
