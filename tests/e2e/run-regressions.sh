#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
status=0
run_test() {
  local name=$1
  shift
  echo "=== $name ==="
  if timeout --kill-after=10s 150s "$@"; then
    echo "$name: PASS"
    printf '%s: PASS\n' "$name" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  else
    local code=$?
    echo "$name: FAIL ($code)"
    printf '%s: FAIL (%s)\n' "$name" "$code" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    status=1
  fi
}
case "${1:-}" in
  headless)
    for name in android-hardware-profile worker-layout panel-control-states panel-export panel-interaction panel-live-layout panel-touch-targets panel-compact-standings panel-reflow piece-inventory piece-styles remote-workers arena-graph tournament-control tournament-events tournament-statistics web-accounts; do
      run_test "$name" sh deploy/playwright-tools/run "tests/e2e/$name.cjs"
    done ;;
  native)
    run_test panel-native-zoom xvfb-run -a -s '-screen 0 1280x900x24' sh deploy/playwright-tools/run tests/e2e/panel-native-zoom.cjs ;;
  axe)
    run_test panel-axe sh deploy/playwright-tools/run tests/e2e/panel-axe.cjs ;;
  *) exit 2 ;;
esac
exit "$status"
