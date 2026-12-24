#!/bin/bash
# 10秒ごとに CPU・メモリ・ディスクの使用量を記録する（計測用。mergeしない）。
vol=$1
while :; do
  cpu=$(top -l 2 -n 0 -s 1 2>/dev/null | awk '/CPU usage/{l=$0} /Load Avg/{a=$0} END{print l" "a}')
  mem=$(vm_stat | awk -F: '/Pages (free|active|inactive|speculative|wired down|occupied by compressor)/{gsub(/[ .]/,"",$2);printf "%s=%d ", $1, $2*16384/1048576}')
  echo "SAMPLE $(date +%H:%M:%S) $cpu | $mem | $(df -m "$vol" | awk 'NR==2{print "volused="$3"MB"}') | $(sysctl -n vm.swapusage)"
  sleep 8
done
