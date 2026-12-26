# まちそいの画面例

まちそい v1.5.2の画面例は50枚です。患者、施設、職員、投稿、測定値、薬品、処方はすべて架空です。次の18枚は[README](../../../README.md#screens)でも紹介しています。朝3包、夕1包の残薬を確認してほしいという依頼を、複数の画面で追えます。

| 場面 | 画像で見る操作 |
|---|---|
| [チャット](chat.png) | 全患者の新着、患者の列、「処方・経過」を並べる |
| [時系列](timeline.png)・[確認事項](checks.png)・[原文](source.png) | 同じ患者の経過から残薬の報告を選び、投稿を開く |
| [今日](today.png)・[スマホの今日](today-phone.png) | 依頼と担当、台帳のお知らせを確認する |
| [アイコンの説明](mobile-help.png)・[連絡とタスクの作成](mobile-create.png) | スマホで名前の左にある「？」を開く。「＋」から連絡かタスクを選ぶ |
| [全体検索](search.png) | 「残薬」と入力し、5種類の記録の件数を確認する |
| [患者](patients.png)・[施設](facilities.png)・[患者情報](patient.png) | 直近7日の変化、ユニットごとの入居者、個別の注意事項を見る |
| [処方履歴](history.png)・[医薬品の検索](drug-search.png)・[処方入力](prescription.png) | 同じ剤に薬品を2つ入れ、用量の内訳を開く。処方日は入力前 |
| [訪問予定](visits.png)・[訪問メモ](visit-record.png)・[事業所内の連絡](message.png) | 職員ごとの7日分の訪問件数と、薬剤師2人の共通の空き時間を確認する。訪問を選んでメモを入力する。訪問時間の変更を希望する連絡に返信を入力する |

[残薬確認の流れ](careboard-day.svg)は操作の順を描いた説明図です。[別の人数・施設構成で見る説明図](../v150-homecare/README.md)もあります。

## マニュアルで使う画面例

[利用者マニュアル](../../guides/manual/README.md)には上の18枚と次の32枚を掲載しています。体験版で試せる操作と、職員としてログインしたときに使える機能を分けて説明しています。

| やりたいこと | 画面を開く |
|---|---|
| 体験版で登録から保存まで試す | [最初の案内](demo-start.png)・[登録前](demo-patient.png)・[検索結果](demo-result.png)・[保存した訪問メモ](demo-memo.png)・[初期化の確認](demo-reset.png) |
| 導入を準備し、収集を確認する | [導入方法の選択](setup-request.png)・[システムの状態](system-overview.png) |
| 職員を登録する | [一覧で検索](staff-list.png)・[登録前の確認](staff-check.png) |
| 職員本人がログインする | [個人端末](login-personal.png)・[登録コード欄](login-code.png)・[パスキー登録](login-passkey.png)・[共用PC](login-shared.png) |
| 担当者に引き継ぐ | [タスクの経過メモ](task-progress.png)・[申し送りの共有先](handoff-target.png) |
| 薬局と訪問先の位置を確かめる | [地図の準備](map-setup.png)・[患者と施設](map-directory.png)・[今日の5地点](map-visits.png) |
| 薬局に戻るまでの予定を比べる | [休憩を含む経路](route-day.png)・[時刻の試算](route-stops.png)・[自動提案の条件](route-proposal.png) |
| 訪問記録から報告書を作る | [確定した記録](visit-confirmed.png)・[従来の様式での確認](report-review.png)・[新しい様式の宛先](report-selected.png)・[関係機関が未登録の場合](report-missing.png) |
| 報告を渡した記録を残す | [宛先別の状態](report-status.png)・[提供した日と方法](report-delivery.png) |
| 通知や端末の設定を確認する | [スマホの職員名メニュー](operator-menu.png)・[通知設定](notification-settings.png)・[管理者向けの端末操作](device-help.png) |
| 更新前の準備をする | [台帳の写しと添付ファイル](backup-status.png)・[更新する時刻](update-time.png) |

地図には OpenStreetMap contributors のデータ（ODbL 1.0、Geofabrik 配布）を使っています。地点は架空で、実在の住居や施設とは関係ありません。画像の出典表示も残してください。

## 画面を撮り直すとき

1. 開発用の作業ツリーで空のブラウザープロファイルを使います。実際の事業所のURL、保存済みのログイン情報、実データを加工した例は使いません。外部への通信は遮断します。
2. 体験版では見本のデータと地図を手元に用意します。患者の登録やメモの保存は、撮影用タブの中だけで試します。画面を初期化しても実際のMCSや事業所の台帳には接続しません。
3. 職員が使う画面は[まちそいの表示処理](../../../mcs/views/local_chat/)に、架空の台帳や設定を読み込ませます。閲覧用の応答は患者ID、日付、部屋、予定をそろえ、保存や送信を遮断します。ログイン画面や更新の予約は入力欄や確認画面までにとどめます。端末を登録したり、更新を申し込んだりしません。
4. PCでは入力欄と操作の結果が見える幅、スマホでは幅390pxを基本に撮影します。個々の欄を説明するときは、その部分だけを撮影できます。文字の欠けや横はみ出し、意図しない情報の写り込みがないかを確認します。
5. [操作ガイド](../../guides/LOCAL_CHAT.md)と実際の画面を照合し、画像と説明、代替テキスト、[掲載する画像の一覧とSHA-256](../../../scripts/development/manual_site/screens.json)を一緒に更新します。
