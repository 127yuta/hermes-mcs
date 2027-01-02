#!/bin/bash
# 外への知らせと返信の送信の定期処理。既定は無効で、config.json の
# outbound_post.enabled が true のときだけ動く。出力契約は他の cron と同じ:
# 失敗時だけ stdout に1行。
set -u
PATH="$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PATH
exec __PYTHON__ -I __RUN_LOG_HELPER__ exec --data-dir __DATA__ -- \
  __PYTHON__ __REPO__/mcs/homecare/core/homecare_outbound_tick.py \
  --db __DATA__/homecare.db --witness-dir __DATA__/outbound-witness
