# 訪問録音の M4 16GB 実機受入と導入・切戻し手順

この手順書は訪問録音 v2（文字起こし・話者分離・会話要約・確認候補）の M4 16GB 実機受入（#1427・#1687）と、導入・切戻し・手動復旧の基準を定めます。

**現時点では実機実測が未完了のため、#1427 の受入ステータスは `incomplete`（未完了）です。** 実測値と適用承認は空欄のまま維持し、実機での検証と所有者の手動承認が完了するまで本番へ適用しません。

## CI 合成検証と M4 16GB 実機受入の区分

自動テストと実機受入は目的と権限が異なります。両者を混同しません。

| 区分 | 目的 | 使うデータ | 実行環境 | 承認要否 | 本番適用の可否 |
| --- | --- | --- | --- | --- | --- |
| CI 合成検証 | 構成・排他・同意撤回・切戻し・非破壊互換・検証器の動作を毎回確認する | 完全合成データとスタブのみ | Linux x86_64 などの CI 環境 | 不要 | 不可（本番承認にならない） |
| M4 16GB 実機受入 | 実機上での所要時間・メモリ圧・負荷同居・復帰・重要発言の精度を確認する | 機械合成音声のみ（`synthetic_tts_only`） | 本番から切り離した M4 16GB 試験機 | 必須（所有者が個別に判断・承認） | 承認後に導入先が明示的に切替えた場合のみ可 |

次の規則を常に適用します。

- ローカル LLM の受入結果（#1330）は訪問録音・音声処理の合格とみなしません（`LLM_ACCEPTANCE_COUNTS_FOR_AUDIO = False`）。
- 証跡検証器（`mcs/homecare/eval/homecare_audio_acceptance.py`）単体では本番承認や自動配備を行いません（`APPROVAL_ELIGIBLE = False`、`AUTO_DEPLOY_ALLOWED = False`）。
- 比較結果での推奨（`recommended`）は本番承認ではありません。本番への反映には所有者の手動承認（`--confirm-human`、理由、受領記録）と明示的な切替えが必要です。
- 実患者・実職員の音声、または実録音を匿名化した音声は一切使いません。`voice_source == "synthetic_tts_only"` 以外の記録は検証器が拒否します。

## VA51 訪問録音1日通し業務の受入表（#1710）

この統合先は `origin/release/1.5.4` の `fc591fcbc3245df54a93de6cb992bfce9d604de3`。試験対象の統合コミットは `dd3cf4c42ba759db44f687d78ade79a051bd85d7`。

### 統合後の合成検証

DOM suite の次のコマンドは成功した。

```sh
node tests/views/local_chat_dom_checks.js --suite=audio_ops,audio_manager,visit_audio,visit_transcript,visit_audio_review,pharmacy_transcript_candidates,pharmacy_transcript_followup,pharmacy_transcript_clinical,visit_run,record_checklist
```

`MCS_TEST_PYTHON=<venv>/bin/python scripts/run_tests.sh tests/homecare/test_visit_audio_day_e2e.py -q` を Python 3.12.16 / pytest 9.2.0 で実行し、4 tests passed。追加された同意撤回後の削除確認と、録音なし訪問に音声関連行・追加確認対象がないことの回帰 assertion も含め、同ファイルの合成テストはすべて合格した。

実機・実マイク・実モデル、承認済み合成音声による通し受入、職員実測、実ブラウザー操作は未実施。#1427 の実機受入ステータスは `incomplete` のまま維持する。

## 必須試験項目チェックリスト

実機受入では次の 10 項目をすべて機械合成音声で実施し、合否と実測有無を記録します。1 項目でも未実測なら #1427 受入ステータスは `incomplete` のまま維持し、途中失敗があれば採用保留（`hold`）とします。

