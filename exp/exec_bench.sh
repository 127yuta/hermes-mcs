#!/bin/bash
# 新しく作ったスクリプトの「初回実行」と「2回目」の差を測る（macOS の検査の影響を見る）。
set -u
n=${1:-60}; label=${2:-}
d=$(mktemp -d)
for i in $(seq 1 "$n"); do printf '#!/bin/sh\n# %s %s %s\nexit 0\n' "$RANDOM$RANDOM" "$i" "$label" >"$d/s$i"; chmod +x "$d/s$i"; done
python3 - "$d" "$n" "$label" <<'P'
import subprocess, sys, time
d, n, label = sys.argv[1], int(sys.argv[2]), sys.argv[3]
def run():
    t = []
    for i in range(1, n + 1):
        a = time.perf_counter(); subprocess.run([f"{d}/s{i}"]); t.append(time.perf_counter() - a)
    t.sort(); return "sum %.2fs p50 %.1fms p90 %.1fms" % (sum(t), t[n // 2] * 1e3, t[int(n * .9)] * 1e3)
print("EXECBENCH", label, "first:", run(), "| second:", run(), flush=True)
P
rm -rf "$d"
