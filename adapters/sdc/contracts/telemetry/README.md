# sdc.device-telemetry.v1 — 端末テレメトリ契約

Mac側MCSが収集を許可した固定項目を、既存のdevice認証済み経路でCSDCへ送る。
心拍(`sdc.heartbeat.v1`)・棚卸(`sdc.inventory.*`)・固定診断(`sdc.diagnostics.*`)とは別契約。

## 経路

`POST /v2/device/telemetry` — `x-sdc-device`/`x-sdc-key-id`署名認証。受理は既定ONで、`TELEMETRY_ENABLED==='false'`のときだけ拒否する。

## Envelope

```json
{
  "schema_version": "sdc.device-telemetry.v1",
  "report_id": "uuid",
  "sequence": 1,
  "observed_at": 1760000000000,
  "sections": { "<section>": { "schema_version": "...", "...": "..." } }
}
```

- `sequence`: 端末ごとの単調増加を推奨するが中央は順序を強制しない(再送・順不同を許容)。
- `observed_at`: 端末側の観測時刻(epoch ms)。受信時刻(`received_at`)はサーバーが記録し、表示でも区別する。
- `sections`: 1〜11個。各値は下記セクション契約の自己完結object。上限はhost/llm/extractionの追加で8から拡大した(後方互換の緩和で、envelopeの版は据置き)。

## セクション(各々が独立したschema_versionを持つ)

| 名前 | schema_version | 内容 |
|---|---|---|
| `hardware` | `sdc.telemetry.hardware.v1` | `chip` `model` `memory_bytes` `os_name` `os_version` `disk_total_bytes` `disk_free_bytes`(全て任意・1項目以上必須) |
| `operations` | `sdc.telemetry.operations.v1` | `uptime_seconds` `boot_id` `services[]`(name/state、最大16) |
| `logs` | `sdc.telemetry.logs.v1` | `window_seconds`(必須,≤86400) `entries[]`(at/level/source は必須、message は optional、最大50) `dropped` |
| `mcs` | `sdc.telemetry.mcs.v1` | `health_overall` `run_status` `state_reasons[]`(最大16) `backup_state` `last_ok_age_seconds`(全て任意・1項目以上必須。health.jsonの固定値だけを写す) |
| `errors` | `sdc.telemetry.errors.v1` | `window_seconds` `total` `by_source[]`(source/count、最大16) `truncated`。error/criticalの固定event名と回数だけで、本文・患者情報を含めない |
| `performance` | `sdc.telemetry.performance.v1` | `disk_free_mb` `ledger_bytes` `ledger_free_bytes` `ledger_wal_bytes` `snapshot_age_s` `manual_backup_bytes`(全て任意・1項目以上必須。health.jsonの容量カウンタだけを写す) |
| `jobs` | `sdc.telemetry.jobs.v1` | semantic/extract_qc/notification queueのpending数・最長待機秒数(全て任意・1項目以上必須。job ID・payload・患者情報を含めない) |
| `release` | `sdc.telemetry.release.v1` | `installed_commit` `loaded_commit` `python_version` `macos_version` `runtime_mode`(全て任意・1項目以上必須。固定の版・実行モードだけ) |
| `host` | `sdc.telemetry.host.v1` | `cpu_count` `load1` `load5` `load15` `mem_total_bytes` `mem_free_pct`(0〜100) `swap_used_mb` `swap_total_mb`(全て任意・1項目以上必須。ホスト資源の数値だけで自由文を含まない) |
| `llm` | `sdc.telemetry.llm.v1` | `health` `slots_total` `slots_busy` `down_for_seconds`(全て任意・1項目以上必須。ローカルLLMの固定codeと数値だけ) |
| `extraction` | `sdc.telemetry.extraction.v1` | `current` `eligible` `poison_gated`(全て任意・1項目以上必須。抽出世代カバレッジの件数カウンタだけで、患者情報・本文・job IDを含まない) |

## 拡張規則(送信対象が変化しても対応できる構造)