| 項目識別子 | 確認する内容 | 状態（未実測） |
| --- | --- | --- |
| `duration_1_to_5_min` | 1〜5 分の短尺合成音声で録音・文字起こし・原音再生が完走すること | 未実測 |
| `duration_30_min` | 30 分の合成音声で文字起こし・話者分離・負荷同居が完走すること | 未実測 |
| `duration_60_min` | 60 分の長尺合成音声でメモリ枯渇やタイムアウトなく完走すること | 未実測 |
| `consent_revocation` | 同意撤回で原音が即時削除され、文字と確定済み記録が閲覧継続できること | 未実測 |
| `iphone_screen_off` | iPhone で画面消灯したときの録音停止・欠け検知・通知が仕様どおり動くこと | 未実測 |
| `iphone_app_switch` | iPhone で他アプリへ切替えたときの録音挙動と復帰案内が仕様どおり動くこと | 未実測 |
| `iphone_network_drop` | iPhone で回線が切断されたときに送信未確認と欠けが明示されること | 未実測 |
| `pause_10s` | 10 秒間の保留・一時中断から安全に状態を維持できること | 未実測 |
| `disconnect_15s` | 15 秒間の通信途絶で欠け区間が閉じられ、無音の穴埋めや誤結合をしないこと | 未実測 |
| `resume_new_segment` | 途絶後の復帰で別区間として新規録音でき、既存区間を上書きしないこと | 未実測 |

## 同一 PCM 比較条件・負荷条件・計算デバイスの分離

比較の公平性と再現性を保つため、固定の合成台本から生成した同一の PCM（同一 `pcm_sha256`）を使い、構成・負荷条件・実際の計算デバイスを分離して記録します。

### 比較する 5 構成

1. `baseline`: 基準構成（現行基準の比較対象）
2. `diarization_none`: 分離なし構成（ASR + アラインメントのみ）
3. `pyannote_mps`: pyannote ローカル実行（MPS）
4. `fluidaudio_standard`: FluidAudio 設定 1（標準設定）
5. `fluidaudio_short_turn`: FluidAudio 設定 2（短発話向け設定）

各構成の測定には、`conditions.separation`（分離方式）を次の値で記録します。違う値は条件不一致です。

| 構成 | `separation` |
| --- | --- |
| `diarization_none` | `none` |
| `pyannote_mps` | `pyannote_community_1` |
| `fluidaudio_standard` | `fluidaudio_standard` |
| `fluidaudio_short_turn` | `fluidaudio_short_turn` |
| `baseline` | 現行基準の分離方式。音声単独と同居で同じ値 |

### 分離する 3 負荷条件

1. `normal_ops_only`: 通常業務単独（音声処理を動かさない基準負荷）
2. `audio_only`: 音声単独（通常業務の負荷を加えない状態）
3. `coexistence`: 同居（通常業務の負荷と音声処理を同時に動かす状態）

### 実際の計算デバイス（`actual_device`）の分離

計画時に指定したデバイス（`requested_device`）とは別に、実際に計算が動いたデバイス（`actual_device`: `cpu`、`mps`、`ane`、`metal`、`coreml_ane`、`coreml_gpu`、`coreml_cpu`）を必ず記録します。同一の構成と負荷条件に異なる `actual_device` の結果を混ぜないこと、フォールバックが起きた場合は無申告で混ぜないことを検証器で確認します。

## 判定表と暫定目標

各測定条件では初回（`cold_seconds`）、反復 3 回（`warm_seconds`）、最大（`max_seconds`）、全音声工程のピークメモリ（`peak_memory_gb`）、メモリと swap の状態（下の「採用判定に使う記録書式」の項目。旧版との比較用の記録では `memory_pressure_level` と `swap_delta_mb`）、最古待ち時間（`oldest_queue_wait_seconds`）、復帰時刻（`recovered_at` および `recovery_verified`）を記録します。未実測値（`None`）は 0 に丸めません。

