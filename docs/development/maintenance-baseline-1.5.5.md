# v1.5.5 版開始前の整備基準値

Issue #1905 の開始前に取得した整備基準値の記録です。この文書は「開始時の値」であり、#1905 完了後の再計測や版末 CI の実測と混同しません。所要時間は記録済みの値で、未計測を 0 秒として扱いません。

## 記録の基点

| 項目 | 値 |
| --- | --- |
| 記録対象 | `origin/release/1.5.5` |
| 基点 SHA | `6d3408060c4d51b2f6f792b362e7fce2b34344ae` |
| v1.5.5 差分の比較点 | `33784a391288b242357c9bd483f520d887f5ee33` |
| 記録した branch | `group/prep-155-baseline` |
| 記録コマンド | `~/.local/bin/uv run --python 3.12 --no-project python scripts/development/maintenance_baseline.py --json` |
| 記録の正本 | `v155-prep-155-baseline-record.json`（#1905 の回帰基準固定作業で生成。この文書に転記） |

`maintenance_baseline.py --json` は pytest を実行しません。テスト数は構文木からの静的な数え上げで、所要時間は `ci/pytest_durations.linux.json` の記録値です。

## 実行環境

| 項目 | 値 |
| --- | --- |
| OS | Linux 6.8.0-1060-aws x86_64 / glibc 2.35 |
| system Python | 3.10.12 |
| test Python | 3.12.16（uv） |
| uv | 0.14.0 |
| pytest | 9.2.0 |
| ruff | 0.17.6（後の lint 実行時） |

## 集計値

### 未使用候補

| 区分 | 件数 |
| --- | ---: |
| 合計 | 192 |
| 本番から参照なし | 20 |
| テストからだけ参照 | 172 |

### テストの静的数え上げ

| 項目 | 値 |
| --- | ---: |
| テストファイル | 2,673 |
| テスト項目 | 34,845 |
| 読めなかったファイル | 0 |
| `skip` の印 | 0 |
| `skipif` の印 | 5 |
| `xfail` の印 | 1 |
| モジュール単位の印があるファイル | 0 |
| `pytest.importorskip` | 4 |
| 実行時 `skip` | 13 |
| 実行時 `xfail` | 0 |

### 所要時間の記録値

| 項目 | 値 |
| --- | ---: |
| 記録元 | `ci/pytest_durations.linux.json` |
| 記録済みファイル | 2,190 |
| 合計 | 9,448.9 秒 |
| 未収録ファイル | 483 |

未収録の 483 ファイル分は合計に入っていません。合計は実際の全量より小さい可能性がある値として扱います。

| 順位 | ファイル | 記録時間 |
| ---: | --- | ---: |
| 1 | `tests/patients/test_anthropic_context_repairs.py` | 296.8 秒 |
| 2 | `tests/meta/test_install_sh.py` | 294.4 秒 |
| 3 | `tests/ops/test_release_origin_tick.py` | 278.4 秒 |
| 4 | `tests/patients/test_patient_context_cloud_stop_paths.py` | 210.9 秒 |
| 5 | `tests/meta/test_install_sh_models.py` | 203.8 秒 |
| 6 | `tests/meta/test_install_sh_recovery.py` | 200.8 秒 |
| 7 | `tests/meta/test_install_sh_config.py` | 189.3 秒 |
| 8 | `tests/patients/test_anthropic_context_sources.py` | 165.4 秒 |
| 9 | `tests/patients/test_context_external_source_repair_replay.py` | 163.1 秒 |
| 10 | `tests/llm/test_local_backend_results.py` | 154.4 秒 |
| 11 | `tests/homecare/test_homecare_inference_cloud.py` | 150.7 秒 |
| 12 | `tests/meta/test_install_sh_standalone.py` | 148.6 秒 |
| 13 | `tests/patients/test_patient_context_reset.py` | 113.1 秒 |
| 14 | `tests/meta/test_install_sh_software.py` | 110.8 秒 |
| 15 | `tests/meta/test_install_config_matrix.py` | 108.6 秒 |
| 16 | `tests/meta/test_install_sh_stability.py` | 107.0 秒 |
| 17 | `tests/patients/test_context_local_source_repair.py` | 101.5 秒 |
| 18 | `tests/ops/test_provider_migration_entry.py` | 101.0 秒 |
| 19 | `tests/patients/test_patient_context_refresh.py` | 100.7 秒 |
| 20 | `tests/llm/test_llm_runs.py` | 97.0 秒 |

