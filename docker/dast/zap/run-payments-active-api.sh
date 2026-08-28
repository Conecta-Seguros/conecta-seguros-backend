#!/bin/sh
# Execute only the separately guarded, exact one-operation Payments plan.
set -eu
[ "${DAST_PAYMENTS_ACTIVE_CONSENT:-}" = "I_HAVE_FRESH_PAYMENTS_ACTIVE_DAST_AUTHORIZATION" ] || { printf '%s\n' "Refusing Payments active scan: fresh specific consent is required." >&2; exit 64; }
case "${DAST_PAYMENTS_ACTIVE_RUN_ID:-}" in *[!A-Za-z0-9-]*|"") printf '%s\n' "Refusing Payments active scan: missing valid run identifier." >&2; exit 68;; esac
token=/dast/token/access.token; claimed=/dast/token/access.claimed; run_id=$DAST_PAYMENTS_ACTIVE_RUN_ID
marker() { [ -f "$1" ] && printf '%s\n' "$run_id" | cmp -s - "$1"; }
cleanup() { rm -f "$token" "$claimed" /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256; marker /dast/token/scanner.consumed || printf '%s\n' "$run_id" > /dast/token/scanner.cancelled; }
trap cleanup EXIT INT TERM
umask 077
rm -f /zap/output/payments-active-api-report.html /zap/output/zap-stdout.log /zap/output/zap-stderr.log /zap/output/zap.log /zap/output/zap-capture-errors.log
printf '%s\n' '{"scan":"not_started"}' > /zap/reports/payments-active-api-lifecycle.json
printf '%s\n' "$run_id" > /dast/token/scanner.waiting
for _ in $(seq 1 60); do marker /dast/token/runner.ready && break; sleep 1; done
marker /dast/token/runner.ready || { printf '%s\n' "Refusing Payments active scan: token runner is unavailable." >&2; exit 65; }
for _ in $(seq 1 60); do [ -s "$token" ] && break; sleep 1; done
[ -s "$token" ] || { printf '%s\n' "Refusing Payments active scan: verified ephemeral token is unavailable." >&2; exit 65; }
[ "$(sha256sum /zap/contracts/payments-api-contract/eligible-openapi.json | awk '{print $1}')" = "$(cat /dast/token/eligible-contract.sha256)" ] || { printf '%s\n' "Refusing Payments active scan: captured contract changed after receipt." >&2; exit 66; }
[ "$(sha256sum /zap/wrk/payments-active-api-scan.template.yaml | awk '{print $1}')" = "$(cat /dast/token/active-plan.sha256)" ] || { printf '%s\n' "Refusing Payments active scan: reviewed plan changed after receipt." >&2; exit 67; }
mv "$token" "$claimed" || { printf '%s\n' "Refusing Payments active scan: ephemeral token claim failed." >&2; exit 65; }
token_value=$(cat "$claimed"); rm -f "$claimed"; printf '%s\n' "$run_id" > /dast/token/scanner.consumed
sed "s|__DAST_PAYMENTS_ACTIVE_TOKEN__|$token_value|; s/enabled: false # PAYMENTS_ACTIVE_CONSENT_REQUIRED/enabled: true # runtime consent verified/g" /zap/wrk/payments-active-api-scan.template.yaml > /tmp/payments-active-api-scan.yaml
unset token_value
printf '%s\n' '{"scan":"started"}' > /zap/reports/payments-active-api-lifecycle.json
ulimit -f $((10 * 1024 * 1024 / 512))
zap.sh -cmd -autorun /tmp/payments-active-api-scan.yaml >/zap/output/zap-stdout.log 2>/zap/output/zap-stderr.log || status=$?
status=${status:-0}
[ ! -f "/dast/control/${run_id}.abort.reason" ] || status=70
if [ -f /home/zap/.ZAP/zap.log ] && [ "$(wc -c < /home/zap/.ZAP/zap.log)" -lt $((10 * 1024 * 1024)) ]; then cp /home/zap/.ZAP/zap.log /zap/output/zap.log || true; else printf '%s\n' 'ZAP diagnostic capture unavailable or exceeded the 10 MiB limit.' > /zap/output/zap-capture-errors.log; fi
rm -f /tmp/payments-active-api-scan.yaml
exit "$status"