| 判定項目 | 暫定目標・条件 | 実測値 | 判定 |
| --- | --- | --- | --- |
| 30 分音声の処理時間 | 450 秒以内（`PROVISIONAL_30M_MAX_SECONDS = 450.0`） | 未実測 | 未判定 |
| 全音声工程のピークメモリ | 6.0 GB 以内（`PROVISIONAL_PEAK_MEMORY_GB = 6.0`） | 未実測 | 未判定 |
| 反復測定の回数 | 初回 1 回 + 反復 3 回以上（`MIN_WARM_REPEATS = 3`） | 未実測 | 未判定 |
| 通常業務への復帰確認 | 負荷終了後の復帰時刻と復帰確認（`recovery_verified = true`）があること | 未実測 | 未判定 |
| 重要発言の誤帰属（`speaker_misattribution`） | 分母定義あり、重大誤り 0 件、欠測 0 件 | 未実測 | 未判定 |
| 薬剤量（`drug_dosage`） | 分母定義あり、重大誤り 0 件、欠測 0 件 | 未実測 | 未判定 |
| 否定（`negation`） | 分母定義あり、重大誤り 0 件、欠測 0 件 | 未実測 | 未判定 |

重要発言の 3 区分では分母定義（`denominator_definition`）を明記し、途中中断や未完了の例も分母に含めます。

合成音声の採点器の独立採点（`critical_terms.independent_checks`）は、迷う場合を保留にします。採点対象外の話者の声が採点対象の発話と重なって認識された場合や、認識が句読点なしで2つの節を分けて出した場合は、誤りがなくても保留になることがあります。

## 採用判定に使う記録書式（schema 2、#2117）

採用判定（`review_ready`）は `schema_version: 2` の記録だけが対象です。`schema_version: 1` は旧版との比較表を作るための書式で、必ず保留になります。

記録の全体で、測定前に次を決めます。決まっていない記録は保留します。

- `criteria`: 最古待ち時間の上限 `max_oldest_queue_wait_seconds` と、決めた時刻 `defined_at`（`measured_at` 以前）。上限の値はまだ決まっていません。
- `target_conditions`: 採用する条件。`terminals`、`concurrent_speech_ratio`、`speaker_count`、`engine_version`、`send_interval_ms`、`speculative`（先行処理）、`separation`（分離方式）、`admission`（`admission_on` / `admission_off`）、`llm_model`、`llm_quantization`、`llm_context_tokens`、`llm_occupied_slots`、`actual_device`

各測定には次を記録します。

- `test_kind`: `normal` か `overload`。過負荷試験は通常性能の合格に数えません。過負荷でも、重大な誤帰属と原音の欠けは保留します。
- `conditions`: 実際の条件。同居は全項目、音声単独は LLM 以外の項目、通常業務単独は `llm_model`・`llm_quantization`・`llm_context_tokens`・`admission` が `target_conditions` と完全に一致する必要があります。`separation` だけは例外で、`target_conditions` との一致は選んだ候補に求め、ほかの候補は上の表の値で記録します。候補を選んでいない場合、`separation` が一致しない候補は合格に数えません。
- `actual_device` は、選んだ候補では `target_conditions` と一致する必要があります。候補を選んでいない場合、一致しない候補は合格に数えません。
- `llm_generation_overlap_seconds`: 音声処理と通常 LLM の生成が実際に重なった秒数。同居で0なら保留します（モデルの常駐だけの測定は数えません）。
- `min_headroom_bytes`、`max_pressure_level`（1・2・4）、`max_swap_delta_bytes`（開始時との差の最大）、`resource_observation_failures`。空きが2GiB未満、圧迫度が1を超える、swap 増が256MiBを超える場合は超過です。最古待ち時間が上限を超えた場合も超過として扱います。値の欠測と観測の失敗は、どの通常試験でも保留します。schema 1 の `memory_pressure_level`・`swap_delta_mb` を混ぜると保留します。
- `terminal_results`: 端末ごとの `completed`、`degraded`、`deadline_exceeded`、`critical_misattributions`、`source_audio_gaps`。音声単独と同居では台数分が必要で、欠けると保留します。未完了、縮退、期限超過、重大な誤帰属、原音の欠けは、1台でもあればその測定の失敗です。

通常試験の超過と端末の失敗は、次のように扱います。

