#!/bin/bash
# Give the GitHub-hosted macOS pytest job a RAM-backed APFS scratch volume and
# point MCS_TEST_TMPDIR at it. SQLite fullfsync commits dominate the macOS
# lane: Linux shards already put their test homes on /dev/shm, while macOS
# flushes to the SSD on every commit. The volume lives only inside the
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
[[ -n ${GITHUB_ENV:-} && -w ${GITHUB_ENV:-/dev/null/nonexistent} ]] || degrade "GITHUB_ENV is not writable"

name=mcs-tests-$$
mount=/Volumes/$name
[[ ! -e $mount ]] || degrade "$mount already exists"

# 8 GiB with four shard processes sharing one volume: product disk guards read
# the volume's real free space (attachments want 2.5 GiB free, the health
# report warns below 4.5 GiB), matching the /dev/shm sizing in run_tests.sh.
# The backing memory is allocated as the volume is written, not up front.
# MCS_RAM_DISK_SECTORS only exists so the script's own test can build a small
# volume; CI never sets it.
sectors=${MCS_RAM_DISK_SECTORS:-16777216}
[[ $sectors =~ ^[0-9]+$ ]] || degrade "MCS_RAM_DISK_SECTORS is not a number"
disk=$(hdiutil attach -nomount "ram://$sectors" 2>/dev/null | awk 'NR == 1 {print $1}')
[[ $disk =~ ^/dev/disk[0-9]+$ ]] || degrade "hdiutil did not attach a RAM device"
cleanup() {
    # a mounted volume refuses hdiutil detach, so unmount first
    [[ ! -d $mount ]] || diskutil unmount "$mount" >/dev/null 2>&1 || :
    hdiutil detach "$disk" -quiet >/dev/null 2>&1 || :
}

diskutil eraseDisk APFS "$name" GPT "$disk" >/dev/null || { cleanup; degrade "diskutil could not erase $disk as APFS"; }
[[ -d $mount ]] || { cleanup; degrade "$mount did not appear after eraseDisk"; }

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
        if subprocess.run([str(probe)], check=False).returncode != 0:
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
    cleanup
    degrade "$mount is not a writable, executable, nanosecond-mtime volume"
fi

echo "MCS_TEST_TMPDIR=$mount" >>"$GITHUB_ENV"
say "MCS_TEST_TMPDIR=$mount on $disk (RAM-backed APFS, $((sectors * 512 / 1073741824)) GiB)"
