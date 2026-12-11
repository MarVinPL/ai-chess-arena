#!/usr/bin/env bash
# Exact-main compile-only admission. No registry or release operations.
set -euo pipefail

deny() {
  printf 'manual Android CI admission denied: %s\n' "$1" >&2
  exit 1
}

[[ "${GITHUB_REPOSITORY:-}" == MarVinPL/ai-chess-arena ]] || deny repository
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ]] || deny event
[[ "${GITHUB_REF:-}" == refs/heads/main ]] || deny ref
[[ "${GITHUB_WORKFLOW_REF:-}" == MarVinPL/ai-chess-arena/.github/workflows/worker-multiplatform.yml@refs/heads/main ]] || deny workflow
[[ "${PUBLIC_REPOSITORY:-}" == true && "${FREE_RESOURCES_CONFIRMED:-}" == true ]] || deny free-resources
[[ "${RUNNER_ENVIRONMENT:-}" == github-hosted && "${RUNNER_OS:-}" == Linux && "${RUNNER_ARCH:-}" == X64 ]] || deny runner
[[ "${EXPECTED_SOURCE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || deny expected-sha
[[ "${GITHUB_SHA:-}" == "$EXPECTED_SOURCE_SHA" && "${CALLER_WORKFLOW_SHA:-}" == "$EXPECTED_SOURCE_SHA" ]] || deny event-workflow-sha
[[ "$(git rev-parse --verify HEAD)" == "$EXPECTED_SOURCE_SHA" ]] || deny checkout
[[ "$(git ls-remote --exit-code origin refs/heads/main)" == "$EXPECTED_SOURCE_SHA"$'\t'refs/heads/main ]] || deny current-main
[[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]] || deny run-identity
printf 'compile-only admission: source=%s run=%s attempt=%s job=%s\n' "$EXPECTED_SOURCE_SHA" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "${GITHUB_JOB:-unknown}"