- 通常業務単独の超過と、選んだ候補の超過・失敗は、記録全体を保留します。
- 選んでいない候補の超過・失敗は、その候補を合格に数えません。候補を選んでおらず、測った候補がすべて、どれかの負荷で超過か失敗があれば保留します。
- 通常業務単独の通常試験では端末の結果を検査しません。

過負荷試験では、資源の値と実行条件の一致を検査しません。端末の結果は台数分が必要で、保留の理由にするのは結果の欠け、重大な誤帰属、原音の欠けです。復帰の確認と完了の状態は、通常試験と同じように求めます。

結果には、使った閾値 `thresholds`、分母 `denominators`（測定数・端末数・不合格の端末数）、保留理由 `reasons` を返します。

## 採用保留・本番見送り条件

次のいずれかに該当する場合は、検証器が `decision = "hold"` を返し、本番への採用を見送ります。

- 必須例（重要発言の誤帰属・薬剤量・否定）に重大誤りまたは欠測が 1 件以上ある
- 負荷終了後の復帰時刻が不明、または復帰確認が取れていない
- 30 分音声の処理時間が 450 秒を超える、または全音声工程ピークメモリが 6.0 GB を超える（選んだ候補。候補を選んでいない場合は、測った候補がすべて目標を超えたとき）
- 比較対象の間で `pcm_sha256`、`actual_device`、OS、メモリ容量などの条件が食い違っている
- 必須試験項目の途中失敗、完了していない測定（中止・実行中など）、または反復 3 回未満の欠測がある
- 実測日時から有効期限（既定 30 日）を過ぎている、または未来時刻になっている
- 推奨結果を承認済みとして扱おうとしている、または #1330 の LLM 受入を音声の合格へ流用している
- 機械合成音声以外（`voice_source != "synthetic_tts_only"`）が含まれている

## 検査不能時の扱い

証跡ファイルの欠損・破損や読取りエラーなどで証跡検証器を実行できない場合は、`evaluate_acceptance_file()` が未実施記録（`status = "not_executed"`、`acceptance_status_1427 = "incomplete"`、`production_auto_stopped = False`）だけを返します。検査不能を理由に稼働中の本番機能を自動停止しません。管理者は原因を確認したうえで再検査し、問題が解消するまで新しい構成への切替えを見送ります。

## 未確定事項と記録様式（空欄・未実測）

以下は所有者の判断または M4 16GB 実機測定を待っている未確定事項です。

- 暫定目標（30 分 450 秒、ピーク 6.0 GB）を最終合格水準として確定するか、実測結果を見て調整するか
- `evaluation/homecare_inference_criteria.json` に登録する `core.visit_transcription_v2` の正式な合格水準と有効期限
- 採用候補（分離なし / pyannote MPS / FluidAudio 標準 / FluidAudio 短発話）の最終選定
- 患者・家族への説明文案と端末利用規程の最終確定

実機受入記録の空テンプレートは `mcs/homecare/eval/homecare_audio_acceptance.py` の `build_blank_acceptance_record()` で生成できます。

| 記録項目 | 現在の値 |
| --- | --- |
| #1427 受入ステータス | `incomplete`（未実測） |
| 測定実施日時 | （空欄） |
| 対象実機・OS・メモリ | Mac M4 16GB / OS （空欄） |
| 同一 PCM SHA-256 | （空欄） |
| 推奨候補（比較結果） | （空欄） |
| 所有者の適用承認 | 未承認（空欄） |

## 導入・切戻し・手動復旧手順

### 導入手順

