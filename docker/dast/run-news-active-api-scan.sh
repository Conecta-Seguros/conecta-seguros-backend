#!/bin/sh
# Deterministically orchestrate the separately consented News-only active pass.
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
compose() { docker compose --env-file "$script_dir/.env" -f "$script_dir/docker-compose.yml" "$@"; }
cleanup() {
  compose stop zap-news-active dast-news-active-monitor dast-news-active-output-keeper >/dev/null 2>&1 || true
  compose rm -sf dast-news-active-token-runner >/dev/null 2>&1 || true
  compose --profile dast-news-active-token run --rm --no-deps --entrypoint /bin/sh dast-news-active-token-runner -c 'rm -f /dast/token/access.token /dast/token/access.tmp /dast/token/access.claimed /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256 /dast/token/runner.ready /dast/token/scanner.waiting /dast/token/scanner.consumed /dast/token/scanner.cancelled' >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM
[ "${DAST_NEWS_ACTIVE_CONSENT:-}" = "I_HAVE_FRESH_NEWS_ACTIVE_DAST_AUTHORIZATION" ] || { printf '%s\n' "Refusing News active scan: fresh specific consent is required." >&2; exit 64; }
DAST_NEWS_ACTIVE_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"; export DAST_NEWS_ACTIVE_RUN_ID
compose --profile dast-news-active-token up -d --no-deps dast-news-active-token-runner
for _ in $(seq 1 30); do compose exec -T dast-news-active-token-runner /bin/sh -c '[ -f /dast/token/runner.ready ]' && break; sleep 1; done
compose exec -T dast-news-active-token-runner /bin/sh -c '[ -f /dast/token/runner.ready ]' >/dev/null
compose --profile dast-news-active-api up -d zap-news-active dast-news-active-monitor
set +e; compose wait zap-news-active; scan_status=$?; set -e
set +e; compose --profile dast-news-active-api run --rm --no-deps dast-news-active-report-sanitizer; sanitize_status=$?; set -e
[ "$sanitize_status" -eq 0 ] || printf '%s\n' "News active-scan diagnostic capture failed with status $sanitize_status; preserving ZAP status $scan_status." >&2
exit "$scan_status"
