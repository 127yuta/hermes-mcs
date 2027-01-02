# Hermesなしで動かす

`runtime_mode=standalone`で、収集・保存・検索・抽出・通知・カード操作・
人承認・定期実行・監視・更新・復旧をhermes-mcsだけで動かします。
既存の設定はモード未指定なら`hermes`を維持します。

## 初めて導入する場合

新規のMacでは、このMacで動くまちそいをMCS単独で使う構成を推奨します。MacはApple siliconを推奨します。事業所のTailscale内で固定URLを開き、職員がパスキーでログインします。既存のHermes設定は維持します。
[能力・有効条件と受入の状況](INSTALLATION.md#capabilities-acceptance)は導入ガイドの単一表を参照してください。

[はじめての導入ガイド](EASY_SETUP.md)でMacの準備とリポジトリの取得を済ませ、
`sh scripts/mcs install --mode standalone`でMCS単独の方式を指定します。方式の選択画面を使う場合は`--mode standalone`を省き、`1)`の推奨を選びます。
Hermes Agentと連携する導入は`2)`ですが、新規導入では推奨しません。独立実行ではHermesを導入せず、
MCS専用の実行環境が定期処理を担当します。外部チャットへの通知は任意で、使う場合の推奨はSlackです。DiscordとLINE WORKSは非推奨ですが、既存の接続はそのまま使えます。通知先と接続情報を設定するまで外部チャットへの通知は始まりません。

[共通CLI](../../mcs/ops/mcs_cli.py)から導入する場合は、取得したリポジトリのルートで
`sh scripts/mcs install --mode standalone`を使えます。
導入後は`~/.local/bin/mcs setup`で初期設定、`~/.local/bin/mcs doctor`で診断、
`~/.local/bin/mcs update`で対話形式の更新案内を開きます。
既存の`install.sh --mode standalone`、独立venvの`mcs_setup.py`、
`python -m mcs_standalone`による管理手順は下記のとおり利用できます。

## 導入・診断と実機確認の境界

対応する導入済みupdaterを確認できるstandaloneでは、`mcs update`の対話案内から更新できます（[具体的な手順](#更新復旧)）。旧版・外部bootstrap・未公開候補の適用拒否は維持し、この新しい経路の対象にはしません。共通入口があることを、すべての既存版や外部applyへの対応完了とは扱いません。

doctorの選択Python/SQLite・recovery・SDK配布metadataは
[ローカル診断](../../mcs/ops/mcs_setup.py)の結果であり、実SDK認証・接続・
常駐プロセスへの反映とは別です。launcherの選択runtime追随、backup lifecycle、
緊急度の後追い通知の統合証拠は確認中です。実機適用と配備の受入条件は変更しません。

## 導入

macOSの前提条件は[インストールガイド](INSTALLATION.md#1-共通の前提条件)を参照します。
リポジトリを取得したルートで、以下を順に実行します。

```bash
sh scripts/mcs install --mode standalone --preflight
sh scripts/mcs install --mode standalone
```

新規のMacで固定URLを使う場合は「1」（推奨）を選んでください。Tailscaleがない場合に限り、Homebrewでインストールします。「2」を選ぶと後回しにできます。固定URLを使わないと決めている場合は、事前確認と導入の両方に `--without-tailscale` を付けると、この質問を省けます。

HomebrewがTailscaleをインストールするときは、Macの管理者パスワードを求められます。AIエージェントなどターミナル以外から導入する場合は入力できないため、導入の前に本人がターミナルで `brew install --cask tailscale-app` を実行してください。

インストーラー内で設定を終えたら、下の診断へ進みます。後から基本設定を始めるには `~/.local/bin/mcs setup`、固定URLや管理者の登録を再開するには `~/.local/bin/mcs setup accounts` を使います。

[初回の職員登録](EASY_SETUP.md#アカウント初期設定の分岐)では、管理者が専用ChromeでMCSへログインし、事業所のTailscale内に固定URLを設定します。個人端末で氏名とパスキーを登録し、`mcs setup remote --url` で表示したURLをブックマークします。

```bash
PY="$HOME/.mcs/venv/bin/python3"
"$PY" mcs/ops/mcs_setup.py check
"$PY" -m mcs_standalone status
```

MCSの収集前にはChromeのログインとCDPポート`:9333`も準備します。[導入ガイドの動作確認](INSTALLATION.md#a-5-動作確認)の冒頭を確認し、同節のHermes用Pythonを使う例では上の`$PY`に読み替えます。収集・通知・既読化の確認は、許可した範囲で行います。

installerはHermesを取得・設定せず、独立venvへ[公式SDKの固定バージョン](../../deployment/requirements-standalone.txt)を導入します。
導入は[SHA256付きの一覧](../../deployment/requirements-standalone.lock)と照合し、記録と中身が違う配布物は導入しません。
ローカルLLM、独立host、repo外の復旧watchdogも登録します。
既定では `notify_target` が `off` になり、外部チャットのアカウントやトークンは不要です。SDKは動作環境の一部として導入します。使いたいサービスを後から `mcs setup` で選ぶと、通知先・利用範囲・認証情報の入力へ進みます。既存の接続先は保持されます。

自前のローカルLLMを使う場合は`--no-llm`、配置内容を先に見る場合は`--dry-run`を追加できます。
収集・解析は標準ライブラリのみ、接続SDKは独立入口だけが使用します。

## SlackとDiscordの接続準備

外部チャットを新しく使う場合はSlackを選びます。Discordは非推奨で、下の説明は既存の接続を続ける方向けです。

Slackは[Slack接続設定](INSTALLATION.md#付録b-slack-接続設定hermes-agent-リポジトリより転記)のApp作成・権限を使い、
Socket Modeを有効にします。Bot tokenとApp-level tokenを非表示入力で登録します。
付録BのStep 1は`From scratch`を選び、Step 2〜7と9で権限・トークン・ユーザーID・Botの招待を準備します。Step 8のHermes用`.env`設定は使わず、本ガイドの専用ファイルへ登録します。Hermesのmanifest生成・profile設定・gateway起動は使いません。

Discordは[Discord接続設定](INSTALLATION.md#付録a-discord-接続設定hermes-agent-リポジトリより転記)のBot作成・権限を使い、
Bot tokenを非表示入力で登録します。カード・添付・modal・本人確認・`/mcs`は既存の処理契約を使います。
同じBot tokenのHermes接続を同時に起動しないでください。

設定の例は架空の識別子です。実際のworkspace/application/channelに置き換えます。
秘密値は`config.json`へ書きません。

```json
{
  "runtime_mode": "standalone",
  "notify_target": "slack:C0123456789",
  "notify_system_target": "slack:C0987654321",
  "notify": {
    "interactive": "slack",
    "slack": {
      "profile": "default",
      "application_id": "A0123456789",
      "team_id": "T0123456789",
      "channel_id": "C0123456789",
      "allowed_user_ids": ["U0123456789"],
      "project_ids": [],
      "project_ids_auto": true
    }
  }
}
```

新規導入では `"project_ids_auto": true`（`"project_ids": []`）が推奨既定です。公開スナップショット内のプロジェクトを自動で対象にし、特定のプロジェクトIDだけに限定したい場合のみ `"project_ids_auto": false` にして `"project_ids"` を列挙します。

原文・要約・添付・解析結果は患者情報側に送ります。送り先と運用通知の分離条件は
[患者情報と運用通知の送り先](#患者情報と運用通知の送り先)を参照してください。
自動作成した運用チャンネルは、患者情報の閲覧・操作を許可するチャンネルの一覧へ追加しません。

Discordは`notify.discord`に`application_id`・`guild_id`・`channel_id`と同じ
actor/project範囲を設定します。`allowed_role_ids`は任意で、@everyoneは許可できません。
`project_ids_auto=true`の場合も公開snapshotにあるプロジェクトだけを許可します。
テキスト通知のみで`interactive=off`にしても、配信先のscopeと資格情報は必須です。

秘密情報は`~/.mcs/data/slack-credentials.json`（`bot_token`・`app_token`）または
`discord-credentials.json`（`bot_token`）へ0600で保存して管理します。
`mcs setup init` で入力したトークン（または既存worktree版のroot配下 `.env`（0600）の互換入力）は `~/.mcs/.env`（0600）へ保存されたうえで、`mcs_standalone init` が上記の私有JSONへ取り込みます（既存の `.env` は削除しません）。
JSONが存在して壊れている場合は `.env` へfallbackせず停止します。
CLIのrun/sendは秘密値をargvで受け取らず、環境やHermes profileから自動取得しません。
`"$PY" -m mcs_standalone init --transport slack`または`discord`で認証情報を登録できます。
既存の認証情報がある場合は、保持・変更希望・中止を選べます。変更希望は、古い接続や
送信処理の停止を確認できる仕組みが整うまで保留し、認証情報は変更しません。
`--yes`と端末を使わない実行では、既存の認証情報を保持します。
`.env`にSlackのBotトークンだけがある場合は、その値を保持し、不足しているアプリトークンを入力できます。
それ以外の不完全な認証情報や、読み取れない`.env`は、新規登録に進まず管理担当者への確認を案内します。
入力中の`.env`の変更を検出した場合も保存を中止します。
入力を非表示にできない端末では、認証情報の入力を中止します。

独立接続の認証情報を使えない場合は、`"$PY" -m mcs_standalone credential-status`で
保留ファイルの状態を確認できます。この確認ではファイルを変更せず、旧版や手動で
起動したプロセスの停止は確認できません。保留中や状態不明の場合は管理担当者に相談してください。

LINE WORKSも非推奨です。既存の接続を続ける場合は、[専用手順](LINEWORKS.md)で接続を設定します。文章だけの通知（`interactive=off`）でも `notify.lineworks` の接続範囲・認証設定を使い、本体が必要なときに独立アダプターのCLIを呼び出して送信します。文章だけの通知ではアダプターの常駐は不要です。カード・操作を使う場合だけ公開HTTPS Callbackを設定し、独立hostがLINE WORKSアダプターも常駐起動するため、別の常駐アダプターと併用しません。

### 患者情報と運用通知の送り先

患者情報のテキスト通知は`notify_target`へ、通知カードは有効な接続先の`notify.<transport>.channel_id`へ送ります。
患者情報の本文・カード・まとめ配信にSlackを使う場合、運用通知の`notify_system_target`には各送り先と
分離を確認できる明示先が必要です。SlackはC/Gで始まる確定済みチャンネルID、Discordは数字の
チャンネルIDを使い、別の接続先も選べます。同じ接続先の名前・スレッド指定や空欄は、
別チャンネルの証拠として扱いません。未設定・同一チャンネル・分離を確認できない場合は保留します。
接続先にかかわらず、運用通知先が空欄の場合、通常の運用通知と独立モードの復旧用コピーは送信しません。
患者情報の送り先に代わりに送ることはありません。
いずれの接続先でも、運用通知先が未設定または患者情報・まとめ配信・カードの送り先と同じ場合は、
`mcs_setup.py check`が分離を促します。繰り返し通知の分類は[USER_GUIDE.md](USER_GUIDE.md)の
「運用通知の分類と重複整理」を参照してください。

独立モードの運用通知にはSlack・Discord・LINE WORKSの通知先を指定します。`local`には
送信できません。通常送信のLINE WORKSは既存の`notify.lineworks.channel_id`と一致する
通知先だけを使います。独立モードの復旧用コピーはSlack・Discordのみです。
Hermesモードの復旧用コピーは従来どおり`local`へ送ります。
Hermes連携の通常送信・稼働監視も同じ条件で送り先を選びます。
複数経路は `notify.routes` で設定し、standaloneのconnectorが同じBotアプリに属する経路集合を読みます。追加・変更後はstandaloneを再起動し、旧版へのrollback前に追加経路向けの未配送分を処理または破棄して単一経路設定へ戻してください。

Slackカードとテキスト専用のどちらも、初期設定・更新時に患者情報用の`mcs`と運用情報用の`mcslog`を
不足する分だけ非公開で準備します。既存の送り先と`interactive=off`は保持します。

Hermesで自動作成した患者情報用チャンネルとMCSLOGは、`data/slack-channel-setup.json`の作成記録と
現在の送り先・接続設定が一致した場合に、作成元のprofileを明示して送ります。
既存の明示したチャンネルには、従来どおり`notify_bot_profile`を使います。記録が破損した場合や、新規作成先と一致する記録が未完了・
現在の接続設定と不一致の場合は、別profileへ切り替えず送信を保留します。
監視で`--config`を指定した場合も、その設定ファイルのあるrootの作成記録を使います。

## 常駐・診断

macOSの常駐処理は、導入したユーザーがログインしている間だけ動きます。停電・macOS更新・不意の再起動のあとは、そのユーザーがログインするまで収集・通知・ローカルAI・復旧監視は再開しません。施設で常時稼働させるMacでは、再起動後のログイン担当、スリープ停止、停電後の自動起動、FileVaultと自動ログインの関係を管理担当者と決めてください。自動ログインは物理アクセスと画面ロックの管理が必要です。

macOSの`ai.mcs.standalone`が定期8ジョブ、抽出worker3本、cmd/cmd_int取込と接続を所有します。
昼間（JST 08:00〜20:00）はバックグラウンド2枠、夜間は最大3枠で処理し、新着は次の空き枠を優先します。
クラウドの患者コンテキスト処理は抽出workerが所有する別の子プロセスで進めます。
保存済み添付のOCR・ローカル解析は毎分の独立ジョブが担当し、収集の失敗では停止しません。
OCRが無効なら処理せず終了します。
`backup.enabled=true`の場合は、offsite backupも同じhostの定期ジョブとして追加されます。
LLMとrepo外の復旧watchdogは別のnative supervisorが所有します。
個々の定期ジョブや抽出workerをcrontab・Hermes cron・LaunchAgentへ重複登録しません。

```bash
"$PY" mcs/ops/mcs_setup.py services --dry-run
"$PY" mcs/ops/mcs_setup.py services
"$PY" mcs/ops/mcs_setup.py doctor
"$PY" -m mcs_standalone status
```

サービスを使わず端末で動かすなら`"$PY" -m mcs_standalone run`を使います。
hostは同じdata rootに1つだけ起動できます。本文・秘密値を含まないheartbeatとlive PIDで稼働を判定します。
ログは`~/.mcs/data/standalone.log`、専用venv/scripts/modelsは`~/.mcs/`に置きます。
端末喪失に備える暗号化backupは、設定ファイルの編集だけでは定期実行されません。利用する場合は[バックアップと復元の手順](BACKUP.md)で保存先・鍵保管・登録・復元訓練を別途確認します。

### 自己回復と外部監視

- Slack/Discordの接続が切れても（トークン失効・障害・起動時のネット断）、hostは止まりません。
  接続だけを30秒から倍々（上限30分）の間隔で再接続し、収集・抽出・定期ジョブは続けます。
  設定・認証情報の変更による終了はすぐ再接続します。hostの全体再起動は設定変更・
  `services`の再起動要求・停止シグナルのときだけです。
- Slack/Discordのトークンが未登録のままhostを起動しても、hostは止まらず、収集・抽出を続けて登録を待ちます。
  この待機（`connector`の`last_error`が`credentials_missing`）は接続断として警報せず、hostの再起動も要求しません。
  登録には`mcs setup init`か`"$PY" -m mcs_standalone init`を使います。私有JSON（`data/slack-credentials.json`・
  `data/discord-credentials.json`）が保存されると、待機中の間隔を待たずに接続し直します。
  `.env`だけを書き換えた場合は、すぐには接続し直さず、待機の間隔が過ぎてから再試行します。
  登録を待っていた時間はその後の接続失敗の継続時間に含めません。
- 子プロセス（抽出worker・cmd・定期ジョブ）の異常終了も30秒から倍々（上限30分）で再起動し、
  成功で間隔を戻します。常駐する子（LINE WORKSアダプター・各drainer）は、10分続けて動けば失敗の回数を0に戻します。
  回数は`status`の`exits`に、接続の状態は`connector`に出ます。
- 独立した監視`local.mcs-health`（Linuxは`mcs-health.timer`）をhostの外に置きます。
  `services`が配置し、5分ごとに`health.json`と`standalone-status.json`を読んで、
  hostの停止、同じ子の3回連続失敗、接続の10分超の未回復、2時間超の更新待ち、
  未読収集の成功が途絶えたことを、コードと回数だけの警報で通知先へ送ります。
  `doctor`も同じ内容と監視の配置・稼働を確認します。
- スリープや再起動、前回の実行中にジョブの予定時刻を過ぎた場合は、直近の1回分だけを後で実行します。
  同じジョブの実行中に見送った時刻は`slot_skipped_running`、後から実行した時刻は`slot_catchup`としてログに記録します。
  各ジョブがどの予定時刻の分まで実行したかを`data/standalone-schedule.json`に保存します。
- 未読収集は10分ごと、履歴取得は毎時10分と40分の予定です。両方を同時に始めると、片方が書き込みロックを取れずに終わることがあります。
  片方が実行中なら他方の開始を保留し、`slot_deferred`をログに記録します。待つ間に次の予定時刻が来た場合も、実行するのは直近の1回分です。
  両方が待っていれば、原則として未読収集を先に始めます。履歴取得を待たせたまま、その後に予定していた未読収集を先に始めた場合は、次に履歴取得を優先します。
  再起動後は保存した実行記録と予定表から順番を決めます。保存された収集時刻を端末で扱えない場合は、未読収集を優先します。再起動のために中断して再実行を待つ収集は、先に始めた回には数えません。
  未読収集を待たせるのは履歴取得の起動から630秒まで、履歴取得を待たせるのは未読収集の起動から780秒までです。
  前のhostから引き継いだ処理の起動時刻が分からないときは、新しいhostの起動から数えます。上限に達すると、相手がまだ実行中でも開始します。書き込みロックを150秒以内に取れなければ、これまでどおり失敗として数え、同じ時刻の分は再実行しません。
  初回に予定時刻を迎えた未読収集と履歴取得は、他のジョブの起動失敗に備え、ジョブの起動前に実行待ちとして記録します。前のhostから同じ処理が動き続けていれば、重ねて記録しません。
- 再起動待ちは実行中の時刻指定ジョブを最大10分待ち、超えると停止して再起動後に追い付き実行します。
  更新（`update`）とcmd/cmd_intの処理は中断しません。
  これらの処理が残っている間は、`update`の実行上限（3600秒）に停止猶予の10秒を足した時間まで待ちます。
  停止開始から640秒（`update`・cmd/cmd_intが残っていれば3640秒）を過ぎても終わらない処理があると、
  hostは`connector_drain_timeout`を記録して終了し、`standalone.lock`を手放します。
- 更新markerが残っても、更新処理（`update.lock`の保持者）がなく更新記録も空なら、
  hostは60秒後にmarkerを孤立と判断して消し、処理を再開します（recoveryと同じ判定）。
  更新記録が残る場合は止めたままにし、復旧（macOSはrepo外watchdog、Linuxは
  `mcs_update.py recover`）に任せます。
- hostが強制終了（SIGKILL）された後の再起動では、前回の子プロセスを確認し、
  抽出workerは停止して起動し直し、定期ジョブ・cmdは終了まで待って二重実行を避けます。
- 状態ファイルは内容が変わったときと5秒ごとにだけ書き、ディスク満杯でも
  hostは落ちずにログへ1回記録します。

Linuxでは`"$PY" -m mcs_standalone service`コマンドがsystemd user serviceの候補を生成します。
`mcs_setup services`はユーザーsystemdへ配置します。Chrome・ローカルLLMなどの
既存macOS向け導入は別途必要です。Linux候補の生成・隔離テストと実機検証は区別します。

## 既存Hermes環境から切り替える

```bash
./install.sh --mode standalone
$HOME/.mcs/venv/bin/python3 mcs/ops/mcs_setup.py init --runtime-mode standalone
$HOME/.mcs/venv/bin/python3 mcs/ops/mcs_setup.py services
```

`install.sh`が接続方法の切り替え自体を、検証済みの設定の公開経路を通して確定します。設定や提供元の記録が導入の途中で変わった場合は、何も変更せず停止します。
Slack・Discordの接続設定（Botの操作対象や許可するユーザーID）は共有設定には無いため、切り替えの時点では未登録のままです。未登録の間、独立接続はメッセージを読み書きしません。`init`でこれらを登録し、`services`で常駐サービスを移行して切り替えが完了します。

接続設定を登録するまでの間は、設定検証が「独立動作の接続設定が不足している」状態を報告します。この間、MCSの収集・解析の常駐処理は動きますが、次の操作は設定検証を通らず実行できません。`init`で接続設定を登録するとすべて解消されます。

- 個別の設定変更（`mcs settings`など。ただし`init`は不足項目を集めるため使えます）
- 更新の事前検査（`mcs update`）
- 失敗ジョブの確認・再試行（`mcs jobs`）

切替が途中で中断されても、再実行は同じ状態を読み取って案内を続けます。接続設定が未登録の間は、再実行のたびに`init`への案内が出ます。

`services`は以前のmanifestに記録されたMCS所有cron・workerだけを確認して停止します。
停止を確認できなければ、新しいserviceを起動しません。
共有Hermes gatewayは停止しません。旧pluginは独立モードのinboxを処理しませんが、
同じBot認証情報で二重に接続しないようHermes側の該当接続を停止・無効化してください。
手動crontab、manifest外のworker、単体LINE WORKSサービスは別途確認して停止します。

ローカルLLMのモデル（容量は自動選択されたQwenで変わる）の保存先はモードごとに分かれます（Hermes: `~/.hermes/models`、
独立: `~/.mcs/models`）。Hermes管理のAIサーバー（`ai.hermes.llamacpp`）の登録が残っている間は、
ログインのたびに読み込まれて競合するため、MCS管理のサーバーの導入もモデルの移動も行いません。動いているサーバーはそのまま使えます。
MCS管理のサーバーへ移す場合は、Hermes側の登録を止めて削除してから`install.sh`を再実行してください。

Hermes側のAIサーバーが起動中なら止めます。

```bash
launchctl bootout gui/$(id -u)/ai.hermes.llamacpp
```

登録を削除して、`install.sh`を再実行します。

```bash
rm ~/Library/LaunchAgents/ai.hermes.llamacpp.plist
./install.sh --mode standalone
```

再実行では、固定版と一致するモデルは`~/.hermes/models`から`~/.mcs/models`へ自動で移動し、再ダウンロードは不要です（事前確認でもダウンロード先への接続を求めません）。
固定版と一致しないファイル・分割モデルの不足分は通常どおりダウンロードします。Hermesへ戻す場合も移動の向きが逆になるだけで同じです。

`:8080`のLLMを自分で用意する場合は`--no-llm`を付けます。移動しなかったモデルは、不要になれば手動で削除できます。

Hermesへ戻す場合は`./install.sh --mode hermes`、HermesのPythonで`init --runtime-mode hermes`と
`services`を実行します。独立サービスが停止したことを確認してからHermesの該当接続を使います。
実データや配送履歴を削除する必要はありません。

## 更新・復旧

**v1.5.2へ更新する場合**は、[現在の版に応じた手順](UPGRADE_AGENT.md#v152-へ更新するとき)を確認してください。
v1.1.2以前の場合は、先に[途中の版への更新ができるか](UPGRADE_AGENT.md#settings-upgrade-route)を確認してください。
v1.5.2への更新には移行先の更新ツールを使い、Macのターミナルで `plan` と `apply` の前に `--target-standalone` を付けます。
途中で更新が止まった場合は[復旧手順](UPGRADE_AGENT.md#7-失敗時巻戻し)で状態を確認します。

### 導入済みの更新プログラムを使える場合

対応する更新プログラムと`mcs`コマンドを導入済みの場合は、次の順で進めます。

1. 計画だけを見る場合は`~/.local/bin/mcs update plan`。取得済みの公開タグを対象にし、タグの追加取得や適用は行いません。
2. 更新する場合は`~/.local/bin/mcs update`。公開版を選び、計画と必要な再導入を確認してから、最後に実行を選びます。Enterだけでは更新を始めません。
3. 結果を読み、`~/.local/bin/mcs doctor`で残る確認と未検査項目を調べます。次に`~/.local/bin/mcs doctor --probe services`で、明示した常駐処理の追加診断を行い、最後に通知先で応答を確認します。実際の収集再開はこれらと分け、未確認なら利用開始済みとは扱いません。

導入先・更新プログラム・以前の導入設定などを確認できない場合は停止します。旧版や未対応のupdater、外部から取り出した更新ツール、未公開候補をこの経路で適用できるとは扱いません。内部引数の追加、設定や保留記録の削除、新しいcloneで拒否を回避しないでください。詳細は[対応する導入済みstandaloneの対話更新](UPGRADE_AGENT.md#1-a-対応する導入済みstandaloneの対話更新)を参照します。

既存の承認・理由・receipt、送信不確実性の抑止、添付pin、安全な既読化を維持します。
更新marker中はhostが背景処理を止め、自分のupdaterを維持します。
更新後はdrainer復帰をlive PIDで検証し、hostが処理・ロック解放後に新コードで再起動します。
repo外watchdogはhostが停止した場合も復旧を試みます。

更新や巻き戻しの結果を保存した直後に処理が中断すると、常駐プロセスへの再起動要求だけが残る場合があります。
対応する復旧ツールは対象の版とプロセスの起動世代を照合し、未発行の要求だけを引き継ぎます。旧版の復旧ツールはこの記録を無視します。
すでに同じ世代への要求が期限を過ぎていれば、自動で上書きしません。
`restart_request_failed` が出たら、更新を繰り返さず、手順3で稼働状態を確認してください。

独立モード非対応タグへの更新・ロールバックは変更前に拒否します。
導入前のタグへ戻す必要がある場合、先にHermesモードへ移行してください。
実MCS・実テナント・実LLM・稼働サービスの動作は、隔離したテストの成功だけでは検証済みになりません。
