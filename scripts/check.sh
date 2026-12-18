#!/bin/sh
# scripts/check.sh — fast local gate for long-running sessions and PRs.
#
# Runs the repo's existing fast checks (lint, generated-doc drift, bundled
# medicine master, static gates) plus a small pytest smoke selection, and
# exits non-zero if anything failed. The full test suite is far over two
# minutes even sharded (ci.yml runs it as 9 slices x 4 shards), so it stays
# in CI; this script is the fast complement, not a replacement.
#
# Works on Ubuntu from a fresh clone: needs python3 and uv (or ruff/pytest
# already importable). No services are required — the tests use temporary
# DBs and stubs only.

set -u
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH= cd -- "$script_dir/.." && pwd)
cd "$repo_root" || exit 2

log_dir=$(mktemp -d "${TMPDIR:-/tmp}/mcs-check.XXXXXX")
failed=""
ran=0

# run_check NAME COMMAND... — record the failure, keep going.
run_check() {
    name=$1
    shift
    ran=$((ran + 1))
    printf '== %s\n' "$name"
    if "$@" >"$log_dir/$name.log" 2>&1; then
        printf '   ok\n'
    else
        printf '   FAILED (log: %s)\n' "$log_dir/$name.log"
        tail -n 15 "$log_dir/$name.log" | sed 's/^/   | /'
        failed="$failed $name"
    fi
}

LINT_PATHS="mcs/ tests/ hermes_plugin/ adapters/ lineworks_adapter/ mcs_standalone/ integration/ ci/ scripts/ deployment/ conftest.py"

# ruff: same pin as the Makefile — uv ephemeral when available, else PATH.
if command -v uv >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    run_check lint uv run --no-project --with "ruff==0.17.6" ruff check $LINT_PATHS
elif command -v ruff >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    run_check lint ruff check $LINT_PATHS
else
    ran=$((ran + 1))
    echo "== lint"
    echo "   FAILED: neither uv nor ruff found; install uv (https://docs.astral.sh/uv/)"
    failed="$failed lint"
fi

run_check readme-drift python3 scripts/development/update_readme.py --check
run_check readme-release python3 scripts/development/readme_release.py --check
run_check drug-master python3 scripts/development/check_drug_master_bundle.py
run_check gates python3 ci/gates.py
run_check mine-gates python3 ci/mine_gates.py --check

# pytest smoke: a few small fast test files through the repo's own runner
# (temp HOME, socket block). Seconds, not minutes — anything slower stays in CI.
SMOKE_TESTS="tests/core/test_numeric_predicate_boundaries.py tests/core/test_ledger_durability_order.py tests/core/test_bounded_http_late_result.py tests/core/test_maintenance_root.py tests/core/test_shared_text_contract.py"
if command -v uv >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    run_check pytest-smoke uv run --no-project --with "pytest==9.2.0" sh scripts/run_tests.sh $SMOKE_TESTS -q -p no:cacheprovider
elif [ -n "${MCS_TEST_PYTHON:-}" ] || [ -x "$repo_root/.venv/bin/python" ] || [ -n "${VIRTUAL_ENV:-}" ]; then
    # shellcheck disable=SC2086
    run_check pytest-smoke sh scripts/run_tests.sh $SMOKE_TESTS -q -p no:cacheprovider
else
    ran=$((ran + 1))
    echo "== pytest-smoke"
    echo "   FAILED: no uv and no pytest python; install uv or set MCS_TEST_PYTHON"
    failed="$failed pytest-smoke"
fi

echo
if [ -n "$failed" ]; then
    echo "check.sh FAILED:$failed"
    echo "logs in $log_dir"
    exit 1
fi
echo "check.sh: all $ran checks passed"
rm -rf "$log_dir"
exit 0
