## [1.5.0] — 2026-12-10

**朝の配信を1通のブリーフへ統合**

朝の配信を定期まとめへ合流できるようにし、静かな朝は送信しません。更新中の再起動と重なる通知は延期します。

| 以前 | v1.5.0 | 利用者のメリット |
| --- | --- | --- |
| 日次サマリーと定期まとめが分かれ、朝の確認先が2つあった | まとめ配信が有効な環境では、要対応と本日訪問の注意を朝の1通に合流 | 朝に見る場所を1つに絞れます |
| 要対応も新着もない朝にも日次サマリーが届いた | 完全に静かな朝は送信せず、省略を記録 | 必要な朝だけ通知を確認できます |
| 更新中の再起動と通知送信が重なると、配送結果が不明になることがあった | 再起動の保留がある間は送信を延期 | 同じ通知を二重に送らず、結果不明を減らします |

![v1.5.0の朝ブリーフ：日次サマリーと定期まとめに分かれていた朝の情報を1通へ合流し、静かな朝は送信しない流れ](https://github.com/yusuketakuma/hermes-mcs/releases/download/v1.5.0/morning-brief-v150.png)

図は合成の説明図で、実画面や測定結果ではありません。

### 改善

- **朝の配信を1通のブリーフへ統合**
  日次サマリーを2段構成の朝ブリーフへ刷新し、まとめ配信が有効な環境では朝の1通に要対応と本日訪問の注意を同梱します。重複整理・単独日次サマリーの抑止・静かな朝の省略は既定で有効です。設定画面と診断で配信形態と無効化方法を示します。

### 不具合修正

- **Hermes再起動の直前に通知送信が始まることがある問題を修正**
  テキスト通知の各送信を始める直前にもHermes再起動の保留記録を確認し、再起動予定があれば送信子プロセスと送信中マーカーを作らず次回へ延期します。定期処理の開始時だけでは間に合わない競合を狭め、再起動と送信が重なったときに配送結果不明へ進むことを防ぎます。

### 更新時の注意

- 追加操作は不要です。延期された通知は次回以降の定期処理で送信されます。

- Hermes gatewayとworker、standaloneの常駐処理の再起動で適用され、朝の合流・単独の日次サマリーの抑止・静かな朝の省略は更新直後から既定で有効です。日次サマリーとまとめ配信の重複を残す場合はdaily_digest.compact_with_periodic=false、静かな朝も送る場合はdaily_digest.skip_when_quiet=false、朝スロットへ要対応を載せない場合はperiodic_summary.morning_brief=false、両方を送る場合はperiodic_summary.morning_brief_suppress_digest=falseを設定してください。

### 技術詳細

<details>
<summary>技術詳細・根拠を表示</summary>

#### コード整理（R1〜R6）

- R1: 朝ブリーフの集計と臨床区分判定を notify_morning_brief.py へ共通化し、日次サマリーとまとめ配信で同じ判定を使います。
- R2: run_check の backup・upkeep・log rotation などの保全処理を run_check_housekeeping.py へ分離しました。
- R3: adapters/sdc の契約判定と root 状態の読み書きを contract_primitives.py / state_io.py へ共通化しました。
- R4: 通知の描画状態・OCR描画補助・送信 receipt/retry 分類・spool 配置を責務別モジュールへ分離し、adapter側とcore側の配置表の一致をテストで固定しました。
- R5: provider_settings を files/model/read/write へ分割し、旧版probeが参照する定数の互換を残しました。
- R6: LLM形式判定cacheのテスト間汚染を防ぐ共通fixtureを整備しました。
- あわせて recovery closure と release-owner inventory の依存を現行sourceへ合わせ、実行時copy漏れを防ぎました。
- これらは内部整理で、通知の宛先分離・card描画・DB schemaの公開契約は変えません。

#### Hermes再起動の直前に通知送信が始まることがある問題を修正

- LINE WORKS・standaloneの直接送信はHermes再起動の影響を受けないため、従来どおり送信します。
- 合成テストはtests/ingest/test_gateway_restart_pause.pyに残しています。
- 根拠: mcs/notify/notify_flush.py、mcs/notify/notify_sender.py、tests/ingest/test_gateway_restart_pause.py

#### 朝の配信を1通のブリーフへ統合

- 朝のまとめ配信と通知行がDBへ保存できた日だけ単独の日次サマリーを抑止し、まとめ配信の失敗・無効・専用宛先の未設定時は日次サマリーへ戻ります。
- 要対応も新着もない完全に静かな朝は送信せず、日次サマリー側の省略はnotify_outboxへsuppressedとして記録します。
- morning_briefのartifactには患者名や本文を保存せず、project ID・区分・件数・時刻だけを保存します。表示時のprivacyとアーカイブ除外は新着一覧と同じ基準です。
- settings list・setupの詳細コース・setup checkで、朝の配信形態と4つの既定オン設定を確認・変更できます。
- 通知集計の共通部分はnotify_morning_brief.pyへ切り出し、日次サマリーとまとめ配信で同じ臨床区分判定を使います。
- 在宅台帳homecare.dbは読取り専用で、無い・読めない環境でも朝の配信全体は止めません。
- 根拠: mcs/notify/notify_morning_brief.py、mcs/notify/notify_digest.py、mcs/notify/notify_periodic_summary.py、mcs/core/summary_schedule.py、mcs/ingest/run_check.py、mcs/ops/settings_cli.py、mcs/ops/setup/setup_wizard.py、mcs/ops/mcs_setup.py、docs/guides/SETTINGS.md、docs/guides/USER_GUIDE.md

</details>