### 行数の大きいファイル

行数は分割の判断材料であり、この表だけを理由に機械分割しません。

| 順位 | ファイル | 行数 |
| ---: | --- | ---: |
| 1 | `mcs/homecare/core/homecare_api.py` | 3,151 |
| 2 | `mcs/homecare/pharmacy/pharmacy_transcript_followup.py` | 3,076 |
| 3 | `mcs/homecare/eval/homecare_audio_series_bench.py` | 2,903 |
| 4 | `mcs/homecare/core/homecare_audio_asr.py` | 2,735 |
| 5 | `mcs/homecare/pharmacy/pharmacy_api.py` | 2,537 |
| 6 | `mcs/homecare/core/homecare_audio_pipeline.py` | 2,455 |
| 7 | `mcs/views/local_chat_view.py` | 2,267 |
| 8 | `mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py` | 2,233 |
| 9 | `deployment/recovery/mcs_recover.py` | 2,132 |
| 10 | `mcs/homecare/pharmacy/pharmacy_transcript_clinical.py` | 2,069 |
| 11 | `mcs/ops/mcs_local_chat.py` | 2,059 |
| 12 | `mcs/extract/llm/extract_llm_runner.py` | 1,983 |
| 13 | `mcs/homecare/core/homecare_transcript_curation.py` | 1,911 |
| 14 | `mcs/patients/patient_context_quality_controller.py` | 1,877 |
| 15 | `mcs/homecare/pharmacy/pharmacy_transcript_sources.py` | 1,876 |
| 16 | `mcs/llm/transport/local_llm.py` | 1,840 |
| 17 | `mcs/patients/patient_context_refresh_readiness.py` | 1,813 |
| 18 | `mcs/homecare/pharmacy/pharmacy_prescriptions.py` | 1,762 |
| 19 | `mcs/ingest/health_watch.py` | 1,756 |
| 20 | `mcs/core/local_backup.py` | 1,752 |

### テストファイルの衝突しやすさ

1,000 行以上のテストファイルは 115 件です。直近 30 日について、「行数 × 編集者数 × コミット数」の上位 20 件を記録します。編集者は git の author 名で数えた値です。

| 順位 | ファイル | 行数 | 編集者数 | コミット数 | score |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | `tests/views/test_local_chat.py` | 1,699 | 6 | 196 | 1,998,024 |
| 2 | `tests/homecare/test_homecare.py` | 1,297 | 4 | 290 | 1,504,520 |
| 3 | `tests/patients/test_patient_context_cloud_stop_paths.py` | 2,417 | 4 | 35 | 338,380 |
| 4 | `tests/semantic/test_semantic_cloud.py` | 2,378 | 4 | 26 | 247,312 |
| 5 | `tests/patients/test_patient_context_refresh.py` | 2,577 | 3 | 28 | 216,468 |
| 6 | `tests/semantic/test_inference_reprocess.py` | 2,628 | 3 | 25 | 197,100 |
| 7 | `tests/ops/test_mcs_upgrade.py` | 2,269 | 3 | 28 | 190,596 |
| 8 | `tests/ops/test_mcs_backup_homecare.py` | 1,158 | 2 | 79 | 182,964 |
| 9 | `tests/views/test_patient_channels.py` | 1,304 | 3 | 42 | 164,304 |
| 10 | `tests/notify/test_notify_digest.py` | 1,117 | 4 | 32 | 142,976 |
| 11 | `tests/ops/test_remote_access_setup.py` | 1,005 | 4 | 33 | 132,660 |
| 12 | `tests/ops/test_mcs_operations.py` | 2,537 | 3 | 17 | 129,387 |
| 13 | `tests/ops/test_settings_cli.py` | 1,425 | 2 | 45 | 128,250 |
| 14 | `tests/homecare/test_pharmacy_cooperation.py` | 1,401 | 3 | 30 | 126,090 |
| 15 | `tests/homecare/test_pharmacy_visit_report.py` | 1,494 | 2 | 41 | 122,508 |
| 16 | `tests/ops/test_cloud_cli.py` | 1,593 | 4 | 19 | 121,068 |
| 17 | `tests/semantic/test_free_defer_backoff.py` | 1,191 | 5 | 20 | 119,100 |
| 18 | `tests/core/test_local_backup_homecare.py` | 1,307 | 4 | 22 | 115,016 |
| 19 | `tests/views/test_local_chat_mcs_coverage.py` | 1,039 | 4 | 24 | 99,744 |
| 20 | `tests/patients/test_anthropic_context_refresh.py` | 1,513 | 4 | 16 | 96,832 |