- **新しい情報種別 = 新しいセクション名**。中央は未知のセクション名を拒否するため、追加時は本契約へセクションを追記し、中央の`SECTIONS`レジストリ(`fleet/telemetry.js`)へ独立validatorを1つ足し、Console表示と合成vectorを同じ中央更新でそろえる。生の保存はsection名をキーにしたJSONなのでmigration不要だが、その値を長期分析factへ正規化する場合は固定列追加と保持・削除を同じ中央更新で定める。
- **既存セクション内の項目追加・削除・型変更 = そのセクションのschema_version更新**。中央は旧版を受理しない(fail-closed)ため、送信側は対応版だけを送る。新しい中央版は複数版のvalidatorをregistryへ並べられるが、保存前に未知項目は必ず落とす。
- 送信側(MCS)は**セクションごとに独立したcollectorモジュール**を持ち、収集→無害化→envelope組立を分離する。validatorと対応関係が1対1で追える構造にする。
- 患者情報・業務データを含む将来セクションは、このtelemetry契約の通常セクションへ混ぜない。用途・保持・閲覧権限・削除を個別に定めた別契約とし、テナント側の明示ONと中央の現在 consent を両方検証するまで送信しない。

## 個人情報・機微情報の禁止(送信側の義務)

患者情報・氏名・連絡先・メールアドレス・ホスト名・シリアル値・MACアドレス・ディスクUUID・ファイルパス・URL・環境変数・秘密値・生のコマンド出力・患者/業務データを一切含めない。`logs.entries[].message`は512文字以内の要約のみとし、送信前に無害化する。中央は自由文を受ける項目(`logs.entries[].message`と`hardware`の`chip`/`os_name`/`os_version`)に、email・URL(`scheme://`)・絶対パス(`/Users/` `/home/` `/Volumes/` `/private/` `/var/` `/etc/` `/tmp/` `/opt/` `/Library/` `/Applications/`、`~/`、`C:\`形式)・MACアドレスが含まれるreportを拒否する。`hardware`の3項目は制御文字も拒否する。**これは多層防御であり完全なPII検出ではない**。禁止事項の遵守は送信側の責務。

## 上限・保持

- sectionsのJSONは16KiB以内、entries 50件・services 16件、各文字列は契約の上限内。
- 送信側はreportを送信前に端末内のbounded durable outboxへ保存し、受理されるまで同一`report_id`/`sequence`/bodyを再送する。outboxは最大8件・7日で、上限超過・期限切れ・同意取り下げ分は欠損として破棄する。
- 同一`report_id`+同一bodyの再送は`duplicate`、同一`report_id`+異なるbodyは`409 TELEMETRY_CONFLICT`。
- 新規reportは端末ごと1日288件まで。保存済みreportの再送はこの枠を使わないが、再送を含む全要求を端末ごと1日1152件までに制限する。どちらの超過も`409 STATE_CONFLICT`。本文は受信から7日または端末ごと最新200件の早い方で削除。
- 中央は受理時に`errors`/`performance`/`jobs`/`release`/`mcs`の固定カウンタと固定tokenだけを`device_telemetry_metrics`へ正規化し、90日保持する。自由文・path・患者情報・job payloadはfact表へ写さない。`host`/`llm`/`extraction`はraw本文の保存と最新reportの表示に留め、fact正規化しない(長期推移が必要になった時点で固定列追加と保持・削除を定める)。
- 表示はConsole(管理 `/devices/<id>/telemetry`、テナント `/tenants/<t>/<i>/devices/<id>/telemetry`)で最新1件の内容と受信履歴20件。概要は最新reportの端末別集計、直近24時間のerror負荷指標、配備版分布、閾値超過端末を表示する。全値をescapeして表示する。
- telemetry通知は`TELEMETRY_ERRORS`(直近reportでerror/critical 3件以上)、`TELEMETRY_DISK_LOW`(空き10GiB未満)、`TELEMETRY_JOBS_STALLED`(滞留queueの最長待機6時間以上)、`TELEMETRY_MISSING`(一度送信開始したactive端末で26時間以上欠損)の固定code。いずれも患者情報・自由文を含まず、既存の通知policy/consent/outbox経路で日次dedupeする。
