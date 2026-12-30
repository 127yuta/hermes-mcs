# まちそい

**一人の暮らしに、まちで寄り添う。**　「まちそい」は「まち」と「寄り添い」を合わせた名前です。

在宅医療に携わる薬局の職員が、MedicalCareStation（MCS）の連絡を患者ごとに読み、訪問の準備や申し送りに使うアプリです。投稿・返信・添付は薬局のMacに保存します。

**[体験版](#demo)** · [利用者マニュアル](docs/guides/manual/README.md) · [導入](#quickstart) · [更新](#upgrade) · [スマホ](#mobile) · [機能](#features)

<a name="screens"></a>

![まちそいのチャット。全患者の新着、選んだ患者の投稿、残薬の報告と処方の経過を左から順に表示](docs/screenshots/careboard/chat.png)

[画面例50枚](docs/screenshots/careboard/README.md)は、架空のデータを使ってv1.5.2で撮影しました。v1.5.3では一部のボタン名や配置が変わります。

<a name="demo"></a>

[ブラウザでまちそいを試す](https://machisoi-demo.phcs.workers.dev/) · [マニュアルを検索する](https://machisoi-manual.phcs.workers.dev/)

体験版はインストールもログインも不要です。北九州市の全7区に架空の患者100人がいる薬局で、患者登録、処方入力、訪問マップ、メモの保存を試せます。再読み込みすると初期状態に戻ります。実際の個人情報は入力しないでください。

[使い方ダイジェスト](docs/guides/manual/digest.md)で一日の流れを確認し、[画面付きの練習手順](docs/guides/manual/practice.md)に沿って操作を試せます。困ったときは[エラーコード集](docs/guides/manual/errors.md)を開いてください。[画面例](docs/screenshots/careboard/README.md)はすべて架空のデータで作成しました。公開サイトと手元の版が違う場合は、お使いの版の手順を確認してください。

Claude CodeやCodexを使う方は「[インストールするためのプロンプトを作る](docs/guides/manual/README.md#インストールするためのプロンプトを作る)」を開いてください。Macの状況を選ぶと、そのまま貼り付けられる依頼文ができます。

> AIエージェントで導入・更新・復旧する場合は、最初に [docs/guides/AGENT_START.md](docs/guides/AGENT_START.md)（[raw](https://raw.githubusercontent.com/127yuta/machisoi/main/docs/guides/AGENT_START.md)）を読んでください。

<a name="homecare"></a>

## 残薬の確認を頼まれたら

> お薬カレンダーに朝の薬が3包、夕の薬が1包残っています。次の訪問で残薬の確認をお願いします。

MCSに届いたこの依頼を例に、訪問前の確認から申し送りまでをたどります。

![依頼の原文を読む、患者情報と処方歴で訪問に備える、訪問先で残薬を確かめてメモする、連絡・タスクで申し送る](docs/screenshots/careboard/careboard-day.svg)

| したいこと | 開く画面 |
|---|---|
| 依頼の原文を読む | [チャット](#chat) |
| 誰が対応するか決める | [今日](#today) |
| 訪問前に変更点を確かめる | [患者・施設](#patients) · [処方履歴](#prescriptions) |
| 訪問時刻を決め、結果を残す | [訪問予定・地図・訪問メモ](#visits) |
| 外出先で調べる、引き継ぐ | [スマホの操作](#mobile) · [検索・連絡・タスク](#handover) |

[外部通知](#notifications) · [データの行き先](#data) · [対象版](#release) · [ガイド](#docs)

<a name="mobile"></a>

### スマホで操作する

画面の切り替えは下のメニューから。上のバーで操作に迷ったときは、**名前の左の「？」** を押してください。アイコンの説明が開きます。もう一度押すと閉じます。

| 操作 | できること |
|---|---|
| 虫眼鏡 | 患者名やキーワードで全体を検索 |
| ＋ | 「連絡を書く」か「タスクを作成」を選択 |
| ベル | 通知を確認。数字は未読の件数 |
| 名前 | 表示する患者の範囲や設定を変更 |

![スマホで「？」を開き、検索、作成、通知、操作者と設定の説明を表示](docs/screenshots/careboard/mobile-help.png) ![「＋」を押して事業所内の連絡かタスクの作成を選ぶ画面](docs/screenshots/careboard/mobile-create.png)

「操作者」と表示されているときは、ここから自分の名前を選びます。使える操作は権限や設定で変わります。[スマホで使う](docs/guides/LOCAL_CHAT.md#スマホで使う)

<a name="chat"></a>

### チャットで原文を読む

最初の画面は通常「MCSチャット」です。「すべての患者」で新着の要約を読み、気になった投稿の原文を開きます。患者名を選ぶと、その人の投稿と返信が隣に並びます。

患者とMCSの個人用の部屋を照合できると、患者の列で「処方・経過」を開けます。薬局機能がない場合の表示は「経過」です。

<details>
<summary>残薬の報告から元の投稿を開く</summary>

1. 「時系列」で、依頼の前後に届いた報告や処方の変更を読みます。
2. 「確認事項」で「残薬・服薬」を開き、朝3包、夕1包という記載を確かめます。
3. 「原文」で投稿者と時刻を確認します。投稿を閉じると、開いていた内訳に戻ります。

![時系列。体温、残薬の報告、依頼と処方を日付ごとに表示](docs/screenshots/careboard/timeline.png) ![確認事項で残薬・服薬と依頼・返答を開いた画面](docs/screenshots/careboard/checks.png)

![元の投稿で朝3包、夕1包という記載を確認](docs/screenshots/careboard/source.png)

訂正前の記載や測定日が分からない記載も「確認事項」で確かめられます。

</details>

**スタンプは共有のMCSアカウントから送信します。** 許可を受けた職員が押すと、確認画面を挟まずに操作を受け付けます。別のスタンプを押すと切り替わり、選択中のスタンプをもう一度押すと取り消せます。結果が分からないときは再送せず、「更新」で投稿とスタンプを確かめてください。

<a name="today"></a>

### 「今日」で担当を決める

「MCSの確認項目」で依頼の本文と返信を読み、引き受けるときは「自分が担当する」を選びます。患者別の「台帳のお知らせ」もここで確認できます。画面上部には次の訪問と事業所内の未読通知、期限超過・未完了のタスクが並びます。

<details>
<summary>確認項目を順番に開き、1日の締めを記録する</summary>

![今日の対応。左に残薬確認などの依頼と担当のボタン、右に患者別の台帳のお知らせ](docs/screenshots/careboard/today.png)

- 「巡回をはじめる」を押すと、確認が必要な項目を1件ずつ開けます。本文と返信を読んだら「確認を記録」、自分が引き受けるなら「自分が担当する」を選びます。一覧から確認するときは「確認を記録…」で原文を開きます。
- 電話などで対応したときは、MCSの外で済んだことを手段・理由と一緒に記録できます。
- 「絞込み・締め」から「今日を締める」を押すと、確認状況と未集計の部屋数が分かります。内容を確かめて「今日の締めを記録」を押します。未取得の投稿がある部屋は一覧で確認できます。確認の記録がないだけでは、対応が済んだかどうかは分かりません。

</details>

<a name="patients"></a>

### 訪問先と前回からの変化を確かめる

「患者」から「直近7日の変化」を開くと、薬の変更、退院、依頼、訪問予定を日付ごとに確認できます。患者を選んだら、氏名と患者IDを照合し、「患者情報」で注意事項、アレルギー・副作用の記録、訪問先、担当者を確認します。

<details>
<summary>患者ごとの1週間、訪問先、施設の入居者を見る</summary>

![直近7日の変化。患者ごとに退院、薬の変更、依頼、訪問予定があった日を表示](docs/screenshots/careboard/patients.png)

13時30分に訪問する患者の注意事項には、お薬カレンダーの場所が書かれています。「MCSの投稿・背景を開く」から元のやり取りを読み直せます。

![患者情報で、お薬カレンダーの場所、連絡先、訪問時刻、担当者を確認](docs/screenshots/careboard/patient.png)

「施設」のボードではユニットごとに入居者を確認できます。この例では東棟の5人のうち2人に確認項目があります。

![施設のボードで東棟を選び、入居者別に1週間の変化と確認項目を表示](docs/screenshots/careboard/facilities.png)

</details>

<a name="prescriptions"></a>

### 処方を比べる・登録する

薬局では患者の「登録内容」から「処方」を開きます。処方日と処方元を選び、薬品名、用量、用法、日数・回数、服用期間を剤ごとに確認できます。

<details>
<summary>処方履歴を見て、同じ剤に薬品を追加する</summary>

![12月23日の処方履歴。同じ剤に薬品が2つあり、服用期間は確定待ち](docs/screenshots/careboard/history.png)

新しい処方は、幅の広い画面で「＋ 処方を受け付ける」から入力します。前回の内容をもとにする場合は「前回Do」を選び、処方元と今回の日付を確認します。

![薬品名・規格の検索候補。名前と単位、剤形を見比べ、最近の薬を確認](docs/screenshots/careboard/drug-search.png)

| 操作 | 入力方法 |
|---|---|
| 医薬品を選ぶ | 規格・剤形も確認し、候補を <kbd>↑</kbd> <kbd>↓</kbd> で選び、<kbd>Enter</kbd> で決定します。単位は医薬品マスターから読み取ります |
| 同じ剤に追加する | 「＋ 薬品を追加」または <kbd>Shift</kbd>+<kbd>Enter</kbd> を使います。用法が違うときは新しい剤を作ります |
| 用法・用量を確かめる | 電子処方せんの記録条件に沿って用法を選び、必要に応じて用量の「内訳」で1回量などを入力します |
| 前回との違いを確認する | 履歴の「写す」から「前回との違い」を選ぶと、同じ処方元の前回分と比較できます。臨時処方は比較の対象外です |

![前回の処方をもとに同じ剤に見本錠Aと見本錠Bを入力し、1回量の内訳を表示。処方日はまだ入力していない](docs/screenshots/careboard/prescription.png)

常駐モードで「処方せんQR・電子お薬手帳QRから処方の入力を始める」を有効にすると、スマホでも「QRを読む」を使えます。電子お薬手帳QRの場合は、事業所の医療機関等コードも登録してください。コードを読んだ時点では、処方はまだ登録されません。

まちそいで処方を登録すると、[調剤ボード](docs/guides/LOCAL_CHAT.md#調剤ボードで作業を進める)に指図ができます。工程や配達予定日で絞り込んで、次の作業を確認できます。

</details>

登録前に患者名、アレルギー・副作用歴、処方日、薬品と用法・用量を原本と照合します。画面例は入力途中です。写した内容には患者名が入るので、貼り付け先にも注意してください。

<a name="visits"></a>

### 訪問を予定し、結果を記録する

「訪問」で日付を選ぶと、当日の予定が時刻順に並びます。13時30分の予定から「チャットを開く」を押すと、訪問前に残薬確認の依頼を読み直せます。

<details>
<summary>職員の予定を比べて、共通の空き時間を探す</summary>

職員名のタブを選ぶと、その人の予定と、日ごとの訪問件数、7日分の合計を確認できます。会議の時間を決めるときは「空き時間」で出席する職員を選びます。「7日間で探す」を押すと、全員が空いている最初の時刻が日ごとに分かります。候補を選ぶと、時刻と出席者を会議の入力欄に引き継げます。

![担当者の7日間の予定は35件。選んだ薬剤師2人が30分間集まれる候補が3件](docs/screenshots/careboard/visits.png)

[訪問先との約束を調整する](docs/guides/LOCAL_CHAT.md#日ごとの予定を調整する)ときは、その訪問の「変更」から7日分の空きを探せます。担当を変えずに時間をずらすことも、同じ時刻で別の日を探すこともできます。同じ職員のほかの訪問と重なる場合は、保存前にお知らせします。

</details>

<details>
<summary>訪問順と昼休憩を地図で確認する</summary>

「訪問マップ・ルート」で「自動提案・緊急訪問」を開き、担当薬剤師と日付を選んで「ルートを提案」を押します。地図の番号と訪問先の一覧で、訪問順や帰着の見込みを確認できます。予定が変わるのは、[提案の内容を確認して反映したとき](docs/guides/LOCAL_CHAT.md#担当薬剤師の訪問日とルートを提案する)です。

![北九州市の地図で訪問先A〜Jを青い番号1〜10で表示。5件目の後で薬局に戻る道を橙の線で示し、右の一覧に12時〜13時の昼休憩を表示しています。](docs/releases/v1.5.2/kitakyushu-route-v152.png)

北九州市の5区にまたがる10か所を回る仮のルートです。9時に出発し、5件目を終えて11時40分に薬局へ戻ります。12時から1時間の昼休憩を取り、13時に再出発します。各訪問に15分、予備に5分ずつ取ると、実際の道路での走行距離は53.0km、帰着は15時37分の見込みです。

正午に薬局で休めないときに、時間をずらして薬局へ戻るか、直前の訪問先付近で休憩するかは、[事業所の設定](docs/guides/LOCAL_CHAT.md#昼休憩と訪問順を地図で確認する)で選べます。

出発地と訪問先には公共施設の公開住所だけを使いました。患者の住所は使っていません。訪問先A〜J、担当者、IDと予定は架空です。

地図は [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright/ja)（ODbL 1.0）。[Geofabrikの九州版](https://download.geofabrik.de/asia/japan/kyushu.html)（2026年12月22日配布）を使いました。訪問先の位置は、北九州市の[公開データ（2026年5月1日時点）](https://data.bodik.jp/dataset/401005_hinanbasyo/resource/6f74fc5e-b986-460c-ac21-82889dc2450d)（CC BY）から10地点を選んで使いました。

</details>

<details>
<summary>訪問前の申し送りから、訪問メモ、報告書の作成まで</summary>

患者ごとの訪問予定や訪問履歴から「訪問を始める」を開くと、申し送りを確認して、出発や到着を記録できます。訪問先では、処方箋を受け取った経路や、薬ごとの残薬を記録できます。

患者の「訪問・業務」から対象の訪問を開きます。残薬を薬袋と照合した結果は「メモを保存」で残せます。次回の確認が必要なら「タスク作成」を選びます。

![13時30分の訪問。朝3包、夕1包の残薬を確認してメモを入力したところ。未保存の状態](docs/screenshots/careboard/visit-record.png)

患者の「報告書」で「＋ 訪問の報告書を作る」を押し、確定した訪問記録を選びます。PCでは左で入力すると、右半分の書面に変更が反映されます。画面が狭いときは「書面プレビューを開く」を押します。プレビューを開いても、確定や送信は行いません。

初期設定では宛先ごとに1通ずつ作ります。管理者が事業所の設定で「訪問の報告書に新しい様式を使う」を有効にしたら、画面を更新してください。同じ画面で複数の宛先の下書きをまとめて作れます。以前の報告書は元の様式で開きます。

</details>

**メモを保存しても、予定は実施済みになりません。** 訪問した職員を指定し、状態を「実施」に変えてから、確認画面で「実施として記録」を押します。

薬剤師の資格が必要な訪問の「実施」、訪問記録や報告書の確定には、[常駐モード](docs/guides/LOCAL_CHAT.md#スマホから使う常駐モード)での職員のログインが必要です。ログインせずに開いたまちそいでは保存できません。

<a name="handover"></a>

### 外出先で調べる・引き継ぐ

- [全体検索](docs/guides/LOCAL_CHAT.md#全体検索で記録を探す)で「残薬」を探すと、種類ごとに結果が並びます。投稿だけを読むには「MCS投稿」を選びます。種類が折りたたまれているときは、先に「5種類を展開」など、種類の数が付いたボタンを押します。
- スマホでは「＋」、パソコンでは「連絡・タスク」から連絡やタスクを作れます。連絡の共有先の初期値は「事業所全体」です。表示中の患者は自動では入りません。送る前に共有先と関連患者を確認してください。
- 連絡を読んだら「確認しました」を押します。「要返答」の相談への対応を終えたら「解決済みにする」を選びます。交代時には「シフト申し送り」で残っている仕事を確認できます。

<details>
<summary>スマホで依頼を引き受け、記録を探し、同僚に返信する</summary>

![「今日」で残薬確認の依頼と「自分が担当する」を表示](docs/screenshots/careboard/today-phone.png) ![「残薬」が一致したタスク、通知、患者情報、訪問・予定、MCS投稿の件数を表示](docs/screenshots/careboard/search.png)

![事業所内の連絡。訪問時間の相談に返信を入力したところ。送信前の状態](docs/screenshots/careboard/message.png)

</details>

<a name="features"></a>

## ほかにできること

| 場面 | 機能 |
|---|---|
| 外出先で確認する | [個人端末や承認済みの共用PC](docs/guides/LOCAL_CHAT.md#固定urlとパスキーでログインする)から開きます。閲覧できる患者の範囲は職員共通です。編集できる内容は、接続方法と職員の権限・資格によって変わります |
| 以前の記録を探す | [全体検索](docs/guides/LOCAL_CHAT.md#全体検索で記録を探す)で患者台帳、投稿、添付、連絡、タスク、訪問、処方などをまとめて探せます。画像やPDFは、文字認識（OCR）の結果から添付を開けます |
| 投稿の要点を確かめる | 新しい解析方法で読み取った投稿では、原文で確認できた内容を最大3件、合計60文字まで要約に表示します。明細で元の記載と照らし合わせられます |
| 訪問を組み直す | 繰り返しの予定を立てたり、急な訪問の空き時間を探したりできます |
| 訪問の順番を決める | 担当者ごとに訪問順と帰着の見込みを試算し、[地図](docs/guides/LOCAL_CHAT.md#訪問マップルート)で確かめます。計算はこのMacの中で行い、予定は自動で変わりません。道路を使った試算には、管理者が設定から取得した地図データか、独自の道路データを含む地域ファイルが必要です |
| 計画と報告をまとめる | 薬学的管理指導計画、訪問記録、医師・ケアマネジャーへの報告を台帳で扱います。確定前の計画書には「下書き」と入ります |
| 在宅協力薬局と連携する | 利用状態、代行案件、月次精算、実績報告を管理します。職員が患者と対応付けた部屋の定型投稿だけを患者情報や案件に反映します。共用の部屋や未確認の部屋では患者未確定の記録として保存します |
| 解析の進み具合を確認する | 管理者は「LLM稼働状況」で、投稿の解析状況、患者要約を公開した人数、ローカルとクラウドの通信結果を確認できます。[クラウドのAPIキーを登録する](docs/guides/CLOUD_LLM.md#まちそいでapiキーを登録する)と、設定に応じて患者情報の外部送信や課金が始まる場合があります |
| 新しい版に更新する | v1.5.3への更新は、[配信元のMacで再導入](docs/guides/UPGRADE_AGENT.md#v153-へ更新するとき)します。画面から更新できる版では、登録した開発者が[更新の管理](docs/guides/LOCAL_CHAT.md#画面から更新する)で、変更点と影響を確認し、更新を予約できます。始まるまでは取り消せます。職員は「システムの状態」の[システムのお知らせ](docs/guides/LOCAL_CHAT.md#システムのお知らせを読む)で予定と結果を読めます |
| 職員の権限を管理する | 管理者が職員の資格・権限・在籍状態を管理します。閲覧専用の接続では台帳を編集できません |

在宅台帳の保存先はこのMacの `data/homecare.db` です。操作の詳細は[まちそいと職員認証](docs/guides/LOCAL_CHAT.md)と[利用者ガイド](docs/guides/USER_GUIDE.md)を参照してください。

<details>
<summary>管理者向けの設定と診断の例を見る</summary>

配信元のMacで `mcs settings list` を実行すると、現在の設定を確認できます。たとえば、朝のまとめを既定のまま使う場合は次のように表示します。

```text
  朝のまとめの重複整理: on（既定）
  静かな朝は送信を省略: on（既定）
  朝のまとめ配信への同梱: on（既定）
  単独の朝のまとめ通知を控える: on（既定）
```

設定に不備がないかは `mcs settings doctor`、常駐処理が動いているかは `mcs doctor --probe services` で確認します。

![signals-cliの候補表示](docs/screenshots/signals-cli.png)

![view-statusの処理状態表示](docs/screenshots/view-status.png)

処理候補、取得状況、待ち件数、費用の状態を、本文を出さない診断画面で確認できます。

</details>

<a name="notifications"></a>

## 外部通知を追加する場合

まちそいだけで運用できます。外部通知も必要ならSlackを推奨します。既存のDiscord・LINE WORKS接続も引き続き使えますが、新規導入では推奨していません。

外部通知を有効にすると、原則として1件ずつ送ります。患者ごとのまとめ配信を設定しても、緊急の投稿、緊急度が未判定の投稿、自事業所宛ての依頼、宛先が分からない依頼はすぐに送ります。患者名や本文が通知先や端末のロック画面に出ることがあるため、[送信範囲と表示設定](#data)を確認してください。

<details>
<summary>Slack の画面例を開く（通知、返信、担当、タスク、検索）</summary>

![Slackの全体像：元投稿と返信それぞれのカードに画像・PDFをまとめた画面例](docs/screenshots/slack-gallery/01-overview.png)

元の投稿と返信を、同じ会話の流れの中で確認できます。

![Slack通知カード：要約・原文・スタンプ・操作を表示する画面例](docs/screenshots/slack-gallery/02-notification.png)

要約と原文、確認・担当の状態を1枚のカードで見ます。

![Slackのスタンプ操作：メニューを開き種類を選ぶ画面例](docs/screenshots/slack-gallery/03-actions.png)

スタンプの確認と送信を同じエリアで行います。

![Slackのタスク入力フォーム](docs/screenshots/slack-gallery/04-task-form.png)

下書きに担当・期限・理由を入力します。

![Slackのタスク確認画面](docs/screenshots/slack-gallery/05-task-preview.png)

`確定する`まで登録しません。

![Slackの本人向けタスク一覧：対応中・完了を記録する画面例](docs/screenshots/slack-gallery/06-task-list.png)

スレッドのタスクを、人が対応中・完了へ進めます。

![Slackの本人向け患者情報と別スレッド検索の画面例](docs/screenshots/slack-gallery/07-patient-summary.png)

薬・予定・未完了タスクと、同じ患者の別スレッドをたどります。

![本人の緊急度再確認候補を元スレッドに追加する画面例](docs/screenshots/slack-gallery/08-urgent-notice.png)

急ぎの再確認候補は根拠と確認先を示して元のスレッドへ追加します。

![Slackの朝ブリーフ：要対応と新着を朝の1通で読む画面例](docs/screenshots/slack-gallery/10-morning-brief.png)

まとめ配信（既定オフ）を有効にすると、急ぎでない連絡を朝の1通で確認できます。完全に静かな朝は送りません。

![Slackの定期まとめ：臨床区分と未取得を分けた画面例](docs/screenshots/slack-gallery/11-periodic-summary.png)

まとめ配信では、新着と未取得を分けて確認できます。

![Slackの患者コンテキスト詳細：背景・進捗・原資料への導線](docs/screenshots/slack-gallery/12-patient-context-detail.png)

暫定集約の背景、進捗、原資料への戻り方を確認できます。

![Slackの検索結果：患者と語句で絞る画面例](docs/screenshots/slack-gallery/13-search-results.png)

患者と語句で絞り、原資料へ戻れます。

![Slackの既読・スタンプ操作：観測済みと送信を分けた画面例](docs/screenshots/slack-gallery/14-stamp-actions.png)

観測済みスタンプと、送信・取消の操作を区別できます。

![旧版で届いた初回履歴まとめの画面例](docs/screenshots/slack-gallery/09-initial-history.png)

旧版の表示例です。現在は初回履歴の通知を送りません。

[Slackの画面例と操作の説明](docs/screenshots/slack-gallery/README.md)

</details>

<details>
<summary>Discord の画面例を開く（通知カード、返信スレッド）</summary>

![Discord通知カードの画面例](docs/screenshots/discord-card.png)

![Discordの返信スレッドの画面例](docs/screenshots/discord-thread.png)

Discordでも、カードとスレッドで同じ確認・担当・タスク操作を使えます。

</details>

<details>
<summary>LINE WORKS の画面例を開く（共有トーク、個別の確認、朝ブリーフ）</summary>

![LINE WORKS通知：要約カード・原文・添付を連続投稿する画面例](docs/screenshots/lineworks-gallery/01-delivery.png)

![LINE WORKSの1:1トーク：タスク入力・確認・確定の画面例](docs/screenshots/lineworks-gallery/02-task-confirm.png)

![LINE WORKSの朝ブリーフ画面例](docs/screenshots/lineworks-gallery/03-morning-brief.png)

LINE WORKSでは共有トークルームへ連続投稿し、入力や確認は本人との1:1トークで行います。朝ブリーフは、通常通知先とは別に設定した専用トークルームへ届きます。

[LINE WORKSの画面例と操作の説明](docs/screenshots/lineworks-gallery/README.md)

</details>

<a name="quickstart"></a>

## 初めて導入する

標準は **MCS単独（standalone）で「まちそいだけで使う」** 設定です。外部通知はオフです。このMacだけで閲覧する場合は固定URLを後から設定できます。職員ごとのログインと在宅管理台帳には、事業所のTailscale内で使う固定URLが必要です。

- **配信元のMac**　macOS 13以降（Apple silicon推奨）、Xcode Command Line Tools、Homebrew、インターネット接続が必要です。
- **空き容量**　目安は12GB以上です。メモリが32GB以上のMacでは約36GB以上を確保してください。[ローカルモデル別の必要容量](docs/guides/INSTALLATION.md#model-capacity)
- **テナント種別**　現在は「薬局」のみです。**1台のMacに登録できるテナントは1つです。** 登録後はテナント種別、事業所、共有MCSアカウントを切り替えられません。
- **アカウント**　事業所が使用を認めた共有MCSアカウントを用意します。職員は自分のパスキーでログインします。[固定URLの準備](docs/guides/EASY_SETUP.md#1-始める前に用意するもの)も確認してください。

**Claude CodeやCodexに任せる場合**は「[インストールするためのプロンプトを作る](docs/guides/manual/README.md#インストールするためのプロンプトを作る)」でMacの状況を選び、依頼文をコピーしてください。パスワードや患者情報は入力しないでください。

[機能ごとの質問票](docs/guides/SETUP_QUESTIONNAIRE.md)で、新規導入では21問、更新では16問に1つずつ答えられます。回答しただけでは設定を保存せず、導入や更新も実行しません。質問票を使う場合は、以下の標準例に代えて、最後に表示された事前確認・導入・初期設定のコマンドを順に使います。

新規導入では**医薬品辞書**による照合が既定の選択です。初期設定で利用条件と加工方針を確認し、照合を承認すると、MCSの投稿に書かれた薬名から候補を探せます。処方や服薬記録は変わりません。

導入後は、常駐版にログインした事業所全体の管理者が「事業所」→「設定」→「[導入・運用](docs/guides/SETTINGS.md)」で、参加メンバーの取得や通知、医薬品辞書などを変更できます。認証情報や通知の送り先は配信元のMacで設定します。

**自分で導入する場合**は、[GitHub Releases](https://github.com/127yuta/machisoi/releases)で職場が指定した版の正式公開を確認します。以下はv1.5.3の例です。導入済みの場合は[更新手順](#upgrade)へ進んでください。

```sh
git clone --branch v1.5.3 https://github.com/127yuta/machisoi.git ~/hermes-mcs &&
  cd ~/hermes-mcs &&
  git tag --list --points-at HEAD
```

`v1.5.3` が表示されたら、同じターミナルで導入前の点検をします。取得に失敗した場合や版が違う場合は、ここで止めてください。

```sh
sh scripts/mcs install --mode standalone --preflight
```

導入を妨げる問題が0件になったら、同じ場所でインストールします。

```sh
sh scripts/mcs install --mode standalone
```

1. 固定URLを使うなら「1」（推奨）を選びます。MacにTailscaleがなければHomebrewで自動インストールします。「2」を選ぶと後から設定できます。
2. 初期設定で「まちそいだけで使う」を選びます。MCSの参加メンバーの事業所と職種は、未設定なら取得します。取得しない場合は[初回ログイン前にオフで保存](docs/guides/SETUP_QUESTIONNAIRE.md#他職種情報を取得しない場合)し、設定を確認してから専用ChromeでMCSにログインします。
3. 固定URLを使う場合は、配信元のMacをTailscaleに接続します。公開される端末名などを確認して有効にし、最初のテナント管理者が個人端末で氏名とパスキーを登録します。中断した場合は `~/.local/bin/mcs setup accounts` で続けられます。
4. `~/.local/bin/mcs setup postinstall` で導入結果を確認します。固定URLは `~/.local/bin/mcs setup remote --url` で表示してブックマークします。

[外部通知](#notifications)を追加する場合は、`~/.local/bin/mcs setup` で通知先と操作を許可する範囲を決めます。新規導入ではHermes連携を推奨していません。既存の接続方法と通知設定は更新後も引き継ぎます。

[初めての導入・更新](docs/guides/EASY_SETUP.md) · [導入ガイド](docs/guides/INSTALLATION.md) · [MCS単独での運用](docs/guides/STANDALONE.md) · [LINE WORKSの接続](docs/guides/LINEWORKS.md)

<a name="upgrade"></a>

<a id="v151からv152へ更新する"></a>

## v1.5.3へ更新する

[GitHub Releases](https://github.com/127yuta/machisoi/releases)でv1.5.3の正式公開を確認し、[現在の版に合う更新手順](docs/guides/UPGRADE_AGENT.md#v153-へ更新するとき)を開きます。

GitHubのリポジトリ名は `machisoi` に変わりました。旧版で公開版を確認できないときは[取得元を確認](docs/guides/UPGRADE_AGENT.md#repository-rename)します。導入済みのフォルダー名と台帳の場所はそのまま使えます。

1. [更新前の設定](docs/guides/UPGRADE_AGENT.md#更新前に確認する設定)と[バックアップ](docs/guides/BACKUP.md)を確認します。手動で起動したまちそいは終了してください。 MCSの参加メンバーの取得を止めたい場合は、[更新前にオフで保存](docs/guides/SETUP_QUESTIONNAIRE.md#他職種情報を取得しない場合)します。保存済みのオフは引き継ぎます。
2. **v1.5.2からv1.5.3へは、Macで更新します。** インストーラーも変わるため、MCS単独とHermes連携のどちらでも再導入が必要です。画面からは予約できません。別の版を[予約済み](docs/guides/LOCAL_CHAT.md#画面から更新する)なら、結果が分かるまで更新を重ねないでください。
3. 現在の導入形態と更新計画を確認します。v1.5.3以降の更新ツールで開始すると、導入済みの独立復旧ツールを[更新前に照合](docs/guides/UPGRADE_AGENT.md#recovery-before-update)します。適用前に、停止する処理と再導入の有無を確認し、担当者の承認を得てください。
4. 独立復旧ツールを使っていて、通常の更新で古い版が残る場合は、管理担当者が承認を得て[復旧ツールを再導入](docs/guides/UPGRADE_AGENT.md#recovery-tool-153)します。前回の除外設定を維持し、`--no-services` を付けます。更新時に復旧ツールも再導入した場合は繰り返しません。
5. [更新後の稼働](docs/guides/UPGRADE_AGENT.md#6-後処理と検証)を確かめます。直近7日の緊急の印は、最初の集計で根拠を確認できたものだけが残ります。印がなくても、必要な連絡は原文で確認してください。 更新だけで薬局が新たに登録されることはありません。未登録の場合は、管理担当者が[初回登録の条件](docs/guides/INSTALLATION.md#薬局と台帳の初回登録)を確認します。

v1.5.1以前から更新する場合は、[v1.5.2で変わった設定や再解析の条件](docs/guides/UPGRADE_AGENT.md#v152-へ更新するとき)も確認します。v1.1.2以前からは直接更新できません。

直前の更新を戻せるかどうかは、台帳の形式やバックアップの状態によります。台帳を更新前のコピーに戻すと、更新後の入力は失われます。[元に戻す前に確認すること](docs/guides/LOCAL_CHAT.md#画面から更新を元に戻す)

<a name="data"></a>

## データの保存先と外部への送信

**投稿・患者情報の保存先は事業所のMacです。** 外部通知や外部AIを使うと、患者名や本文がMacの外に送られます。設定する前に施設の利用許可と送信先を確認してください。

### Macに残るもの

- 投稿、患者情報、ローカルAIによる整理結果はSQLiteに保存します。在宅台帳の保存先は `data/homecare.db` です。
- 添付ファイルは `data/attachments/` に保存します。SQLiteに入るのは `local_path` などの管理情報です。通常のDBコピーには添付ファイルが含まれません。暗号化外部バックアップのformat v3には、検証済みの添付ファイルも入ります。

### 外部に送るもの

- **外部通知**　有効にすると、指定したSlack・Discord・LINE WORKSに患者名、本文、要約、対象の添付が届きます。端末のロック画面にも患者名や本文が出ることがあります。通知のプレビュー設定と閲覧権限を確認してください。
- **訪問地図**　管理者が取得を確定したときだけ、公開の道路データをGeofabrikからダウンロードします。患者情報、住所や位置、訪問予定、薬局の座標は送りません。訪問順はMacで計算します。
- **新しい版の確認**　v1.5.2以降は標準で毎朝GitHubに接続して公開版を調べます。患者情報は送りません。自動では更新しません。旧設定の `auto` もお知らせだけになります。v1.5.1以前の初回設定で確認を断った場合も、停止するには [`update.mode` を `off` に設定](docs/guides/UPGRADE_AGENT.md#v152-へ更新するとき)してください。
- **Tailscale**　直接接続では端末と職員の両方を確認します。共用PCには管理者の承認と本人のパスキーが必要です。台帳への書き込みではOriginとCSRFトークンも確認します。証明書の発行時に端末名とtailnetのDNS名が公開の証明書台帳に載るため、端末名に患者名や秘密情報を入れないでください。

### 外部AIを使う場合

外部AIの利用は任意です。TypeSafe Jev、Anthropic、OpenAIには、患者名を含み得る本文や文脈を**匿名化せずに送ります**。[クラウドLLMの設定](docs/guides/CLOUD_LLM.md)で送信対象と費用上限を確認してください。

- **MCS投稿の送信先**　新規導入では施設の確認記録に含めたサービスだけを使います。確認制度の導入前から使っている環境では、確認記録がなくてもキーと設定に応じて自動で使います
- **保存済みの投稿**　AnthropicかOpenAIの送信が有効で、期間予算か、全体と提供元別の日額・月額上限がある間は、[投稿の初回抽出・再抽出](docs/guides/CLOUD_LLM.md#stored-post-extraction)も既定で送ります。意味解析の未処理分と要約を新たに送るのは、判定先がJevの場合だけです。`semantic.judge=local` を指定した場合と、`semantic.judge`・`semantic.mode` を両方省略してJevキーがない場合は、このMacで判定します
- **提供元の切り替え**　`provider=auto` では新しい処理を利用可能な提供元へ振り分けます。認証・支払いの停止、提供元ごとの上限、一時的な障害があればもう一方へ切り替えます。合計の上限は共通です
- **在宅台帳の推論**　標準ではローカルで実行します。クラウドへはAPIキーの登録だけでは送らず、[送信モード・経路・用途ごとの設定と評価の承認](docs/specs/homecare-local-inference.md#台帳からクラウドを選ぶ条件cloud-1)が必要です。評価の合格基準が未登録のため、台帳のクラウド推論は現在有効にできません。電話番号、住所の番地以下、連絡先のメモ、入り方のメモ、NSIPS由来の処方は送りません

送信を止めるときは、本人が理由を記入して `~/.local/bin/mcs cloud-llm stop --confirm-human --reason '停止理由'` を実行します。

### 職員が確かめること

- **人の承認**　依頼の登録・更新やアラートの却下は職員が確認して実行します。スタンプは許可された職員が押すと、確認画面を挟まずにMCSへ送信・切替・取消を行います。いずれも承認記録を残します。MCSへの依頼投稿は自動化しません。
- **更新・復旧**　まちそいとチャットから承認できるのは、Macの端末で登録した開発者だけです。
- **記録の読み方**　患者情報とアラートは、取得できた記録にもとづく暫定集約です。処方の一覧は確定していないため、原本と照合してください。記録が見つからなくても、実際に対応したかどうかは分かりません。
- **既読にする条件**　患者単位の既読化には、取得の完了、DBへの保存、収集時点の記録（snapshot timestamp）が必要です。返信の自動既読化にはこの時刻の制限がありません。未保存の返信が残る間は既読にしません。保存済みの抜粋は本文を補完してから既読にしますが、再試行の上限に達した場合は既読化を進めます。確認後に届いた返信も既読になることがあります。

詳細な安全境界は[SECURITY.md](SECURITY.md)、法令・ガイドライン対応は[COMPLIANCE](docs/guides/COMPLIANCE.md)を確認してください。

<a name="release"></a>

## 対象版とリリース情報

<!-- BEGIN GENERATED:release -->

対象版 **v1.5.3**。[今回の変更と更新時の注意](docs/releases/v1.5.3/changelog-1.5.3.md) · [全変更履歴](CHANGELOG.md) · [GitHub Releases](https://github.com/127yuta/machisoi/releases)

<!-- END GENERATED:release -->

<a name="docs"></a>

## ドキュメント

| 読む目的 | 文書 |
|---|---|
| 画面を見ながら操作する | [利用者マニュアル](docs/guides/manual/README.md) · [画面例50枚](docs/screenshots/careboard/README.md) |
| 前の版の手順や変更箇所を確認する | [過去のマニュアルと変更点](docs/guides/manual/README.md#過去のマニュアルと変更点を調べる) |
| 使い方・画面・データの読み方 | [利用者ガイド](docs/guides/USER_GUIDE.md) |
| 自分の端末や共用PCから使う | [まちそいと職員認証](docs/guides/LOCAL_CHAT.md) |
| 導入・接続・設定 | [初めての導入](docs/guides/EASY_SETUP.md) · [導入ガイド](docs/guides/INSTALLATION.md) · [スタンドアローン](docs/guides/STANDALONE.md) · [LINE WORKS](docs/guides/LINEWORKS.md) |
| AIエージェントによる導入・更新 | [最初に渡す手順](docs/guides/AGENT_START.md) · [新規導入](docs/guides/SETUP_AGENT.md) · [更新・復旧](docs/guides/UPGRADE_AGENT.md) |
| 安全・外部送信・法令対応 | [安全対策](SECURITY.md) · [法令対応](docs/guides/COMPLIANCE.md) · [クラウドLLM](docs/guides/CLOUD_LLM.md) |
| 更新・バックアップ・復旧 | [ライフサイクル仕様](docs/specs/lifecycle-spec.md) · [鍵の保管と復元](docs/guides/BACKUP.md) |
| 開発・リリース | [開発リファレンス](docs/development/DEVELOPMENT.md) · [リリースノート規則](docs/development/RELEASE_NOTES.md) · [README運用](docs/development/README_MAINTENANCE.md) |

[すべての文書を目的別に探す](docs/README.md)

## ライセンス

Proprietary — All Rights Reserved。利用者・導入先・用途・改変や再配布の可否は書面の個別契約に従います（[LICENSE](LICENSE)）。
