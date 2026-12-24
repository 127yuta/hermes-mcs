#!/bin/bash
# 1つのテストファイルだけを単独の pytest で実行する（確認用。mergeしない）。
f=$1; log="$RUNNER_TEMP/iso/$(echo "$f" | tr / _).log"
a=$(date +%s.%N)
sh scripts/run_tests.sh "$f" -m "not perf" -q -p no:cacheprovider -r fE >"$log" 2>&1; rc=$?
b=$(date +%s.%N)
printf 'ISO %s %.1f %s %s\n' "$rc" "$(echo "$b - $a" | bc)" "$f" "$(tail -1 "$log" | tr -d '=')"
case $rc in 0 | 5) ;; *) echo "::group::FAIL $rc $f"; tail -60 "$log"; echo "::endgroup::" ;; esac
exit 0
