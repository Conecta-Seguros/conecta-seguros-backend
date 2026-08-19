#!/bin/sh
set -eu

if [ "${DAST_BASELINE_CONSENT:-}" != "I_HAVE_LOCAL_AUTHORIZATION" ]; then
  printf '%s\n' "Refusing baseline: set DAST_BASELINE_CONSENT=I_HAVE_LOCAL_AUTHORIZATION for this authorized local passive run." >&2
  exit 64
fi

exec zap.sh -cmd -autorun /zap/wrk/baseline.yaml
