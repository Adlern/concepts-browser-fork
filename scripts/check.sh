#!/usr/bin/env bash
# Full local check: every backend smoke test, then the frontend type check and build.
#
#   scripts/check.sh            # everything
#   scripts/check.sh --api      # backend tests only
#   scripts/check.sh --app      # frontend check + build only
#
# Heavy on CPU: on a shared machine run it through the compute gate, e.g.
#   cgate run --wait --max 20m -- 'scripts/check.sh'
# Exits non-zero if any step failed and prints a summary of what ran.
set -uo pipefail

cd "$(dirname "$0")/.."

run_api=1
run_app=1
case "${1:-}" in
  --api) run_app=0 ;;
  --app) run_api=0 ;;
  "") ;;
  *) echo "usage: $0 [--api|--app]" >&2; exit 2 ;;
esac

passed=()
failed=()

step() {
  local label="$1"; shift
  echo "=== $label"
  local log
  log="$(mktemp)"
  if "$@" >"$log" 2>&1; then
    passed+=("$label")
  else
    failed+=("$label")
    echo "--- FAILED: $label (last 40 lines)"
    tail -n 40 "$log"
  fi
  rm -f "$log"
}

if (( run_api )); then
  # No linter is configured for the Python side (no ruff/flake8 config in pyproject.toml).
  for t in tests/*_smoke.py tests/smoke.py tests/reimport_safety.py; do
    [[ -f "$t" ]] || continue
    step "$t" uv run python "$t"
  done
fi

if (( run_app )); then
  step "app: pnpm check" bash -c 'cd app && pnpm check'
  step "app: pnpm build" bash -c 'cd app && pnpm build'
fi

echo
echo "passed: ${#passed[@]}  failed: ${#failed[@]}"
for f in "${failed[@]:-}"; do [[ -n "$f" ]] && echo "  FAILED $f"; done
(( ${#failed[@]} == 0 ))
