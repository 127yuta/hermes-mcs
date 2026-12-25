#!/bin/bash
# Give the GitHub-hosted macOS pytest job a RAM-backed APFS scratch volume and
# point MCS_TEST_TMPDIR at it to reduce waits for SQLite fullfsync commits.
# Linux shards can use /dev/shm. The volume lives only inside the
# disposable VM. This script is a pure optimization and never fails the job:
# every problem degrades to a warning and the tests use the plain disk.
set -uo pipefail

say() { echo "macos_ram_disk: $*"; }
degrade() {
    echo "::warning::macOS test RAM volume unavailable ($1); tests use the plain disk as before."
    exit 0
}

if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_OS:-} != macOS || ${RUNNER_ENVIRONMENT:-} != github-hosted ]]; then
    say "not a GitHub-hosted macOS runner; leaving MCS_TEST_TMPDIR unset"
    exit 0
fi
[[ -w ${GITHUB_ENV:-} ]] || degrade "GITHUB_ENV is not writable"

name=mcs-tests-$$
mount=/Volumes/$name
[[ ! -e $mount && ! -L $mount ]] || degrade "$mount already exists"

# 8 GiB with four shard processes sharing one volume: product disk guards read
# the volume's real free space (attachments want 2.5 GiB free, the health
# report warns below 4.5 GiB), matching the /dev/shm sizing in run_tests.sh.
device=$(hdiutil attach -nomount ram://16777216 2>/dev/null) || degrade "RAM device attachment failed"
[[ $device =~ ^[[:blank:]]*(/dev/disk[0-9]+)[[:blank:]]*$ ]] || degrade "unexpected RAM device name"
disk=${BASH_REMATCH[1]}
cleanup() {
    # Unmount only the device we just attached, including any APFS volumes.
    diskutil unmountDisk "$disk" >/dev/null 2>&1 || :
    hdiutil detach "$disk" -quiet >/dev/null 2>&1 || :
}
trap cleanup EXIT

diskutil eraseDisk APFS "$name" GPT "$disk" >/dev/null || degrade "could not format $disk as APFS"

# The tests need a writable, executable volume whose renames keep nanosecond
# mtimes (HFS+ rounds them to seconds and produces false failures).
if ! python3 -I - "$mount" <<'PY'
import os
import pathlib
import subprocess
import sys
import tempfile

try:
    with tempfile.TemporaryDirectory(dir=sys.argv[1]) as d:
        probe = pathlib.Path(d) / "probe.sh"
        probe.write_text("#!/bin/sh\nexit 0\n")
        probe.chmod(0o700)
        link = pathlib.Path(d) / "link"
        link.symlink_to(probe)
        if subprocess.run([str(link)], check=False).returncode != 0:
            sys.exit(1)
        p = pathlib.Path(d) / "first"
        p.touch()
        os.utime(p, ns=(1700000000123456789, 1700000000123456789))
        q = p.replace(p.with_name("second"))
        if q.stat().st_mtime_ns != 1700000000123456789:
            sys.exit(1)
except OSError:
    sys.exit(1)
PY
then
    degrade "$mount is not a writable, executable, nanosecond-mtime volume"
fi

printf 'MCS_TEST_TMPDIR=%s\n' "$mount" >>"$GITHUB_ENV" || degrade "could not write to GITHUB_ENV"
trap - EXIT
say "MCS_TEST_TMPDIR=$mount on $disk (RAM-backed APFS, 8 GiB)"
