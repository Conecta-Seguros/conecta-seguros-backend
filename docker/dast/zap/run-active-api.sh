#!/bin/sh
set -eu

if [ "${DAST_ACTIVE_CONSENT:-}" != "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION" ]; then
  printf '%s\n' "Refusing active scan: fresh specific active-scan consent is required." >&2
  exit 64
fi

token_file=/dast/token/access.token
claimed_token_file=/dast/token/access.claimed
runner_ready=/dast/token/runner.ready
scanner_waiting=/dast/token/scanner.waiting
scanner_consumed=/dast/token/scanner.consumed
scanner_cancelled=/dast/token/scanner.cancelled
plan=/tmp/active-api-scan.yaml
case "${DAST_ACTIVE_RUN_ID:-}" in
  *[!A-Za-z0-9-]*|"") printf '%s\n' "Refusing active scan: missing valid run identifier." >&2; exit 68 ;;
esac
abort_reason="/dast/control/${DAST_ACTIVE_RUN_ID}.abort.reason"
run_id=${DAST_ACTIVE_RUN_ID}
lifecycle=/zap/reports/active-api-lifecycle.json
output_dir=/zap/output
max_artifact_bytes=$((10 * 1024 * 1024))
umask 077
rm -f "$output_dir/active-api-report.html" "$output_dir/zap-stdout.log" "$output_dir/zap-stderr.log" "$output_dir/zap.log" "$output_dir/zap-capture-errors.log"
printf '%s\n' '{"scan":"not_started"}' > "$lifecycle"
marker_matches_run() {
  [ -f "$1" ] && printf '%s\n' "$run_id" | cmp -s - "$1"
}
cleanup_token() {
  rm -f "$token_file" "$claimed_token_file" /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256
  marker_matches_run "$scanner_consumed" || printf '%s\n' "$run_id" > "$scanner_cancelled"
}
trap cleanup_token EXIT INT TERM
# Announce this run before checking producer readiness. The producer holds no
# credential while it waits for this run-bound marker, so this prevents a slow
# Compose start from expiring its readiness state before ZAP is scheduled.
printf '%s\n' "$run_id" > "$scanner_waiting"
for _ in $(seq 1 30); do
  marker_matches_run "$runner_ready" && break
  sleep 1
done
marker_matches_run "$runner_ready" || { printf '%s\n' "Refusing active scan: authorized token runner is unavailable." >&2; exit 65; }
for _ in $(seq 1 30); do
  [ -s "$token_file" ] && break
  sleep 1
done
[ -s "$token_file" ] || { printf '%s\n' "Refusing active scan: verified ephemeral token is unavailable." >&2; exit 65; }
[ "$(sha256sum /zap/contracts/eligible-openapi.json | awk '{print $1}')" = "$(cat /dast/token/eligible-contract.sha256)" ] || {
  printf '%s\n' "Refusing active scan: approved contract changed after the receipt was issued." >&2
  exit 66
}
[ "$(sha256sum /zap/wrk/active-api-scan.template.yaml | awk '{print $1}')" = "$(cat /dast/token/active-plan.sha256)" ] || {
  printf '%s\n' "Refusing active scan: approved plan or scope changed after the receipt was issued." >&2
  exit 67
}

mv "$token_file" "$claimed_token_file" || { printf '%s\n' "Refusing active scan: ephemeral token claim failed." >&2; exit 65; }
token=$(cat "$claimed_token_file")
rm -f "$claimed_token_file"
printf '%s\n' "$run_id" > "$scanner_consumed"
sed "s|__DAST_ACTIVE_TOKEN__|$token|; s/enabled: false # ACTIVE_CONSENT_REQUIRED/enabled: true # runtime consent verified/g" \
  /zap/wrk/active-api-scan.template.yaml > "$plan"
unset token
printf '%s\n' '{"scan":"started"}' > "$lifecycle"
# Every raw artifact has a hard 10 MiB ceiling. The sanitizer rejects a file at that boundary,
# so an interrupted write can never be published as a complete diagnostic artifact.
ulimit -f $((max_artifact_bytes / 512))
zap.sh -cmd -autorun "$plan" >"$output_dir/zap-stdout.log" 2>"$output_dir/zap-stderr.log" || status=$?
status=${status:-0}
if [ -f "$abort_reason" ]; then
  status=70
fi
# ZAP's own log, stdout, and stderr remain in the RAM-only output volume until the network-isolated
# sanitizer redacts them. Do not reduce by line prefix: AF errors are not consistently prefixed.
# Capture failures are diagnostic only: ZAP's status remains the process result reported to the caller.
if [ -f /home/zap/.ZAP/zap.log ]; then
  if [ "$(wc -c < /home/zap/.ZAP/zap.log)" -ge "$max_artifact_bytes" ]; then
    printf '%s\n' 'ZAP diagnostic capture failed: zap.log reached the 10 MiB artifact limit.' > "$output_dir/zap-capture-errors.log"
  elif ! cp /home/zap/.ZAP/zap.log "$output_dir/zap.log"; then
    printf '%s\n' 'ZAP diagnostic capture failed: zap.log could not be copied to the RAM-only output volume.' > "$output_dir/zap-capture-errors.log"
  fi
else
  printf '%s\n' 'ZAP diagnostic capture failed: zap.log was not created.' > "$output_dir/zap-capture-errors.log"
fi
rm -f "$plan"
exit "$status"
