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

## VA49 多人数話者分離の測定台帳（#1708）

2027-01-01 に `group/devin-v154-speaker-bench-1708` の基点 `85c3bfdd65048d4caf6d1fef00b5a9dc269b22e5` で、#1687/#1714 の合成台本と検証器を再実行しました。対象コーパスは `evaluation/homecare_visit_multiperson_cases.json`、SHA-256 は `b1bae6243eb1c2ed3cf39fa9a9499e5b97e41fe3c50707f1742007668d81ce14` です。実患者・実職員の声、外部推論、実モデルの自動取得は使っていません。

### 音響評価の欠測理由

この実行環境は Linux x86_64 のクラウドセッションで、#1687 の手順が前提にする macOS 標準の `/usr/bin/say` は存在しません。したがって承認済み合成音声の一覧を取得できず、`homecare_audio_multiperson_bench.run_multiperson_benchmark(..., installed_voices=None, runner=None)` は 4/6/10人の auto・known をすべて `audio_eval_status = "unexecuted"`、`unexecuted_reason = "voice_list_unavailable"` と返しました。この実行には承認済み音響推論ランナーも渡せませんでした。

したがって、人数別 DER・cpCER・発言者混同率・重要発言未割当・過分割・自動認識後の実測修正秒・ピークメモリはいずれも未測定です。欠測を合格、0件、製品の人数上限とは扱いません。1/2/3人の対照もこの環境では音響未実測ですが、多人数の欠測が通常訪問の受入を止めることはありません。会議録音の有効化・声紋照合・別録音照合には使えません。

### UI fixture で確認できた修正負担の目安

音響評価は未実施ですが、完全合成の手動修正 fixture は人数ごとに評価できました。`manual_fix_seconds` は台本に入っている参照値で、自動認識結果を人が修正した実測時間ではありません。実測値として #1710 へ渡せるのは「未測定」だけです。

| 人数 | 台本の条件 | auto/known の音響評価 | fixture の統合・分割・再割当 | fixture 参照修正秒 | 実測修正秒 |
| --- | --- | --- | --- | --- | --- |
| 4人 | 同職種2人、短い相づち、同時発話、訂正、発言量の偏り、無音 | 両方とも `unexecuted` / `voice_list_unavailable` | 統合0・分割1・再割当2・計3操作 | 48.0秒 | 未測定 |
| 6人 | 同職種2人×2組、短い相づち、離席と復帰、同時発話、訂正、発言量の偏り、録音中断、無音 | 両方とも `unexecuted` / `voice_list_unavailable` | 統合2・分割3・再割当3・計8操作 | 85.0秒 | 未測定 |
| 10人 | 同職種2人×3組、短い相づち、離席と復帰、同時発話、訂正、発言量の偏り、録音中断、無音 | 両方とも `unexecuted` / `voice_list_unavailable` | 統合1・分割3・再割当4・計8操作 | 165.0秒 | 未測定 |

### 話者ラベル修正の訪問間分離

`tests/homecare/test_visit_audio_speaker_roles.py::test_a_speaker_role_correction_does_not_reach_another_visit` で、午前の訪問に保存した匿名話者 `S1` の役割と表示名が、同じ患者の午後の訪問へ出ないこと、午後の訪問番号に午前の録音IDを付けた遅着・誤対象の保存が `not_found` で拒否され書込みが残らないことを固定しました。話者ラベル修正は訪問・録音・患者の3項が一致する対象だけに限定されます。

### 再現条件

次の完全合成・読取り専用の Python 片で同じ欠測判定を再実行できます。先頭で `mcs/homecare/eval` を import 経路へ足し、コーパスと人数別集計だけを表示します。

```sh
python3 - <<'PY'
import sys
sys.path.insert(0, "mcs/homecare/eval")
import homecare_audio_multiperson_bench as mp
corpus, digest = mp.load_multiperson_corpus()
report = mp.run_multiperson_benchmark(corpus["cases"], installed_voices=None, runner=None)
print(digest)
for count in ("4", "6", "10"):
    for mode in ("auto", "known"):
        bucket = report["by_speaker_count"][count][mode]
        print(count, mode, bucket["audio_eval_status"], bucket["unexecuted_reasons"], bucket["ui_fixture_only"])
for case in corpus["cases"]:
    if case["speaker_count"] in (4, 6, 10):
        entry = report["by_mode"]["auto"][[r["case_id"] for r in report["by_mode"]["auto"]].index(case["id"])]
        print(case["speaker_count"], entry["ui_fixture"])
PY
```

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

### 分離する 3 負荷条件

1. `normal_ops_only`: 通常業務単独（音声処理を動かさない基準負荷）
2. `audio_only`: 音声単独（通常業務の負荷を加えない状態）
3. `coexistence`: 同居（通常業務の負荷と音声処理を同時に動かす状態）

### 実際の計算デバイス（`actual_device`）の分離

計画時に指定したデバイス（`requested_device`）とは別に、実際に計算が動いたデバイス（`actual_device`: `cpu`、`mps`、`ane`、`metal`、`coreml_ane`、`coreml_gpu`、`coreml_cpu`）を必ず記録します。同一の構成と負荷条件に異なる `actual_device` の結果を混ぜないこと、フォールバックが起きた場合は無申告で混ぜないことを検証器で確認します。

## 判定表と暫定目標

各測定条件では初回（`cold_seconds`）、反復 3 回（`warm_seconds`）、最大（`max_seconds`）、全音声工程のピークメモリ（`peak_memory_gb`）、メモリ圧（`memory_pressure_level`）、swap 差（`swap_delta_mb`）、最古待ち時間（`oldest_queue_wait_seconds`）、復帰時刻（`recovered_at` および `recovery_verified`）を記録します。未実測値（`None`）は 0 に丸めません。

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

## 採用保留・本番見送り条件

次のいずれかに該当する場合は、検証器が `decision = "hold"` を返し、本番への採用を見送ります。

- 必須例（重要発言の誤帰属・薬剤量・否定）に重大誤りまたは欠測が 1 件以上ある
- 負荷終了後の復帰時刻が不明、または復帰確認が取れていない
- 30 分音声の処理時間が 450 秒を超える、または全音声工程ピークメモリが 6.0 GB を超える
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
