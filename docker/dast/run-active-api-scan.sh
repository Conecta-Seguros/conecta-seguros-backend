#!/bin/sh
# Deterministically orchestrate the separately consented active API scan.
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
compose() {
  docker compose --env-file "$script_dir/.env" -f "$script_dir/docker-compose.yml" "$@"
}
cleanup() {
  compose stop dast-active-monitor >/dev/null 2>&1 || true
  # The token volume is RAM-only, but remove all token-flow artifacts even when consent or validation fails.
  compose --profile dast-active-token run --rm --no-deps --entrypoint /bin/sh dast-active-token-runner \
    -c 'rm -f /dast/token/access.token /dast/token/access.tmp /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256' \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

if [ "${DAST_ACTIVE_CONSENT:-}" != "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION" ]; then
  printf '%s\n' "Refusing active scan: fresh specific active-scan consent is required." >&2
  exit 64
fi

DAST_ACTIVE_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
export DAST_ACTIVE_RUN_ID

# This one-shot phase must succeed before either ZAP or its monitor is created.
compose --profile dast-active-token run --rm --no-deps dast-active-token-runner

# Do not use --abort-on-container-exit: monitor and scanner have independent lifecycles.
compose --profile dast-active-api up -d zap-active dast-active-monitor
set +e
compose wait zap-active
scan_status=$?
set -e

# The sanitizer has no network route and receives only finished output files.
compose --profile dast-active-api run --rm --no-deps dast-active-report-sanitizer
exit "$scan_status"
