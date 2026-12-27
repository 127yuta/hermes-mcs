# LINE WORKS 接続・導入手順

LINE WORKSは非推奨です。この手順は、既存の接続を続ける方向けに残しています。外部チャットを新しく使う場合は、[Slack](STANDALONE.md#slackとdiscordの接続準備)を推奨します。

LINE WORKSには、このリポジトリの独立アダプターで接続します。HermesのLINE WORKSアダプターや追加のPythonパッケージは不要です。通知を始める前に、患者名・本文・添付を受け取る人と、操作できる人を確認してください。

| 目的 | 進め方 |
| --- | --- |
| 文章だけの通知を受ける | `notify.interactive=off` を選びます。Botの接続設定と認証ファイルは必要です。Callback URLとアダプターの常駐は不要です。 |
| カードから確認やタスク作成も行う | `notify.interactive=lineworks` を選びます。[接続と操作範囲の設定](#3-mcs-の配送先と操作範囲を設定する)に加え、署名を検証するCallbackと[アダプターの常駐](#5-起動し接続を確認する)が必要です。 |
| すでに届いている通知を読む | [カードの表示と更新](#カードの表示と更新)で、新しい内容と以前の内容を見分けます。 |
| 通知からタスクを登録する | [タスクの作り方](#11トークでタスクを作る)を参照してください。入力と確定は本人とBotの1:1トークで行います。 |

## 1. 先に本体を導入する

既存 checkout がある場合はそのルートを使います。新規の場合は
[インストールガイド](INSTALLATION.md)の導入形態を選び、本体を設定します。
LINE WORKS の通知には Hermes の通知 plugin・gateway を使いません。
既存の Slack/Discord plugin 設定や gateway を削除する必要もありません。

MCS単独の形態（Path B。新規導入の推奨）の場合は、同ガイドのB-1〜B-2で本体・Pythonと
定期実行を設定し、`PY="$HOME/.mcs/venv/bin/python3"`を使います。LINE WORKSの接続手順は共通です。
通知を送る実行には`--no-notify`を付けません。カード・操作を使う場合は、
`notify.interactive=lineworks`のとき独立hostがアダプターを起動するため、
別に常駐させません（二重起動になります）。テキストだけなら常駐は不要です。

Hermesアドオン形態（Path A。新規導入では非推奨）の場合:

```bash
./install.sh --mode hermes --preflight
./install.sh --mode hermes
PY="$HOME/.hermes/hermes-agent/venv/bin/python"
```

`HERMES_HOME`を変更した場合は、`<Hermesホーム>/hermes-agent/venv/bin/python`を使います。

設定とdataの既定保存先は本体と共通の `~/.mcs` です。checkoutが別の場所でも
同じ設定を使います。保存先を変更する場合は全コマンドへ `--root <保存先>` を
指定し、本体の保存先とも合わせます。ソースとPythonはcheckout側を使います。

本体の収集・定期実行を設定した後、以下の接続設定を行います。秘密値の
入力はユーザー自身の端末で行い、チャット・argv・ログには貼りません。

## 2. LINE WORKS 管理画面で準備する

1. Developer Console で API アプリを作り、`bot.message` scope、
   Client ID、Client Secret、Service Account、Private Key を用意します。
2. Developer Console で Bot を登録し、Bot ID と Bot Secret を控えます。
   複数人のトークルームへ招待できる Bot ポリシーを有効にします。
3. 管理者画面でも Bot をドメインへ登録し、「サービス中」にします。
4. 配信先トークルームに Bot を招待し、メニューからチャンネル ID を
   確認します。許可するユーザー ID、ドメイン ID、対象 MCS
   プロジェクト ID を確認します。
5. カード・操作を使う場合は、正規 CA の証明書を持つ公開 HTTPS の Callback URL を設定し、
   message と postback イベントを有効にします。公開 URL は
   reverse proxy からローカルの `127.0.0.1:8788/lineworks/callback`
   へ転送します。自己署名証明書は使えません。文章だけの通知では Callback URL は不要です。
   Callback を reverse proxy の後ろに置く場合は、proxy で要求本文をバッファし、同時接続数を制限してください。

Bot 登録は Console と管理者画面の二段階です。外部 LINE/LINE WORKS
ユーザーを含むトークルームでは Bot を使用できず、500 名以上では
プッシュ通知が動作しません。[公式 Bot 導入](https://developers.worksmobile.com/jp/docs/bot/)

公開 HTTPS・DNS・証明書・reverse proxy の配置は実環境の配備作業です。
ローカルアダプターの導入だけでは公開 URL は作成されません。

## 3. MCS の配送先と操作範囲を設定する

```bash
"$PY" mcs/ops/mcs_setup.py init
```

カードを使う場合はウィザードで `notify.interactive=lineworks`、文章だけの場合は `off` を選びます。どちらでも通知先は `lineworks:<トークルームID>` です。
`notify_target` と、LINE WORKSを使う `notify_system_target` には、下の
`notify.lineworks.channel_id` と同じトークルームIDを指定します。このため、LINE WORKSだけの構成では
運用通知だけを別のトークルームへ分けられません。患者の通知と運用通知を分ける場合は、運用通知に
Slack・Discordなど別サービスの通知先を設定してください。接続項目は次の通りです。

| MCS 設定 | 入れる値 |
|---|---|
| `notify.lineworks.profile` | `default`（独自アダプターの配送識別名） |
| `notify.lineworks.application_id` | Bot ID（正の十進文字列） |
| `notify.lineworks.team_id` | LINE WORKS ドメイン ID（正の十進文字列） |
| `notify.lineworks.channel_id` | 配信先トークルーム ID |
| `notify.lineworks.allowed_user_ids` | 操作を許可するユーザー ID の配列。1 件以上必須 |
| `notify.lineworks.project_ids` | ボタン・1:1トークでの操作を許可する MCS プロジェクト ID の配列。正整数 |
| `notify.lineworks.project_ids_auto` | 初回は `false`。`true` は公開済み scope snapshot から解決する場合のみ |

このプロジェクト範囲はSlack/Discordと共通の操作権限です。自動通知の対象は
本体の収集・通知設定に従うため、配信先トークルームにはその通知対象の閲覧権限が必要です。

対象を捏造したり、許可ユーザーを空にして全員に公開したりしません。
`team_id` は配送基盤の共通キー名で、Slack の workspace ID を入れる
項目ではありません。Bot ID・ドメイン・部屋・ユーザー・プロジェクトの
範囲を変えた場合は、配送先変更として `notify.route_epoch` を増やします。
複数のトークルームを同じBotで使う場合は `notify.routes` に経路を追加し、追加経路の世代は `notify.route_epochs.<route_id>` で管理します。既定経路は `notify.route_epoch` のままです。反映には独立アダプターの再起動が必要です。旧版へ戻す前に追加経路向けの未配送分を処理または破棄し、`notify.routes` を外してください。

## 4. 秘密値を入力してローカル診断する

Developer Console で取得した Private Key を所有者のみ読める場所へ置き、
権限を `0600` にします。端末で `openssl version` が動くことを確認します。
OpenSSL は JWT の RS256 署名に使用します。
[公式Service Account認証](https://developers.worksmobile.com/jp/docs/auth-jwt)

```bash
"$PY" -m lineworks_adapter init
"$PY" -m lineworks_adapter check
```

`init` は Client ID・Client Secret・Service Account・Bot Secret・
Private Key のパスを端末で受け取ります。秘密値は非表示入力です。
非表示入力を使えない端末では、秘密値を入力する前に停止します。
既定の秘密ファイルは `~/.mcs/data/lineworks-credentials.json`、権限は `0600`。
秘密ファイルと Private Key を git に追加しません。`init` は既存ファイルを
上書きしません。診断に失敗した場合は、ファイルの配置・所有者・`0600`権限と
秘密鍵のパスを端末で確認します。

`"$PY" -m lineworks_adapter credentials` では、初回の認証情報登録を選べます。
既存の認証情報の変更は、旧送信プロセスが情報を保持していないことを確認できないため、
この対話では行いません。送信や接続を停止し、担当者に変更方法を相談してください。
既存の認証ファイルは保持し、秘密値をチャットやログへ表示しません。
新規登録では、入力中に設定や保存先が変わった場合と、認証ファイルが16KiBを超える場合は保存を止めます。保存した内容と本人専用の権限を読み直して確認し、確認できない場合は結果未確認として案内します。

`check` はローカルの設定・権限・署名環境を確認する診断であり、LINE WORKS
への送信成功を証明しません。MCS の `init` が秘密ファイル未作成で失敗した
場合は、この手順の後に本体の `check` を再実行します。

## 5. 起動し、接続を確認する

文章だけの通知（`notify.interactive=off`）では、送信は本体から必要時に行うため
`run` と常駐サービスは不要です。前節の `check` と本体の設定確認で終えます。
カード・操作を使う場合に、アダプターを起動します。Hermesなしの形態（Path B）では
独立hostが`notify.interactive=lineworks`のときにアダプターを起動するため、
次の`run`と下の常駐サービスは使わず、`check`と本体の設定確認で終えます。
独立hostは `init` で認証情報を保存するまでアダプターを起動せずに待ちます。
hostが先に常駐していても、`init` の保存から数秒でアダプターを起動するため、hostの再起動は不要です。
Hermesアドオン形態（Path A）では次のコマンドで起動します。

```bash
"$PY" -m lineworks_adapter run
```

プロセスを動かした状態で、公開 Callback URL の転送設定を確認します。
サービスとして常駐させる場合も、この独自プロセスを起動します。
Hermes gateway の再起動では LINE WORKS adapter は起動しません。

```bash
"$PY" mcs/ops/mcs_setup.py check
```

実際の送信・Callback 確認は、承認されたテナント・部屋に完全合成の内容を
使って行います。導入確認のために実患者情報を試験送信しません。

### 常駐サービスの候補を作る

Hermesアドオン形態（Path A）でアダプターを常駐させる場合の手順です。
Path Bでは独立hostが起動するため、候補を作らず配置もしません。
設定と `check` が完了した同じ checkout で、次を実行します。

```bash
"$PY" -m lineworks_adapter service
```

macOS は `~/.mcs/data/lineworks-service/ai.mcs.lineworks.plist`、Linux は
`~/.mcs/data/lineworks-service/hermes-mcs-lineworks.service` を `0600` で生成します。
このコマンドは候補ファイルだけを作り、サービスの登録・起動は行いません。
起動パスは絶対パスで記録されるため、checkout と Python の場所を維持します。
移動した場合は候補を再生成して配置を更新します。秘密値は候補に含めません。

macOS ではまず候補を検証し、サービス導入を行う範囲で配置・起動します。
既存サービスがある場合は現在の配置を確認してから更新します。

```bash
plutil -lint "$HOME/.mcs/data/lineworks-service/ai.mcs.lineworks.plist"
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 "$HOME/.mcs/data/lineworks-service/ai.mcs.lineworks.plist" "$HOME/Library/LaunchAgents/ai.mcs.lineworks.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/ai.mcs.lineworks.plist"
launchctl print "gui/$(id -u)/ai.mcs.lineworks"
```

Linux の systemd user service では次を使います。収集本体の Linux 動作は
この候補生成とは別の検証範囲です。

```bash
systemd-analyze --user verify "$HOME/.mcs/data/lineworks-service/hermes-mcs-lineworks.service"
mkdir -p "$HOME/.config/systemd/user"
install -m 600 "$HOME/.mcs/data/lineworks-service/hermes-mcs-lineworks.service" "$HOME/.config/systemd/user/hermes-mcs-lineworks.service"
systemctl --user daemon-reload
systemctl --user enable --now hermes-mcs-lineworks.service
systemctl --user status hermes-mcs-lineworks.service
```

ユーザーのログインセッションを超える稼働は OS のサービス運用設定に
従います。`run` の手動プロセスとサービスを同時に起動しません。
生成したサービスの診断ログは、共通ログhelper経由で既定の
`~/.mcs/data/mcs.log` に記録します。旧`lineworks_state/service.stdout.log`・
`service.stderr.log`は移行元のログとして扱い、現在の保存先と区別します。公開 HTTPS Callback の reverse proxy は
別途維持します。Hermes gateway の導入・再起動で代用しません。

<a id="lineworks-update"></a>

### 更新後に確認すること

文章だけの通知（`notify.interactive=off`）ではアダプターの常駐は不要です。カードを使う場合は `"$PY" -m lineworks_adapter check` でローカル診断を行い、更新後のコードでアダプターが起動したことを確かめます。

- MCS単独（Path B）では独立hostがアダプターを起動します。`"$PY" -m mcs_standalone status` で状態を確認し、独立サービスや `run` を重ねて起動しないでください。
- Hermes連携（Path A）でmacOSのサービスを使っている場合は、更新ツールが独立アダプターの再起動を要求します。`launchctl print "gui/$(id -u)/ai.mcs.lineworks"` で実際の稼働を確認してください。

Hermes連携で手動更新などにより旧版のままなら、診断後に再起動します。macOSの導入済みサービスは `launchctl kickstart -k "gui/$(id -u)/ai.mcs.lineworks"`、
Linuxは `systemctl --user restart hermes-mcs-lineworks.service` を使います。
手動起動の場合は既存プロセスを停止してから `run` します。配置先を移動した場合は
サービス候補を再生成・配置してから起動します。

## 配信・操作・障害時の違い

`notify.interactive=off`はカード・ボタン・Callbackの操作を停止し、
設定した宛先への従来テキスト通知は維持します。LINE WORKSの接続設定と
認証ファイルはテキスト配送にも必要です。接続のローカル診断はoffでも行えます。

Slack の同じ情報を LINE WORKS の本文・ボタン・添付へ変換します。
テキストは公式の 2,000 文字上限に合わせて分割します。送信内容は
トークルームの連続投稿となり、Slack のスレッドやモーダルとは異なります。
本文・ボタン本文中のLINE WORKSネイティブメンション（`<m ...>`）は
読み取れる文字へ変換し、記録内容から意図しないメンション通知を発生させません。
[公式テキスト仕様](https://developers.worksmobile.com/jp/docs/bot-send-text)

送信済みの投稿を編集・削除する機能は、このアダプターでは使いません。
内容の変更は追加投稿で届けます。過去の要約・原文・スタンプ表示は残り、
後から要約が訂正・取り下げになっても、送信済みの投稿は取り消せません。

### カードの表示と更新

**短い投稿はカードの中で読み比べられます。** 患者名の下に、投稿の日時と送信者、要約、スタンプの情報、`📄 原文`が並びます。
スタンプが0件なら、その行は出ません。取得できていない場合は`スタンプ 未取得`などと表示します。
原文が収まりきらないときは、その投稿から先の本文を同じトークルームに分けて送ります。添付も別の投稿で届きます。
緊急度が高いカードでは見出しが濃い赤の帯になります。

新着投稿・返信の要約がまだない場合は、収集した時点から最大120秒待ちます。
再起動や後続返信の到着で期限を延ばしません。期限を過ぎた投稿や完成済みの要約は先に届け、まだ待機中の返信はその投稿自身の期限まで待ちます。緊急表示のカードは待たずに届け、
作成失敗・要確認が判明した場合も待機を終えます。期限後に要約が完成した場合は、
追加更新の上限内で反映します。公開条件を満たさない抽出結果は要約として送りません。

**更新を確認するときは、新しい投稿を開いてください。** 以前の表示もトークに残ります。
カードに載せた原文は、要約などの変更に合わせてもう一度表示されることがあります。
別の投稿に分けた原文が同じ場合は、見出しと要約だけを更新することがあります。

新しいカードではスタンプの増減だけで通知しません。要約や返信などの変更で新しい表示を届けるときに、最新の取得結果も反映します。
スタンプの取得に失敗した場合は、そのことを追加の投稿で知らせます。以前の形式で届いたカードは、スタンプの変化だけで更新されることがあります。

1件のMCS投稿につき、初回の分割投稿数に加えて**最大3投稿**まで更新します。
最後の枠は更新上限の案内に使うため、それ以後はMCSで最新内容を確認してください。
この上限に達しても、別の新着投稿を同じ上限にまとめて止めません。
カード全体の配送部品数が上限を超えた場合は、末尾を削って成功扱いにせず、
更新を保留して配送記録に残します。

### ボタンと既存カード

| 操作 | 表示先と結果 |
| --- | --- |
| 確認する・担当する | カードで直接押します。状態が変わったら、最新のカードで確認します。 |
| 操作を選ぶ… | その投稿で使える操作が本人とBotの1:1トークに届きます。タスク作成、本文の表示、タスク一覧などをここで選びます。 |
| スタンプ | 送信できる場合、対象投稿のスタンプ5個が横1列に並びます。自分が押した種類には✓が付きます。もう一度押すと取り消します。ほかの投稿に押す場合は、「別の投稿」があればそこから対象を選びます。 |
| MCSで開く | 対象の部屋に移動します。 |
| まちそいで開く | [管理者が有効にした場合](INSTALLATION.md#4-configjson-設定リファレンス)、対象を特定できるカードに付きます。登録した端末でTailscaleに接続し、[まちそい](LOCAL_CHAT.md#スマホから使う常駐モード)の閲覧権限の範囲で元の投稿を開きます。 |

ボタンを押してもBotから返信がない場合は、繰り返し押す前に、[接続状況](#5-起動し接続を確認する)と許可ユーザーの設定を管理者に確認してください。Botは許可されていないユーザーからの操作には返信しません。

共有トークルームでメッセージアクションのボタンを押すと、押した人の発言としてボタン名が投稿されます。本人との1:1トークに移っても、共有した本文や添付は部屋の参加者に見えます。

#### 1:1トークでタスクを作る

1. 対象のカードで「操作を選ぶ…」を押し、本人とBotの1:1トークを開きます。「タスク作成」は依頼の元となる患者と投稿を特定できる場合に選べます。
2. 画面に出た患者と質問を読み、タスクの内容を返信します。「2/4」は4項目中の2つ目です。担当者の一覧がある場合は質問が1つ増えます。
3. 担当者と期限を指定します。選択肢には全角か半角の番号で答えてください。担当者を一覧で選んだ後に名前も入力すると、手入力した名前が優先されます。期限は `2026-10-02` の形式で入力します。
4. 理由を入力します。省略した場合は「通知カードからタスク作成」と記録されます。
5. 確認画面で対象、内容、担当、期限、理由を読み直し、10分以内に「確定する」を押します。確認画面の有効期限が切れたら、最新のカードを開いてやり直します。
6. 「受け付けました」と届いたら、タスク番号が入った作成結果を待ちます。「受付結果を確認できませんでした」と届いた場合は、もう一度押さず、結果の通知や最新のカードを確認してください。

| 入力中に送る言葉 | 動作 |
| --- | --- |
| 既定 | 質問に表示された候補を使います。 |
| なし | 任意の項目を省きます。 |
| 1つ戻る | 前の項目から入力し直します。 |
| 取消 | 入力を中止します。 |

#### 更新後に使えるボタン

表示対象と操作の意味が変わらない本文区画の更新では、カードと既存ボタンを再利用します。
再利用してもボタンの期限は延長しません。原文の世代が変わった場合は、古い世代の
書込み操作を拒否します。カード自体の置換が必要な場合は「🔄 更新版」を追加投稿し、
配送成功後に古いボタンと確認を退役させます。置換の結果が不明なだけでは旧ボタンを
一括失効しませんが、原文世代・期限・権限の検証は常に行います。
取り下げ操作では、配送結果を待たずに旧ボタンと確認を無効化します。

既存の表示形式1・2は作成時の形式と指紋を保持します。更新時に
全カードを新形式へ変換・再送することはありません。旧形式は要約・スタンプ・原文が
同じ区画に入るため、実際の内容変更時には原文を含む区画の再投稿が残ります。
1,000文字を超えるカードは「↓ 続き」で区切り、残りを「↳ 続き」として投稿します。

#### 通知の見え方と配送結果

トークルームに届けた要約・原文・添付や、内容を更新した際の見出しは、部屋の参加者が読めます。「操作を選ぶ…」からの詳細表示、入力、確定のやりとりは許可された本人とBotの1:1トークに届きます。

どちらのトークでも、端末のプッシュ通知やロック画面を施設の方針に合わせて設定してください。カードの通知プレビューには患者名、発信者、所属、時刻、要約が出る場合があります。[通知プレビューの設定](INSTALLATION.md#preview-privacy)で `initial` を選んでも、要約や原文中の氏名は残ります。

送信結果が不明な場合は永続記録に残し、自動再送による二重配信を避けます。
HTTP 201 は API の受理であり、ユーザーの閲覧を示すものではありません。
[公式 Bot API](https://developers.worksmobile.com/jp/docs/bot-api)
・[送信仕様](https://developers.worksmobile.com/jp/docs/bot-channel-message-send)

操作は署名を検証した Callback と許可ユーザー・ドメイン・対象範囲を
照合して受け付けます。本人の確認・理由・receipt を必要とする操作は
その条件を維持します。Callback は失敗しても再送されないため、公開経路と
常駐プロセスの監視が必要です。
[公式署名検証](https://developers.worksmobile.com/jp/docs/bot-callback)
・[イベント応答](https://developers.worksmobile.com/jp/docs/bot-callback-message)

`python -m lineworks_adapter status` は未処理・不明のCallback件数だけを
表示し、入力内容やユーザーIDは出しません。処理中のクラッシュは自動で
再実行せず、不明として保持します。古い未処理・処理中の本文は20分経過後の
稼働tickで削除し、内容を含まない不明記録を残します。不明件数がある場合は
MCS側のreceipt・操作結果を確認してから、必要な操作だけ最新カードから
本人がやり直します。人承認操作の一括再実行はしません。

添付は Bot upload API で取得した URL にアップロード後、file ID で配信します。
URL と file ID の有効期限は 24 時間で、同じ URL への再アップロードは不可。
容量はテナント設定に従い、受信者側の共有ストレージを消費します。
独自アダプターは1ファイル24 MiBまでを受け付けます。管理者設定の上限が
それより小さい場合はそちらが優先されます。上限超過・拒否された添付は
配送未完了として残るため、添付も届いたと見なさず原本と配送結果を確認します。
公式 multipart HTTP 例の `Filedata` と curl 例の `FileData` には表記差が
あります。実環境での受理・容量・管理者制限は接続確認時に検証します。
[添付仕様](https://developers.worksmobile.com/jp/docs/bot-attachment-create)
・[アップロード](https://developers.worksmobile.com/jp/docs/file-upload)

429 の際は同じリクエストをその場で再送せず、次のAPI呼出しを抑止します。
公式の大小文字を区別しない `RateLimit-Reset` を読み、独立CLIと常駐プロセスの
間でも60秒の待機を共有します。同一リソースへの同時書込みを避け、
ドメイン全体の同時接続上限 5 に注意します。
[公式 API 使用上限](https://developers.worksmobile.com/jp/docs/rate-limits)

<a id="本人トークで全機能を操作する"></a>
## 1:1トークで集計や操作を依頼する

操作を許可された人はBotとの1:1トークに `サマリー 全体` と送ると、閲覧できる範囲の新着を確認できます。`サマリー 担当 名前:山田 日数:3` は直近3日間を担当者で絞る例です。本人の表示名を `notify.lineworks.user_names` に設定してあれば、名前を省略できます。[集計条件と記録の見方](USER_GUIDE.md#新着集計)も確認してください。

公開済みのデータの閲覧、品質確認（QC）、統計、シグナル、依頼管理、運用承認には `mcs <JSON>` を使います。共有トークで入力しても、コマンドとして処理しません。入力途中のフォームがあれば、先に回答を済ませるか「取消」と送ってください。

以下は架空の患者IDと投稿IDを使った入力例です。

```text
mcs {"op":"read","kind":"qc","project_id":1}
mcs {"op":"request","phase":"preview","action":"create","project_id":1,"source_message_id":10,"title":"合成の確認依頼","reason":"本人が原文を確認"}
```

依頼を確定するときは応答を読み、内容が正しければ、応答にある `payload`、`origin`、`payload_hash` を変えずに含めた `confirm` を本人が送ります。[共通の操作形式](../../hermes_plugin/README.md)の `/mcs` を `mcs` に置き換えてください。

確定できるのは、同じ通知の範囲で確認した本人です。公開した最新の記録と照合し、実行時にも改めて検証して結果の記録（receipt）を残します。Hermesを使う場合も、LINE WORKSには独立アダプターで接続します。更新したコードを反映するには、そのアダプターを再起動してください。