1. 対象 Mac の空き容量、OS バージョン、CPU（arm64）を確認し、事前配置（`homecare_audio_staging`）で構成を配置します。事前配置だけでは設定は有効になりません。構成には次の条件があり、満たさない構成は配置を断ります。
   - 文字起こし（`asr_engine`）、時刻補正（`aligner_engine`）、話者分離（`diarizer_engine`）のうち、使う工程ごとに実行ファイルを指定します。複数の工程を兼ねる場合は共通の `engine` を指定できます。
   - 切替前の環境検査には `probe_engine` を指定します。省略する場合は、文字起こしの実行ファイルが[環境検査の呼び出し](../specs/homecare-local-inference.md#工程別の実行物の契約v3)も受け付けることを確認してください。
   - 時刻補正を使う構成には重み（`aligner_weights`）と辞書（`aligner_dictionary`）の両方を入れます。各工程の重みと辞書は実行ファイルに指定しません。
   - 統合の規則（`merge_rule`）は `asr_only`（話者を付けない）か `overlap_weighted` で、版は `1.0` です。話者分離を使う構成では `overlap_weighted` にします。
   - `params` で値を指定できるのは `overlap_weighted` の3項目だけです。`min_coverage_ratio` と `min_overlap_ratio` は0より大きく1以下、`min_dominance_margin` は0以上1以下にします。
   - 文字起こしの分割の長さ（`segmentation.window_sec`）を指定する場合は、2〜300秒にします。
2. 再検査（`homecare_audio_registry.inspect`）を実行し、配置した候補の整合性と利用条件の確認状態（`available`）を確認します。
3. 同一合成 PCM で診断比較（`homecare_audio_series_bench`）と M4 16GB 実機受入チェックを実施し、証跡検証器で保留要因がないことを確認します。
   各工程に専用の一時領域を割り当てる変更を含むため、変更前の測定や承認は使えません。更新時も測定と承認をやり直します。
4. 所有者が実測報告を確認し、`homecare_audio_approval.accept_v2_approval` に `confirm_human=True` と理由（`reason`）を指定して手動で承認記録を発行します。専用の対話 CLI はまだありません。
5. 管理者が承認済み構成を明示的に有効化（`homecare_audio_approval.activate_v2` または管理画面の構成切替予約）し、録音設定と文字起こし設定を有効にします。

### 切戻しと手動復旧

切戻しや停止の操作では既存の録音音声を再生成せず、在宅台帳データベースも巻き戻しません。

1. 話者分離だけを止める場合: 「分離なし（`diarization_none`）」構成の承認を済ませてから、話者分離設定を無効にするか、その構成へ切替えます。承認がないまま設定を無効にすると、訪問録音の文字起こしも受け付けません。既存の録音と文字は保持されます。
2. 承認済みの旧構成へ戻す場合: `activate_v2` で前の承認済み報告のダイジェストを指定し、現行参照（`active.json`）を旧構成へ戻します。ただし、実行物との取り決めが変わる前の承認（理由が `contract_changed`）には戻せません。測定と承認をやり直します。
3. 音声機能を一時停止する場合: `core.audio.transcription_enabled` または `core.audio.recording_enabled` を無効にします。既存の文字起こしと確定済み訪問記録は引き続き閲覧できます。
4. 承認期限切れや実体ファイル破損でどの構成へも復帰できない場合: 音声設定を無効のまま保ち、訪問記録は手入力で作成・保存・確定を継続します。
5. バックアップから台帳を復元した場合: 復元検知により録音・再生・文字起こし・会話要約が自動で保留されます。管理者が同意と撤回の引き継ぎを確認し、設定を再有効化して保留を解除します。
6. 再起動後に処理中ジョブが残った場合: 次回のジョブ取得時に孤立ジョブが自動で回収（`failed` 化）され、後続の予約ジョブが詰まらず進みます。必要に応じて手動で再文字起こしを実行します。

## 職種別の判断と役割

- 管理者: 事前配置・再検査・比較の実行、承認済み構成の切替えと切戻し、バックアップ復元後の保留解除、権限失効と端末管理を担います。
- 薬剤師: 訪問前の同意確認、録音と「ここに印」の操作、元の発言と下書きの照合、薬名・数量・否定・個別確認の修正、訪問記録の確定、急ぎの連絡判断を担います。
- 事務・他職種: 許可された権限の範囲で予定・下書き補助や閲覧を行いますが、訪問記録の確定や構成切替えは行いません。録音や要約が使えない場面でも、通常の手入力と連絡経路をそのまま使います。
