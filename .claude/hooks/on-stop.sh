#!/bin/bash
# Only the cloud clone runs the smoke suite. Do not persist hook input or test logs.
set -uo pipefail
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd -- "${CLAUDE_PROJECT_DIR:?}" || exit 2
retry=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("stop_hook_active") is True)') || exit 2
if bash scripts/check.sh </dev/null 2>&1 | tail -c 8000 >&2; then
    exit 0
fi
if [ "$retry" = True ]; then
    echo '{"systemMessage":"scripts/check.sh still failed after the retry. Report the failed checks."}'
    exit 0
fi
echo "scripts/check.sh failed. Fix the cause and report anything still blocking verification." >&2
exit 2