## 静的検査

| 検査 | 結果 | 記録された理由・詳細 |
| --- | --- | --- |
| `ci/gates.py` | pass | 19/19 gates pass |
| `ci/mine_gates.py --check` | pass | all extracted incidents covered or tracked |
| ruff | not-run | `maintenance_baseline.py` 実行時点では、固定版 ruff を uv の offline モードでも PATH からも利用できなかったため。これは lint 合格を意味しない |

この基準値の ruff が not-run だったことと、回帰基準テスト追加後に別途実行した `make lint` が ruff 0.17.6 で合格したことは別の記録です。後者を基準値へ遡って書き換えません。

## 再計測時の注意

- #1905 の整備後に同じコマンドで取り直し、開始時の値と比較します。
- 所要時間は記録値と新規計測値を分けます。未収録ファイルが残る場合は、その件数も一緒に記録します。
- 未使用候補・テスト件数・所要時間の増減を別作業の増減と相殺しません。
- この文書は docs-only の記録であり、製品の挙動や利用者向けの操作を変更しません。

## 整備後の再計測（#1905）

同一コマンドで `9288b56e` 系の整備完了後に再計測した。所要時間の出典 `ci/pytest_durations.linux.json` は版の整備で更新していないため、合計は開始時と同じ記録値である。実測の版末CI値とは分けて扱う。

| 項目 | 開始時 | 整備後 | 増減の理由 |
| --- | ---: | ---: | --- |
| 未使用候補 合計 | 192 | 192 | 削除なし。参照なし20・テストからだけ参照172は不変 |
| テストファイル | 2,673 | 2,675 | #1905 の回帰基準として `test_v155_reporting_regression.py`・`test_v155_patient_context_regression.py` を追加 |
| テスト項目 | 34,845 | 34,855 | 同上の回帰テスト追加 |
| 所要時間 記録済み合計 | 9,448.9 秒 | 9,448.9 秒 | 出典ファイルが同一のため不変。実測の再計測ではない |
| 所要時間 未収録ファイル | 483 | 485 | 追加した2つの回帰テストは記録なし。0扱いしない |

静的検査は再計測時も `ci/gates.py` pass・`ci/mine_gates.py --check` pass。ruff は `maintenance_baseline.py` の環境では引き続き not-run で、lint 合格は別途 `make lint` の記録で扱う。

## テスト整備の判定記録（#1905）

削除・統合・高速化は mutation 証拠がある場合だけ行う規則に従い、対象別の判定は以下のとおり。

- 報告書（実施済み）: `tests/homecare/test_pharmacy_visit_report_set.py` の検査用 DB 構築だけを速くした。製品コード・テストの判定対象は不変。
- tests/patients（無変更）: 2,376 テストで恒久 skip 0。AST 正規化した本体の完全一致 10 組はすべて pytest パラメータ入力の違う別テストで削除対象の完全重複ではない。空 schema の複写による ledger 高速化は `test_patient_summary_quality.py` で 34.75 秒→34.67 秒と効果がなく不採用（`Ledger.__init__` が tenant 未束縛の DB で毎回 `ledger_schema.initialize` を実行するため）。mutation 確認では `patient_context_refresh_readiness.context_view_input` を None 化すると `test_v155_patient_context_regression.py::test_generated_context_is_published_and_a_late_source_is_unreflected` が失敗することを確認した。安全に削除・統合・高速化できる対象を証明できず無変更とした。
- 年表・休日準備・処方比較（無変更）: 対象 49 Python ファイル 751 テストで恒久 skip 0、AST 正規化した本体完全一致 0 件、同名テストのファイルまたぎ重複 0 件。記録上最も遅い `test_pharmacy_drug_timeline.py`（記録 22.4 秒）は現行実測で 55 件合格・wall 6.20 秒（uv と harness 込み）で、記録どおりの遅延を再現できなかった。削除・統合・高速化を正当化できる対象がなく無変更とした。

件数の相殺はしない。回帰テスト 10 件の増加と報告書テストの構築高速化は別の記録であり、両者を相殺した評価はしない。
