#!/bin/sh
set -eu

if [ "${DAST_ACTIVE_CONSENT:-}" != "I_HAVE_FRESH_ACTIVE_DAST_AUTHORIZATION" ]; then
  printf '%s\n' "Refusing active scan: fresh specific active-scan consent is required." >&2
  exit 64
fi

token_file=/dast/token/access.token
plan=/tmp/active-api-scan.yaml
case "${DAST_ACTIVE_RUN_ID:-}" in
  *[!A-Za-z0-9-]*|"") printf '%s\n' "Refusing active scan: missing valid run identifier." >&2; exit 68 ;;
esac
abort_reason="/dast/control/${DAST_ACTIVE_RUN_ID}.abort.reason"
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

token=$(cat "$token_file")
rm -f "$token_file"
umask 077
sed "s|__DAST_ACTIVE_TOKEN__|$token|; s/enabled: false # ACTIVE_CONSENT_REQUIRED/enabled: true # runtime consent verified/g" \
  /zap/wrk/active-api-scan.template.yaml > "$plan"
unset token
zap.sh -cmd -autorun "$plan" >/tmp/zap-active.log 2>&1 || status=$?
status=${status:-0}
if [ -f "$abort_reason" ]; then
  status=70
fi
# Raw ZAP output remains only in container tmpfs. The offline sanitizer receives this reduced log.
grep -E '^(INFO|WARN|ERROR|FAIL|PASS|\[)' /tmp/zap-active.log > /zap/reports/active-api-execution.log || true
rm -f "$plan" /tmp/zap-active.log /dast/token/eligible-contract.sha256 /dast/token/active-plan.sha256
exit "$status"
