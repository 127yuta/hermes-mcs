#!/bin/bash
# Give each GitHub-hosted macOS test job an APFS scratch volume. Only the
# disposable VM keeps the mount. Never partition a caller-supplied device.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_OS:-} == macOS && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || exit 2
: "${GITHUB_ENV:?}"
name=mcs-tests-$$
mount=/Volumes/$name
[[ ! -e $mount ]]
# 8 GiB leaves space for run_tests.sh's free-space guards with four shards.
disk=$(hdiutil attach -nomount ram://16777216 | awk 'NR == 1 {print $1}')
[[ $disk =~ ^/dev/disk[0-9]+$ ]]
diskutil eraseDisk APFS "$name" GPT "$disk"
[[ -d $mount ]]
sudo diskutil enableOwnership "$mount"
sudo chown "$(id -u):$(id -g)" "$mount"
chmod 700 "$mount"
echo "MCS_TEST_TMPDIR=$mount" >> "$GITHUB_ENV"
