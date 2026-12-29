# インストールガイド

新規導入は薬局専用です。初めてのMacには、このMacでまちそいを使う[Path B（MCS単独）](#b-1-導入設定)を推奨します。薬局の共有MCSアカウントは専用Chromeで確認してください。このMacだけで保存済みの投稿を読む場合、職員登録は不要です。職員としてログインして在宅台帳を編集する場合は、Tailscale内の固定URLを有効にし、テナント管理者のパスキーを登録します。

外部チャットへの通知は任意で、使う場合の推奨はSlackです。DiscordとLINE WORKSは非推奨ですが、既存の接続はそのまま使えます。Hermesと連携するPath Aは、新規導入では推奨していません。

Hermes経由の導入・更新にはuvが必要です。Hermesのディレクトリで依存を解決し、安全性のための依存設定を適用します。uvがない場合は変更前に停止し、pipへ切り替えません。`--no-brew`を使う場合はuvを事前に導入してください。

Hermes連携では、[Hermes v0.22.2](https://github.com/NousResearch/hermes-agent/releases/tag/v0.22.2)をベースにしたMCS companionのcommit `2c08ca7ade8f867d07e4bff6581be54405b0c9d0` を使います。既存のHermes環境を移行する場合は[更新手順](UPGRADE_AGENT.md)に従ってください。

導入と運用を担当する方のための設定ガイドです。初めての方は[日本語の対話形式で進める手順](EASY_SETUP.md)からお読みください。

CodexやClaude Codeで新規導入・更新するときは、実行前に[機能ごとの質問票](SETUP_QUESTIONNAIRE.md)を使い、質問画面で1問ずつ確認します。すでに決めたことは引き継ぎ、現在の設定を使うか、変更するか、後で決めるかを選べます。回答だけで設定は変わりません。氏名、ログインID、パスワード、APIキーは本人が端末で入力し、質問への回答には含めません。

| 目的 | 手順 |
| --- | --- |
| macOSで新たに導入し、事業所のまちそいを開く | [独立実行ガイド](STANDALONE.md)と[テナント管理者の初回登録](EASY_SETUP.md#アカウント初期設定の分岐)に進みます。Hermesは不要です。 |
| 導入済みのHermesとの連携を続ける | [Path Aの最短手順](#最短手順path-ahermes連携を続ける方向け)に進みます。 |
| 通知先やロック画面の表示を確認する | [設定ウィザード](#setup-wizard)で保存前の確認まで進みます。 |
| iPhoneやほかのMacで患者画面を使う | [まちそいと固定URL](LOCAL_CHAT.md#スマホから使う常駐モード)で接続方法を選びます。同じ職員でも[端末ごとに登録](LOCAL_CHAT.md#同じ職員で端末を追加する)します。 |
| 更新や中断からの復旧を進める | [更新手順](UPGRADE_AGENT.md)で現在の状態を確認します。 |

### 薬局と台帳の初回登録

**1台のMacに登録できるのは1テナントです。現在のテナント種別は「薬局」のみです。** このMacを使う1事業所を登録します。通常の保存先は `~/.mcs` です。登録後はテナント種別・事業所・共有MCSアカウントを変更できません。同じ事業所の職員は交代できます。

`mcs setup`（`mcs setup init`）で薬局を登録する条件は、導入の状況によって異なります。

- **新規導入でMCSのログインIDを初めて設定するとき**は、保存時に薬局の登録が始まります。対話形式では保存前に、同じログインIDをもう一度入力します。入力内容は表示されません。`--yes` は再入力を求めないため、[本人の端末で2回入力する例](#noninteractive-first-login)を使ってください。
- **登録を中断した場合や、登録後にログインIDの設定を失った場合**は、同じMacで `mcs setup` を実行し、前と同じMCSログインIDで再開してください。
- **MCSログインIDが設定済みで、薬局が未登録の従来環境**では、更新、対話での通常の保存、`mcs setup init --yes --set KEY=JSON` による設定変更では薬局を登録しません。台帳の所属は変わりません。未登録でも既存の共有MCSアカウントは変更できません。薬局を登録する場合だけ、下の手順で `--register-device` を指定します。
- **薬局が未登録の従来環境でログインIDの設定を失った場合**は、台帳や設定を削除せず、本人が `mcs setup` で以前と同じログインIDを入力します。収集済みの台帳を確認できれば、通常の保存では未登録のままです。保存後に `mcs setup browser` を開き、以前と同じ共有アカウントか確かめ直してください。登録を希望する場合だけ、下の手順で本人IDを照合し、`--register-device` を指定します。

新規導入で `mcs setup browser` を使えるのは、基本設定を保存した後です。[専用Chromeでの初回ログイン](#初回の専用chromeとセッション確認両モード共通)で薬局の共有アカウントを確認します。固定URLを使わない場合も、確認が済むまで収集は始まりません。

**従来の環境で薬局を登録するとき**

MCS台帳に収集記録がある場合、MCSから直接取得した本人ID（`/users/self`）が1種類だけ記録され、設定済みの本人IDと一致する必要があります。氏名や名簿だけでは照合できません。

在宅台帳がある場合はMCSの収集記録がなくても、MCS台帳に残る本人IDとの照合が必要です。登録する方は、在宅台帳がこの薬局のものか確認してください。別の場所から台帳を取り込まないでください。

1. 本人IDが未確認なら、まず収集の許可を確かめます。`mcs setup browser` で薬局の共有アカウントを確認し、定期収集でMCSの本人情報を取得できたことを確かめてから登録します。本人IDが一致しない場合は中止します。
2. `mcs setup init --register-device` を実行します。対話形式では「保存前の確認」で薬局専用のMacになることを確認し、同意してから保存してください。`--yes` で質問を省く場合も、登録には `--register-device` が必要です。

台帳をほかの処理が使用中で、1秒待っても使えなければ登録を中止します。更新や復元が保留中の場合も登録できません。設定ファイルを保存する前にパスワードや辞書の準備が済んでいる場合があります。処理の終了と保存状況を確かめてから、同じIDで再開してください。

台帳の所属を示す印には自動生成したテナントの識別子とテナント種別だけを記録します。ログイン情報や医療情報は含みません。

登録後は、閲覧用のスナップショットが再公開され、[新しいバックアップ](BACKUP.md#local)が作成されたことを確認してください。登録前の写しは、このMacの運用台帳として復元できません。

<a id="現在のローカル入口"></a>
### このMacで使うコマンド

初回は `sh scripts/mcs install` から始められます。導入時に `install.sh` が[共通CLI](../../mcs/ops/mcs_cli.py)を `~/.local/bin/mcs` に配置します。以降は `~/.local/bin` を `PATH` に加えるか、下の例の `mcs` を `~/.local/bin/mcs` に置き換えてください。

| 操作 | コマンド |
| --- | --- |
| 操作の一覧を見る | `mcs --help` |
| 設定できる項目を調べる | `mcs setup --help`。初期設定の引数と入力例は `mcs setup init --help` で確認できます。 |
| 導入や機能の使い方を読む | `mcs setup guide` で9項目を表示。番号（1〜9）か英字の項目名を付けます。たとえば `mcs setup guide 2` と `mcs setup guide accounts` は「職員と端末」です。設定や台帳を読み書きしません。 |
| 導入・更新で見直す機能を選ぶ | 新規導入前は `sh scripts/mcs install --survey`、ソフトの準備後で初期設定の保存前なら `mcs setup survey install`、設定済みなら `mcs update survey`（`mcs setup survey update` と同じ）。[質問票](SETUP_QUESTIONNAIRE.md)の最後に必要な手順を表示します。回答は自動保存されず、設定の変更や外部送信の承認も行いません。 |
| 導入する | `mcs install` |
| 対話形式で初期設定する | `mcs setup`（`mcs setup init` と同じ）。登録済みのMCSログインIDは表示しません。 |
| 動作に必要な条件を確かめる | `mcs setup check` |
| 問題のある箇所を調べる | `mcs doctor` で「要修正」と「注意あり」の項目を確認する |
| 通知の保留や収集の内訳を調べる | `mcs doctor --probe data` |
| 解析の進み具合を調べる | `mcs doctor pipelines` |
| まちそいのアドレスを表示する | 設定した配信元のMacで `mcs setup remote --url`。登録コードは含みません。 |

新規導入では外部AIの設定も施設の `config.json` に保存します。既存環境の設定は[更新手順](UPGRADE_AGENT.md)で移行します。
`mcs update` は更新計画を表示して実行するかどうかを確認します。`mcs recover` は中断した更新の状態を調べ、復旧するかどうかを確認します。個別のサブコマンドと自動監視の動作は変わりません。`install.sh`、`mcs_setup.py init/check/doctor`、更新用のbootstrapも使えます。

`mcs doctor` は設定、実行環境、通知の配送処理の起動状況、保存済みの運用記録を表示します。未確認の項目は正常と判断しません。既定では外部サービスやローカルAIへの接続テスト、患者DBの読み取りを行いません。外部AIのキーは登録状況を確認し、値を表示しません。

- `--probe services` で常駐処理を、`--probe llm` でローカルAIへの接続を調べます。`--probe data` は復元後の配送保留、収集や処理の記録を確認します。複数の範囲を調べるときは `--probe` を繰り返します。
- [診断結果](../../mcs/ops/setup/setup_doctor.py)にはPython、SQLite、接続ライブラリのバージョンが出ます。対象は選択した実行環境と、配備済みの復旧用の実行環境です。実際にサービスへ接続できるかは別に確認します。
- `--json` はこのMacでの調査用です。サポートには[共有用の表示](COLLECTION_DIAGNOSTICS.md#サポートへ共有する診断)を使い、送る前に内容を確認してください。

手動更新を中断した場合は、更新後処理・再インストールの子プロセス群を停止・回収してから中断を返します。
回収の待機時間を制限し、元の中断・エラーを維持します。中断を更新完了とは扱わず、完了状態は既存の復旧手順で確認してください。

> **AI エージェントにセットアップさせる場合:** 対話実行用の手順書は
> [SETUP_AGENT.md](SETUP_AGENT.md) にあります — その文書を
> エージェントに読み込ませれば、前提確認→形態選択→設定投入→検証
> までを対話的に実行します。Codex・Claude Code・Devinなどには
> リポジトリURL（https://github.com/127yuta/machisoi）を読み込ませ、
> 正常動作の継続確認が終わるまで同じセッションを維持してください。

**LINE WORKS を使う場合（非推奨・既存の接続向け）:** 独自接続アダプターの
[導入・接続手順](LINEWORKS.md)へ進んでください。本体の依存導入後に
`mcs_setup.py init` と `python -m lineworks_adapter init/check` で設定し、
Hermesアドオン形態でカード・操作を使う場合は `run` で起動します。
スタンドアローンでは独立hostがアダプターを起動するため、`run` は使いません。
LINE WORKS 通知には Hermes の通知 plugin・gateway は不要です。
Hermesアドオン形態の定期収集には gateway の起動が必要です。

## 最短手順（Path A・Hermes連携を続ける方向け）

Hermes連携は新規導入では推奨していません。初めての方は[はじめての導入ガイド](EASY_SETUP.md)に従い、MCS単独で導入してください。この節は導入済みのHermesとの連携を続ける方向けの手順です。

**事前に用意するもの**（Python は不要 — `install.sh` が導入する）:

- macOS 13 以降の Mac（Apple silicon 推奨）に、普段使いのユーザーで
  ログインしていること（`sudo` や root では実行しない）
- Xcode Command Line Tools（`xcode-select --install`）と
  [Homebrew](https://brew.sh/)
- 空きディスク約 12 GB以上（メモリが32 GB以上のMacでは約36 GB以上。
  [メモリごとの必要容量](#model-capacity)）
- github.com・huggingface.co へ接続できるネットワーク。MCS（www.medical-care.net）へは
  プロキシを通さずに接続できること
- MCS のログイン ID とパスワード
- 通知を使う場合: Slack app（推奨・作り方は付録B）。Discord bot（付録A）と[LINE WORKS Bot](LINEWORKS.md)は非推奨ですが、既存の接続はそのまま使えます

**手順**:

1. 職場が指定した版の正式公開を確認し、そのタグを指定して取得する。以下はv1.5.3の例。最後に `v1.5.3` が表示されたら次へ進む。

   ```bash
   git clone --branch v1.5.3 https://github.com/127yuta/machisoi.git hermes-mcs &&
     cd hermes-mcs &&
     git tag --list --points-at HEAD
   ```

2. 事前チェックをする。読取り専用で、何も書き込まない。`要対処` の行の下の `対処:` を実行し、
   `事前確認: 導入を妨げる問題 0件` になるまで繰り返す。

   ```bash
   ./install.sh --mode hermes --preflight
   ```

3. （任意）各ステージで何が作られるかを表示する。

   ```bash
   ./install.sh --mode hermes --dry-run
   ```

4. 導入する。途中で止まった場合の次の操作は、最後に出る `エラー:` 行で決まる（§7-1）。

   ```bash
   ./install.sh --mode hermes
   ```

LLM・復旧設定のファイル配置や一時ファイルの削除に失敗した場合も、`install.sh` は非0で停止する。
権限・空き容量を修復して再実行する。`--recovery-python` を明示した場合は、
`--no-recovery` と併用した事前チェックでも指定を検証する。

`install.sh` の最後に「ソフトの準備が完了しました」と出たら、「次にすること」を確認してください。設定を引き継いだ場合は、未完了の手順だけを進めます。設定や接続の状態は `~/.local/bin/mcs setup check` で確認できます。

初期設定が必要なら、ターミナルで続けて設定するか、後で次のコマンドを実行してください。`--no-services` を指定した場合は後で設定します。`mcs setup` は導入時に選んだ実行方法に合わせて、仮想環境のPythonを使います。

```bash
~/.local/bin/mcs setup init
```

困ったときは次のコマンドで状況を調べます。導入時の必須条件の確認には `~/.local/bin/mcs setup check` を使います。

```bash
~/.local/bin/mcs doctor
```

**初期設定の結果を確認する**

1. `設定を保存し、動作条件を確認しました。` と出たら、続いて専用のChromeでMCSにログインし、ターミナルで薬局の共有アカウントを確認してください。後で行う場合は `~/.local/bin/mcs setup browser` で開きます。収集には、MCSにログインしたプロファイルとCDPポート `:9333` が必要です（§A-5）。
2. `設定は保存しましたが、利用開始に必要な確認が残っています。` と出たら、画面の指摘を読んでください。`mcs doctor` で残っている項目を調べ、`mcs setup` で設定を再開します。更新を中断したときだけ `mcs recover` を使います。
3. `--no-services` で登録を省いた場合は、本人が登録と起動を承認したときだけ、§A-4の `services`、`check` の順に実行してください。更新後に常駐処理の配置が設定と一致しない場合も同じ順で実行してください。
4. LINE WORKSを使う場合は、[接続ガイド](LINEWORKS.md)で接続を確認します。カードや操作を使う場合はCallbackと独立した常駐処理を設定してから、もう一度診断します。

`check` の結果だけでは、ログインや収集、選んだ通知先への到着は確認できません。§A-5でそれぞれ確かめてください。

**成功の目安**:

- `--preflight` の最終行が `事前確認: 導入を妨げる問題 0件、注意 N件`（exit 0）
- `install.sh` の最後に「ソフトの準備が完了しました」と6段階の結果が出て、初期設定が必要かどうかが分かります。途中で止まると「エラー: 導入を中断しました。…」と表示されます（§7-1）。
- `check` の最終行が `設定確認: 正常 （問題0件、注意N件）`（exit 0）。
  `注意:` 行は動作を止めないが、内容は一度確認する
- `check` が OK であれば `local.mcs-cmd`・`local.mcs-int`・
  `ai.mcs.extract-drainer`・`ai.mcs.extract-drainer-2`・`ai.mcs.extract-drainer-night`の抽出worker3本と`org.mcs.recovery`
  と、llama-server（`ai.hermes.llamacpp` か `ai.mcs.llamaserver` の
  どちらか）のロード状態も確認済み（未ロードは `check` の error になる）。
  `doctor`の既定では常駐処理は未検査。明示した`mcs doctor --probe services`で常駐処理を追加診断できるが、通知到着の証明とは分ける

メッセージ別の対処は §7 トラブルシューティング。詳細な仕組みは以下の各節。

## 概要

hermes-mcs の新規導入手順。導入形態は次の2つ:

- **Path B — スタンドアローン**（新規のMacの標準）は `./install.sh --mode standalone` で導入します。収集・保存・閲覧・抽出・定期実行・監視・更新をMCS単独で行います。推奨はこの形態です。外部チャットへの通知は任意で、使う場合の推奨はSlackです（DiscordとLINE WORKSは非推奨）。[専用手順](STANDALONE.md)を参照してください。
- **Path A — hermes-agent アドオン** は、導入済みのHermesとの連携を続ける場合に `./install.sh --mode hermes` で導入します。新規導入では推奨していません。

## 0. 導入形態の選択

B は `install.sh --mode standalone`（[STANDALONE.md](STANDALONE.md)）の場合。
§3 の独立モードでも、接続先の設定と認証情報を登録すれば Slack/Discord の配送・カードを使える。

<a id="capabilities-acceptance"></a>

### 機能ごとの利用条件

外部利用は個別に書面契約した顧客が対象です。運用する端末で各機能の動作を確認してください。外部通知を追加した場合は、指定した通知先に届くことも確認します。

| 機能 | 利用条件 |
|---|---|
| OS・CPU・メモリ | 新規導入の推奨はmacOS・Apple silicon。資源条件は次節 |
| 実行方式と定期実行 | 新規導入の推奨・既定はstandalone。既存設定の方式は保持し、Hermes連携は明示選択（新規導入では非推奨） |
| まちそい | 新規のMacではTailscaleの固定URLと職員認証を設定。外部通知は不要 |
| Slack・Discord・LINE WORKS | 任意。利用する場合に通知先・許可範囲・資格情報を設定。外部通知の推奨はSlack。Discord・LINE WORKSは非推奨（既存の接続は維持） |
| 収集・保存・全履歴・検索 | 定期収集は10分間隔。Chrome/CDPとMCSセッションが必要。既読化は取得完了とsnapshot timestampの条件を維持 |
| 通知・カード・タスク・シグナル | Slackは設定にかかわらず元投稿のスレッドに返信カードを配送。Discordは`card_thread=true`かつ`reply_cards`省略または`true`で有効（`card_thread`はinit既定ON、`reply_cards`は省略時ON、LINE WORKS対象外）。Discordの旧カードは形式を保持。シグナル通知は`signals.notify`既定OFF |
| MCSスタンプ | MCS本人ID（`mcs_account_user_id`）・明示設定した操作者（`stamps.operators`、移行期は `stamps.operator` 1人も可）・対話通知（または書き込み可能なまちそい）が揃うと省略時ON。`stamps.enabled=false`で無効。押下者取得は既定OFF |
| ローカルAIの抽出・要約 | ローカルLLMを使う。`--no-llm`では別途準備が必要。未解析・処理待ち・失敗を表示。共有brokerは別の明示設定（`config.json` の `local_llm.admission`、`MCS_LLM_ADMISSION` も可）で既定OFF。有効にした直後は受付が閉じており、AIサーバーが30分以上たってから再起動されるまでローカルAIの処理は待機する。その間は`mcs_setup.py check`がエラーになる（[受付の開閉](../development/LLM_RUNTIME.md#admissionの一生)） |
| 他職種一覧 | 投稿者は追加設定なしで表示します。参加メンバーの事業所と職種の取得（`care_team_metadata`）は、新規導入でも更新後でも未設定ならオンです。明示したオフは維持します。[取得しない場合](SETUP_QUESTIONNAIRE.md#他職種情報を取得しない場合)は、初回ログイン前、更新では予約・適用前に、オフで保存されたことを確認してください。本人ID（`mcs_account_user_id`）を照合し、個人の部屋ごとに前回の試行から24時間以上あけて順に取得します。失敗した場合も同じ間隔をあけます。この取得で氏名や連絡先は保存しません。[一覧の見方](manual/patients.md) |
| 患者コンテキスト・原記録の閲覧 | `patient_context`の生成・限定閲覧は省略時ON。不正設定は停止。新着抽出への`patient_state_context`は別設定で既定OFF。登録薬剤・検査GETの`clinical_metadata`も既定OFF |
| Jev形式の追加解析・canonical | `semantic.mode` の既定は `assist`。モードと判定先を省略した場合、判定先はJevキーがなければこのMac、あれば外部Jev。外部Jevの上限は1日10000要求、モードを指定して予算を省略した場合は0。`summary_mode`・`loop_mode`は既定assist・`extract_qc`は既定OFF。本文の外部送信には対象・予算等の条件が必要 |
| 医薬品照合・公開薬情報 | 辞書は出所・SHA・承認へ束縛。公開マスターの薬品名・一般疾患だけをTinyFish経由で照会。トークンなしの場合は停止 |
| ローカル診断・共有表示 | `mcs doctor`の既定では追加probeなし。`--share`は固定項目の表示と手動コピー |
| CSDCの接続監視 | `sdc.enabled` を省略すると、状態報告・指示の確認を行う専用ジョブが有効。接続先の登録と定期報告は別の手順です。登録時の送信項目を確認し、状態報告を送る場合は別途同意します。[導入方式ごとの配置と停止](SDC_SELF_MONITORING.md) |
| 診断の自動送信 | 診断イベントの自動送信には監視とは別の同意が必要です。ローカルの `doctor --share` は手動で共有するための表示です。 |
| 遠隔支援・限定再起動 | 定型診断や限定再起動には対象案件、顧客の同意、署名、期限付きの権限が必要です。顧客向けの接続条件は[状態監視の手順](SDC_SELF_MONITORING.md)を確認してください。 |
| バックアップ・端末復元 | ローカル静的DBは日次・3世代（まちそいの台帳も同じ）。暗号化offsiteの`backup.enabled`は既定OFF、鍵・独立receipt・保持等を明示設定 |
| 更新・中断復旧・rollback | 既存の計画・確認・lock・互換判定を使用。DB復元等の権限を追加しない |

## 1. 共通の前提条件

| 項目 | 要件 |
|---|---|
| OS | macOS 13 以降（Keychain・launchd を使用。他 OS は収集本体のみ手動で動くが未検証） |
| CPU・メモリ | ローカルAIはApple siliconを推奨。installerはarm64以外では警告しますが、性能や正式対応を保証しません。RAMの最低値・推奨値は未測定で、installerにRAM容量の合否判定はありません |
| 実行ユーザー | 普段使いのユーザー。`install.sh` は root / `sudo` 実行を拒否する |
| Xcode Command Line Tools | `xcode-select --install`（git と Homebrew が必要とする） |
| Homebrew | 両形態で、`brew` が使えること（`--no-brew` を使う場合を除く） |
| Python | `install.sh` は両形態でPython 3.14系（`<3.15`）の実行環境を用意する。Hermesはhermes-agentのvenv、独立モードはMCS専用venvを使う。`--no-brew`では必要なPythonを別途準備する。通常の実行・診断はPython ≥3.14が必要。更新前のPython 3.10互換は移行用の限定経路であり、通常動作の対応下限ではない |
| SQLite | 定期ジョブと復旧監視に使う各Pythonで、WAL-reset問題を修正したSQLiteが必要です。対象は3.51.3以降、3.50系では3.50.7以降、3.44系では3.44.6以降です。各Pythonの `sqlite3.sqlite_version` で確認してください。`sqlite3` コマンドのバージョンでは判断できません。macOS標準の `/usr/bin/python3` が使うSQLiteが3.51.0なら対象外です。事前確認（`--preflight`）では、既存の実行環境を使う場合はその環境のSQLiteを調べます。新たに実行環境を作る場合は、候補のPython 3.14のうち条件を満たすものを優先します。段階1でPythonを追加した場合の確認は段階2の開始時です。`--no-recovery` で復旧監視を省いても、定期ジョブの要件は変わりません。復旧監視に別の独立したPythonを使う場合は `--recovery-python` で指定してください。要件を満たさないかバージョンを確認できない場合は、[§7の対処方法](#7-トラブルシューティング)を参照してください。 |
| Google Chrome | MCS にログインしたプロファイルで CDP ポート `:9333` を使う |
| ネットワーク | 導入時の取得元（下の段落）へ接続できること。MCS（www.medical-care.net）へはプロキシを通さずに接続できること。MCSとの通信はプロキシの設定を使わない |
| ディスク | `--preflight`の導入前閾値は基本6 GBに、選択されたモデルの容量を加えた値（[モデルごとの必要容量](#model-capacity)）。`--no-llm`または必要なモデルファイルがすべて既存なら6 GB。閾値は長期運用の必要容量ではなく、DB・添付・ログ・バックアップは利用量に応じた余裕が必要 |
| MCS アカウント | ログイン ID とパスワード（自動再ログイン `auto_login` で使用） |
| TYPESAFE_API_KEY | 外部Jev用。MCSの `.env`（0600）に登録すると、`semantic.judge=jev` の品質確認で使用。未登録でも意味解析はローカルで動く |
| MCS_ANTHROPIC_API_KEY | Anthropic用。MCSの `.env`（0600）に登録し、利用先の設定に従って患者文脈更新・履歴解析に使用。未登録でも、これらの処理はローカルで動く |
| MCS_OPENAI_API_KEY | OpenAI用。MCSの `.env`（0600）に登録し、選択時は用途別モデルで患者文脈更新・履歴解析に使用。未登録でも、これらの処理はローカルで動く |
| 通知先アプリ | Slack app・Discord botは両形態で作成・権限設定（付録A/B）。Path Bでは[独立モード](STANDALONE.md#slackとdiscordの接続準備)へ認証情報を登録する。LINE WORKS Botは両形態で[独立接続](LINEWORKS.md)を設定 |

各施設の設定は、その施設の `~/.mcs/config.json`（0600）に保存します。初回導入時に自動で作成し、共通設定と Anthropic・OpenAI・Jev の設定を一緒に管理します。提供元を切り替えても、選んでいない提供元の値を保持します。設定の変更は設定画面またはCLIから行います。APIキーは引き続きMCS専用の `.env` で管理します。
提供元設定の全ファイルを保存した直後に中断し、保留記録が残った場合は、担当者が `mcs_setup.py provider-pending-finalize --operation <記録のoperation> --confirm-human --reason <理由>` を実行できます。保存済みファイルと記録のハッシュが一致すると、承認を記録して保留記録を退避します。
外部Jev・Anthropic・OpenAIには患者名を含み得る本文・文脈を匿名化せず送ります。`semantic.judge=local` の判定はTypeSafeへ送りません。キー登録前に[対象・予算・保持条件](CLOUD_LLM.md)を確認してください。明示したOFFと低い予算は維持します。

導入時の取得物と運用中の通信は別です。基本ツールはHomebrew、Python依存はPyPI、Hermes連携本体はGitHub、モデルはHugging Faceから必要に応じて取得します。モデル・Chrome・通知SDKはこのリポジトリへ同梱していません。`--no-llm`はモデル取得とAI常駐の設定を省略しますが、AIの処理が利用可能になったことを意味しません。

<a id="model-capacity"></a>

ローカルAIモデルの自動選択では、対応済みのQwen GGUFがすでに `models/` にあれば容量の大きいモデルへ置き換えずに再利用します。未導入のMacでは、どの低スペックMacでも下限をQwen3.5-9Bとし、次の容量・チップ条件で上位モデルを選びます。必要な空き容量は、モデルが未取得の場合に `--preflight` が求める値です。

| 条件 | 選択 | 取得量 | 必要な空き容量 |
|---|---|---:|---:|
| 32 GB未満、またはメモリ量を検出できない場合 | Qwen3.5-9B Q4_K_M | 約5.7 GB | 約12 GB |
| 32 GB以上36 GB未満 | Qwen4-35B-A3B UD-IQ4_XS（2分割） | 約32.0 GB | 約36 GB |
| 36 GB以上48 GB未満 | Qwen4-35B-A3B UD-Q4_K_XL（2分割） | 約36.2 GB | 約40 GB |
| 48 GB以上64 GB未満 | Qwen4-35B-A3B UD-Q6_K（2分割） | 約50.9 GB | 約54 GB |
| 64 GB以上128 GB未満 | Qwen4-35B-A3B UD-Q8_K_XL（2分割） | 約62.3 GB | 約65 GB |
| 128 GB以上512 GB未満のMax/Ultraチップ | Qwen3.5-122B-A10B Q4_K_M（3分割） | 約76.5 GB | 約78 GB |
| 512 GB以上のUltraチップ | Qwen3.5-397B-A17B Q4_K_M（6分割） | 約244.1 GB | 約234 GB |
| 上記以外の128 GB以上のチップ | Qwen4-35B-A3B UD-Q8_K_XL（2分割） | 約62.3 GB | 約65 GB |

`--preflight` は空き容量を1 GB＝1024³バイトで表示します。取得量は1 GB＝10億バイトの値なので、512 GB以上の行では必要な空き容量のほうが小さい数字になります。

近年のMacでは、16 GB・24 GBのMac mini・MacBook Air・iMacはQwen3.5-9B、32 GB以上のMacはメモリに応じたQwen4-35B-A3B、128 GBのMacBook Pro・Mac StudioのMax構成と256 GBのMac Studio Ultra構成はQwen3.5-122B-A10B、512 GBのMac Studio Ultra構成はQwen3.5-397B-A17Bが対象です。Qwen4は32 GBではUD-IQ4_XS、36 GBではUD-Q4_K_XL、48 GBではUD-Q6_K、64 GB以上ではUD-Q8_K_XLです。チップ名やメモリを検出できない場合は安全側のQwen3.5-9Bです。Qwen4-35B-A3Bにはllama.cpp 1.1.1以降が必要で、engramをSSDから読み、内蔵MTP（`draft-mtp`）と非thinking向けの設定を使います。自動判定を明示的に変える場合は、導入前に `MCS_LOCAL_MODEL` を `qwen3.5-9b`・`qwen3.8-27b`・`qwen3.6-35b-a3b`・`qwen4-35b-a3b-iq3xxs`・`qwen4-35b-a3b-iq4xs`・`qwen4-35b-a3b-q4kxl`・`qwen4-35b-a3b-q6k`・`qwen4-35b-a3b-q8kxl`・`qwen3.5-122b-a10b`・`qwen3.5-397b-a17b` のいずれかへ設定してください。`qwen4-35b-a3b` と `qwen4` はUD-IQ4_XSの別名です。24 GBのMacでQwen4を使う場合は、`MCS_LOCAL_MODEL` に `qwen4-35b-a3b-iq3xxs`（UD-IQ3_XXS、2分割で約28.7 GB）を指定してください。

必要なメモリと処理速度は、使うモデルと同時に動かすサービスに合わせて導入先のMacで確認してください。

## 2. Path A — hermes-agent アドオン（新規導入では非推奨）

導入済みのHermesとの連携を続ける方向けです。初めての方は[Path B](#3-path-b--スタンドアローンhermesなし全mcs機能)を使います。

### A-1. リポジトリの取得と依存の自動導入

職場が指定した版の正式公開を確認し、そのタグを指定します。以下はv1.5.3の例です。最後に `v1.5.3` が表示されたら次へ進みます。

```bash
git clone --branch v1.5.3 https://github.com/127yuta/machisoi.git hermes-mcs &&
  cd hermes-mcs &&
  git tag --list --points-at HEAD
```

事前チェックは読取り専用で、`正常`・`注意`・`要対処` と `対処:` を表示する。

```bash
./install.sh --mode hermes --preflight
```

導入は何度実行しても、既存分を skip し、中断分を再開する。

```bash
./install.sh --mode hermes
```

`./install.sh -h` が全オプションを表示する。主なもの:

| オプション | 動作 |
|---|---|
| `--preflight`（別名 `--check-only`） | 前提条件を読取り専用で確認し `正常`/`注意`/`要対処` を表示。要対処には `対処:` 行で直し方が付く。要対処が1つでもあれば exit 1。何も書き込まない |
| `--dry-run` | preflight に加えて、各ステージが何を作成・変更するか（`[新規]`/`[既存]`）を表示。何も書き込まない。要対処があれば exit 1 |
| `--defer-setup` | [Path Bの新規導入](#b-1-導入設定)で今回だけ初期設定を後回しにする。質問票が示す事前確認と導入の両方に付く。ソフトの準備後は `mcs setup survey install` で初期設定の手順だけを確認できる。常駐処理の登録を省く指定は別の `--no-services`。Path A、初期設定の保存後、更新時には使えない |
| `--mode hermes\|standalone` | 実行方式。省略時は既存 `config.json` の `runtime_mode` を引き継ぐ。初回の対話実行と、初期設定（`mcs setup`）を終える前の対話での再実行では、保存済みの方式があっても尋ねる（Enter=standalone）。Hermes連携を続ける場合は `--mode hermes` を付けるか「2」を選ぶ。設定のない初回の非対話実行は standalone。既存データだけがある場合は安全側に hermes を保持。standalone では位置引数 `HERMES_HOME` は指定不可（[STANDALONE.md](STANDALONE.md)） |
| `--recovery-python PATH` | 復旧用の監視プログラム（stage 6）を動かす独立したPythonの絶対パス。指定したPythonは書き込み前に検査します。Python 3.14以上で、SQLiteのWAL-reset修正が必要です。更新対象のチェックアウト内にあるPythonは使えません。指定したパスは私有の `config.json` の `recovery_python` に保存され、後から `mcs_setup.py init --yes --recovery-python <絶対パス>` でも変更できます。未指定時は保存済みのパスを使います。保存済みのパスもなければ `/opt/homebrew/bin/python3.14`、`/usr/local/bin/python3.14`、`/usr/bin/python3.14`、`PATH` 上の `python3.14` の順で、最初に実行できるものを選びます。要件を満たさない場合も、別のPythonへの自動切り替えや導入はしません。 |
| `--force-repo` | 別の checkout から導入済みの環境（plugin symlink・`~/.mcs-recovery/repo_path`・services）を、この checkout に切り替えることを許可する（§A-7） |
| `--no-brew` / `--no-llm` / `--no-plugin` / `--no-services` / `--no-recovery` | ステージ 1 / 4 / 3 / 5 / 6 をスキップ（下記） |
| `[HERMES_HOME]`（位置引数） | 既定 `~/.hermes`。既定以外は services ステージが非対応のため `--no-services` 併用が必須（無いと exit 2） |

- 未知のオプション（`-x` など `-` で始まる引数）や2つ目の位置引数は
  exit 2。root / `sudo` での実行は拒否する（exit 1）
- 環境変数 `HERMES_HOME` は使われない（導入先は引数か既定 `~/.hermes`。
  Hermes連携で引数と異なる値なら警告する）
- 新しく作るファイル・ディレクトリは所有者のみ読み書き可（`umask 077`。
  既存ファイルの権限は変えない。brew の導入物は brew 既定の権限）
- git worktree から実行すると警告する — services と plugin がその
  worktree を指すため、削除すると壊れる。main checkout から実行する

一部導入済みの環境ではステージ単位でスキップできる。導入のコマンドに次の指定を加える。
指定は次回に引き継がれないので、再実行するときも同じものを付ける:

| 指定 | 使う場面 |
|---|---|
| `--no-llm` | 自前の LLM サーバを使う（MCS は `127.0.0.1:8080` の OpenAI 互換エンドポイントを期待） |
| `--no-plugin` | プラグイン導入を自分で管理する（`interactive=off` のテキスト通知のみなら不要） |
| `--no-brew` | brew 管理外の依存を自前で用意済み（standalone の新規導入は固定URLが既定。Tailscale を使わないなら `--without-tailscale` も付ける） |
| `--no-services` | 今回のlaunchd/cron登録を省く。後で登録するときは本人に登録と起動の承認を得る |
| `--no-recovery` | 復旧 watchdog を導入しない |

フラグ無しでも検出ベースで skip する: `:8080` で OpenAI 互換
エンドポイントが応答し、`ai.mcs.llamaserver` の plist も無ければ
llama-server の導入・モデル DL をスキップし、導入済みの
`plugins.enabled`・launchd agent・hermes cron・`~/.hermes/hermes-agent`
checkout はそのまま残る。`:8080` を占有する自前サーバがある場合、
そのサーバが MCS の LLM として使われる（`check` は、`/slots` の枠数が
`SLOT_COUNT` より少なければエラー、`/v1/models` のモデル名が設定と
異なれば警告を出す）。`hermes` が既に PATH にあっても
ステージ 2 の venv（`~/.hermes/hermes-agent/venv`）は作る — services が
全ジョブをこのインタプリタで起動するため。

実導入の6ステージは、`install.sh`がhashを確認した`deployment/install/runtime.sh`の私有コピーから実行します。補助スクリプトを含む完全な配布版を使ってください。

`install.sh` が行うこと（6 ステージ）。**失敗したステージで install は
止まり**（非 0 終了・`エラー: 導入を中断しました。失敗した段階の原因を確認してください。<段階名>の段階で止まっていました。同じコマンドを再実行すると途中から再開します。`）、後続ステージは実行されない。初回導入で設定を
保存する前に止まると、`初回導入を中断しました` で始まる別の文になる。原因を直して再実行すると、
既存の状態を確認して必要な段階を進める。`導入は保留中です` と出た場合は再実行しない（§7-1）:

| # | 内容 | 再実行・失敗時 |
|---|---|---|
| 1 | brew パッケージ: `git` `python@3.14` `uv` `llama.cpp` `google-chrome`(cask)。固定URLを使う構成では `tailscale-app`(cask) も導入し、このとき Mac の管理者パスワードを求める。導入済みは skip | `brew` が無い・`brew install` 失敗で停止。Tailscale の導入に失敗した場合は、本人がターミナルで `brew install --cask tailscale-app` を実行してから再実行する |
| 2 | hermes-agent を pin 済み commit で `~/.hermes/hermes-agent` に clone・venv 構築。固定依存を使う場合はその導入・照合を行う。それ以外では、Hermesのcheckout内で `uv pip install --python "$VENV_PY" -e ".[messaging]"` を実行する。`~/.local/bin/hermes` shim を作成。既存 checkout は保持し、pin 不一致は警告のみ。MCS のものでない shim ファイルは上書きしない | `uv` が必要。中断した clone/checkout・Python の無い venv・失敗した依存導入は再実行時にやり直す。clone・venv・依存導入の失敗で停止 |
| 3 | `~/.hermes/plugins/mcs-discord-commands` をこのリポジトリの `hermes_plugin/` に symlink + `hermes plugins enable`（discord/slack 両対応の1プラグイン。導入済みなら skip） | 同名の非 symlink がある・enable 失敗で停止 |
| 4 | llama-server を `ai.mcs.llamaserver` LaunchAgent で常駐化（`127.0.0.1:8080`・`-np 3`）。対応済みQwen GGUFが `~/.hermes/models/` にあればそれを維持し、なければMacのメモリとチップに応じたQwen GGUFを固定版でDLする。hermes 管理の `ai.hermes.llamacpp` の plist があれば導入せず、未ロードで `:8080` も無応答なら bootstrap コマンドを警告で案内。plist 内容が変わった場合、サーバが応答中なら再読込せず適用コマンドを警告で案内（処理中の要求を切らない）、無応答なら再読込 | モデルは固定した Hugging Face の revision から DL し、`.part` から続きを再開（`curl -C -`）。DL 後は `install.sh` に記録した sha256 と照合（`MCS_MODEL_SHA256` による上書きは `MCS_ALLOW_MODEL_SHA_OVERRIDE=1` を併せて指定したときだけ有効で、警告を出す）し、不一致なら `.part` を消して停止。分割GGUFは全ファイルを照合する。`llama-server` 不在・DL 失敗・bootstrap 失敗で停止 |
| 5 | `~/.mcs/data{,/cmd,/cmd_int}` を作成し、`mcs_setup.py services` — 常駐サービスとHermes cronの定期8件（`backup.enabled=true`ならoffsiteを加え9件）の配置・登録（§6 参照） | services が問題を報告したら停止 |
| 6 | 復旧 watchdog `org.mcs.recovery` を独立系統で導入（`~/.mcs-recovery/mcs_recover.py`と補助4ファイルを同じ世代で配置。旧入口の`.prev`と対応する`runtime-<世代hash>`を一体で保持。復旧対象の checkout を `~/.mcs-recovery/repo_path` に記録。15分間隔で中断した update を復旧）。内容・記録が変わった時か未ロード時だけ再読込 | macOSでは `--recovery-python` 欄の手順で選んだPythonを配備前に検査します。必要な条件はPython 3.14以上とSQLiteのWAL-reset修正です。未修正の版や版が不明の場合は、別のPythonには切り替えず、復旧ツールとplistを配備する前に停止します。bootstrapの失敗時も停止します。 |

初回導入の途中では `~/.mcs/.install-claim.json`（書込み中は `.install-claim.json.tmp`）が残ることがあります。これは初回導入と既存導入を区別するための確保記録で、install.sh が再実行時に検査し、導入内の記録へ移し終わると削除します。手で消したり書き換えたりせず、原因を直して再実行してください。両ファイルはソースツリーへ入れない運用のため `.gitignore` に登録しています。

ステージ2の最後に、接続方法にかかわらず `~/.mcs/config.json` がなければ本人だけが読み書きできる設定ファイルを作成します。既存の設定は保持し、`--preflight` と `--dry-run` では作成しません。ファイルの作成だけでは初期設定は完了しません。

「ソフトの準備が完了しました」と6段階の結果が出たら、初期設定が必要か確認します。対話できる端末では、`1` で初期設定を始め、`2` で後回しにできます。`--no-services` を指定した場合は後で設定してください。

「次にすること」に従い、未完了の基本設定は `mcs setup`、専用Chromeでのログインは `mcs setup browser`、固定URLや職員の登録は `mcs setup accounts` で続けます。定期収集を登録して起動した後に `mcs setup postinstall` で初回の収集などを確認します。

対話を省く場合は[セットアップ実行手順書の「5-1. 設定ウィザード実行」](SETUP_AGENT.md#5-1-設定ウィザード実行)にある `init --yes` の例を参照してください。

### A-2. 通知先（Slack / Discord）側の準備

外部チャットで通知を受け取る場合は **Slack を推奨**します（カード操作がコンパクトで、導入も
`hermes slack` コマンド一発）。Discord・LINE WORKSは非推奨ですが、既存の接続は同じカード形式でそのまま使えます。

収集する値:

| 用途 | 値 | 入手先 |
|---|---|---|
| Slack | `SLACK_BOT_TOKEN`（`xoxb-`） | api.slack.com → Install App |
| Slack | `SLACK_APP_TOKEN`（`xapp-`） | 同上 → Socket Mode で `connections:write` 付き生成 |
| Slack | `team_id`（ワークスペースID） | Slack 管理画面や API |
| Slack | `application_id`（api_app_id） | api.slack.com → Basic Information |
| Slack | `channel_id` | チャンネル名 → チャンネル詳細 → 最下部の ID |
| Slack | member ID（許可ユーザー） | プロフィール → ⋮ → Copy member ID |
| Discord | `application_id` | Developer Portal → General Information |
| Discord | `guild_id`（サーバーID） | Discord 開発者モード → サーバー名右クリック |
| Discord | `channel_id`（カード投稿先） | 同上 → チャンネル右クリック |
| Discord | `DISCORD_BOT_TOKEN` | Developer Portal → Bot → Reset Token（**一度しか表示されない**） |
| Discord | 自分の user ID | 開発者モード → 自分の名前右クリック → Copy User ID |

アプリ・bot の作成手順は hermes-agent リポジトリのドキュメントを
**付録A（Discord）・付録B（Slack）に転記済み** — そちらをそのまま
使える。MCS 側で必要な権限は付録内の「MCS に必要な最小権限」を参照。

<a id="setup-wizard"></a>
### A-3. `mcs_setup.py init` — 設定ウィザード

```bash
~/.local/bin/mcs setup init
```

（`mcs setup` は導入済みの実行方式に合わせて正しいvenvを選ぶ。直接実行する場合の
インタプリタは standalone が `~/.mcs/venv/bin/python3`、Hermes連携が
`~/.hermes/hermes-agent/venv/bin/python`。`mcs_setup` の実行は Python ≥3.14 が必要で、
macOS 標準の `/usr/bin/python3` は3.9系で古い）

**設定の進め方を選ぶ**

- **1「必要な項目だけ設定する」** が初回の推奨です。MCSのログインと通常使う機能を確認します。参加メンバーの職種の取得はこのコースでは質問せず、現在の設定か版の既定値を使います。新規導入の既定は「まちそいだけで使う」です。外部チャットへの通知を選ぶと、送り先や操作できる範囲、スレッドや返信のまとめ方も設定できます。
- **2「すべての設定を一つずつ確認する（収集範囲や通知の表示を調整したい方）」** では、収集範囲や通知の表示なども調整できます。ロック画面に患者名や本文を出したくない場合は、カードを使う設定で `notify.preview_privacy` を確認してください。
- **3「必要な機能を選ぶ（複数選択可）」** では、14項目から1つ以上を選びます。`2,7` なら他職種一覧用の参加メンバーの取得と画像・PDFの文字読み取りを設定します。新しい通知先を作る場合は `4`「外部通知の送り先・接続・表示」も選んでください。まとめ配信の送り先を変更する場合は `4` と `5` を一緒に選びます。

質問票を使った場合は、本人がターミナルで案内されたコマンドを実行します。`mcs setup init --sections team,ocr` は `3` で `2,7` を選ぶ場合と同じです。参加メンバーの取得は未設定ならオンです。新規導入でオフを選んだ場合は、この例に `--set care_team_metadata=false` が加わり、取得の質問は繰り返しません。保存前の一覧で「参加メンバーの職種の取得」がオフであることを確かめ、初回ログイン前に保存して反映を確認してください。

新規導入の質問票では「医薬品辞書の導入」の既定が「オンにする（初期設定で確認）」です。同梱の医薬品マスターからこのMacで辞書を作り、投稿の薬剤名と照合します。質問票で回答しただけでは照合は始まりません。初期設定で本人が利用条件と採用方針を確認し、照合を承認して保存した場合だけ有効になります。オフを選ぶと辞書は作りません。更新時は未設定の場合も含めて現在の設定を維持します。

基本設定だけなら `--sections basic` を指定します。保存前に本人が内容を確認するため、`--yes` は併用できません。

`3` や `--sections` で選ぶのは質問の範囲です。選択だけで機能の利用や外部送信、課金は始まりません。ログインIDの初回設定では、基本設定とMCSのパスワードも尋ねます。設定済みのパスワードや、選ばなかった外部通知の接続、外部AIのキー、医薬品辞書、状態監視・遠隔支援（CSDC）の案内は変更しません。保存前には既存の通知先や外部送信の条件も表示します。

`1` と `2` ではログインや職員の登録まで続けて進めます。`3` では専用Chromeを開かず、固定URLや職員の登録も行いません。保存後、ログインだけなら `mcs setup browser`、固定URLと職員の登録も行う場合は `mcs setup accounts` を使います。

画面に表示する段階数は、保存前の質問だけを数えたものです。回答や利用条件に応じて質問の数が変わります。質問を省いた項目には、設定済みの値か、未設定ならその版の既定値を使います。任意機能の案内、辞書・接続の設定や診断は別の手順です。

| 場面 | 入力 |
| --- | --- |
| 通常の質問 | 番号や値を入力してEnter。空欄でEnterを押すと現在の設定を保ちます。未設定なら表示した初期値や推奨値を使います。 |
| 初めて入力するMCSログインID | 確認用の入力と一致しない場合は設定、辞書、認証情報を保存しません。IDを確認して `mcs setup` をやり直します。 |
| 項目の説明を読む | `?` |
| 1つ前の項目に戻る | `b`（戻れる項目がある場合） |
| 設定を中止する | `q` または Ctrl+C |
| 「保存前の確認」で続ける | 内容を確認し、保存するときだけ「はい」または `1`。**ここで空欄のままEnterを押すと中止します。** |

**保存する前に**

1. 実行方法を確認します。外部通知を使う場合は、患者情報を受け取る人、ボタンを押せる人、操作できる患者の範囲と通知プレビューを確かめます。
2. 機能ごとの設定と推奨値を読みます。
3. このMacでの処理、外部に送る情報、費用を確認します。
4. MCSに対する操作と、このMacに保存する設定・認証情報を確認します。

この確認で中止すれば、今回の設定、認証情報、辞書は保存しません。保存後に接続設定で中断した場合は、保存した内容を使って再開できます。

**保存・同期する内容**

機能を選んで設定する場合は、選択した機能と初回に必要な項目が対象です。辞書の照合、外部AIへの送信、CSDCの登録には、それぞれの確認や承認が必要です。

- `~/.mcs/config.json` の既存値を保持し、必要な設定を保存（0600）。ファイルがなければ作成
- Keychain `mcs-adapter` へ MCS パスワードを登録
- `~/.mcs/.env` に `MCS_PASSWORD`（Keychain ロック中のフォールバック）
  と `TYPESAFE_API_KEY`・`MCS_ANTHROPIC_API_KEY`・`MCS_OPENAI_API_KEY`（環境変数で渡した場合）を保存
- `notify.interactive=slack`/`discord` を選んだ場合、実行方式に合わせて接続設定を保存する:
  - Hermes連携では、プラグイン settings を serving profile の config.yaml へ
    （`hermes -p <profile> config set` 経由 — snapshot/inbox/
    allowlists/scope 一式。Slack は `slack_*` settings キーにマップされる）と、
    `SLACK_BOT_TOKEN`+`SLACK_APP_TOKEN`（Discord は `DISCORD_BOT_TOKEN`）を同 profile の `.env` へ書き込む
    （stdin 経由、argv には載せない。既設定済みのトークンは残る）
  - standaloneでは `init` で入力したトークン（または互換入力）を `~/.mcs/.env`（0600）へ保存したうえで
    `mcs_standalone init` が `~/.mcs/data/slack-credentials.json` または
    `~/.mcs/data/discord-credentials.json`（0600）の私有JSONへ取り込んで管理し、許可ユーザー・プロジェクトなどの範囲は
    `config.json` の `notify.slack` / `notify.discord` に保持する

<a id="noninteractive-first-login"></a>
**初回の登録で対話を省く場合**

新たにMCSのログインIDを決められるのは初回だけです。新規導入では `--yes` でも[薬局と台帳の登録](#薬局と台帳の初回登録)が始まります。登録後はテナント種別・事業所・共有MCSアカウントを変更できません。氏名やログインID、パスワード、トークンをチャットに書かないでください。

`--yes` は入力したIDを聞き直しません。次の例では、本人のターミナルでログインIDを2回、続けてパスワードを非表示で入力します。IDが一致しない場合や入力が空欄の場合は、保存に進みません。値をコマンドに直接書くと履歴に残ります。**丸括弧を含めて全体を実行**してください。入力した値は括弧内でのみ使います。

```bash
(
  set +x
  printf '薬局の共有MCSログインIDを入力してください\n'
  IFS= read -r -s MCS_SETUP_LOGIN_ID || exit 1
  printf '\n同じログインIDをもう一度入力してください\n'
  IFS= read -r -s MCS_SETUP_LOGIN_CHECK || exit 1
  if [ -z "$MCS_SETUP_LOGIN_ID" ] || [ "$MCS_SETUP_LOGIN_ID" != "$MCS_SETUP_LOGIN_CHECK" ]; then
    printf '\nログインIDが空欄か、一致しません。保存を中止しました。\n' >&2
    exit 1
  fi
  printf '\nMCSのパスワードを入力してください\n'
  IFS= read -r -s MCS_SETUP_PASSWORD || exit 1
  [ -n "$MCS_SETUP_PASSWORD" ] || exit 1
  printf '\n'
  export MCS_SETUP_PASSWORD
  ~/.local/bin/mcs setup init --yes --login-id "$MCS_SETUP_LOGIN_ID"
  result=$?
  unset MCS_SETUP_PASSWORD MCS_SETUP_LOGIN_ID MCS_SETUP_LOGIN_CHECK
  exit "$result"
)
```

外部通知を使わない新規導入では、通知先の指定は不要です。`--yes` では専用Chromeを開かず、固定URLの証明書発行や職員の登録も行いません。保存に成功したら、共有アカウントの確認は `~/.local/bin/mcs setup browser`、固定URLと職員の登録も行う場合は `~/.local/bin/mcs setup accounts` で続けます。

以下はMCS単独でSlackやDiscordの通知も設定する例です。**上の括弧内の `~/.local/bin/mcs setup init` で始まる1行だけ**を、選んだ通知先の例に置き換えてください。実際のチャンネルIDなどは本人の端末で指定します。トークンはあらかじめ同じ端末で非表示入力し、使用後は `unset` で変数を消します。

```bash
~/.local/bin/mcs setup init --yes \
    --login-id "$MCS_SETUP_LOGIN_ID" --notify-target "slack:<チャンネルID>" \
    --set 'notify.interactive="slack"' \
    --set 'notify.slack={"profile":"P","application_id":"A","team_id":"T","channel_id":"C","allowed_user_ids":["U"],"project_ids":[1],"project_ids_auto":false}'
```

`--set` の値は JSON（文字列は内側の引用符が必要）。Hermes連携では、上記の接続設定に加えて
`--plugin-profile <serving profile>`・`--plugin-user-ids <uid>`・`--plugin-project-ids <pid>`
を指定する。standaloneのDiscordでは、例えば次のように接続と許可範囲を1つのJSONへ入れる:

```bash
~/.local/bin/mcs setup init --yes \
    --login-id "$MCS_SETUP_LOGIN_ID" --notify-target "discord:<チャンネルID>" \
    --set 'notify.interactive="discord"' \
    --set 'notify.discord={"profile":"P","application_id":"A","guild_id":"G","channel_id":"C","allowed_user_ids":["U"],"project_ids":[1],"project_ids_auto":false}'
```

トークンは `DISCORD_BOT_TOKEN`。Hermes連携のDiscordでは `--plugin-chat-ids` も指定する。
standaloneでは必要に応じて `allowed_chat_ids` も `notify.discord` へ入れる（省略時はカード投稿先）。
基本設定の例は `init --help` の末尾にも表示されます。

Slack・Discordとも、指定profileの所有者を確認できる接続だけが配送workerを起動します。Discordは設定したapplication_idと実bot IDも照合します。更新後は使用中の全profileのgatewayを再起動し、指定profileの`worker_started`を確認してください。所有者不明・不一致・起動失敗はdoctorで区別し、gatewayのPIDが生存していることだけを配送成功の根拠にしません。

複数の通知経路を使う場合は、従来の `notify.<transport>` を `default` 経路として残し、追加経路を `notify.routes` の配列へ `{route_id,transport,profile,application_id,guild_id|team_id,channel_id}` で設定します。経路ごとの世代は `notify.route_epochs.<route_id>` に入れ、`default` は従来どおり `notify.route_epoch` だけを使います。同じ宛先を2経路へ重複設定できません（`default` を含め、送信方式とチャンネルIDが同じなら `profile` などが違っても同じ宛先です。Discord の `02` と `2` も同じチャンネルとして扱います）。追加・変更後は Hermes gateway、standalone、または LINE WORKS adapter を再起動します。旧版へ戻す場合は、新しい経路向けの未配送分を処理または破棄し、`notify.routes` を外して単一経路へ戻してから再起動してください。旧workerは新しい経路の宛先を解釈しないため、そのまま戻すと追加経路向けの本文・添付が残ります。

<a id="setup-config-recovery"></a>
**設定ファイルがない場合と壊れた場合**

- 登録済みのMacで `~/.mcs/config.json` がない場合は、`mcs setup` の対話画面で、登録時と同じMCSログインIDを入力します。実行方式や通知先も以前の設定と照らし合わせてください。
- ファイルが壊れている場合（JSONとして読めない、オブジェクトでないなど）、通常の `init` は保存せずに止まります（終了コード1）。管理担当者と内容を確認し、修正するか、元のファイルを退避して設定を作り直すか決めてください。

  退避して作り直す場合、**`mcs setup init --yes` だけでは復旧できません。** `--login-id` で同じ薬局の登録時のログインID、`--notify-target` で以前の通知先を指定します。外部通知を使っていなければ `--notify-target off` を指定してください。ほかの設定も既定値に戻るため、以前の実行方式や通知範囲を確かめてください。

  本人がターミナルで[ログインIDを2回入力する例](#noninteractive-first-login)を使い、括弧内の `mcs setup init` の行に `--notify-target` を追加します。実際の値を履歴に残したり、パスワードやトークンを引数やチャットに書いたりしないでください。[秘密情報の扱い](SETUP_AGENT.md#0-1-秘密情報プロトコル)に従います。

  本人所有で内容を確認できる1 MiB以下の通常ファイルまたはシンボリックリンクは、
  `config.json.corrupt-<日時>` へコピーする。通常ファイルの退避先は0600で、中身を保持する。
  シンボリックリンクはリンク自体をコピーし、リンク先は変更しない。
  開始時に1 MiB超、読取不能、FIFO、複数のハードリンクがある通常ファイルの場合は退避せず停止する。
  コピーや保存に失敗した場合は表示された案内に従って状態を確認する。親フォルダーのmodeで本人以外に書き込みが許可される場合も
  停止し、シンボリックリンクではmodeで本人以外のアクセスが許可される場合も停止する。
  これらは所有者とmodeの検査であり、ACLによるアクセスは別途確認する
- `init` は通知接続の設定後、Hermes連携で対話通知を使うときは gateway を同期し、
  standaloneでは独立connectorを初期化する。どちらでも `check` を自動実行する。
  設定書込み・同期・チェックの失敗は成功扱いにしない
- Hermes連携で外部通知を使わない場合と LINE WORKS を使う場合、`init` は gateway を起動しない。
  hermes cron の定期ジョブは gateway が動いている間だけ実行されるため、`hermes gateway install` と
  `hermes gateway start` を実行し、`hermes gateway status` に supervised が含まれることを確認する

設定キー全一覧は §4 を参照。個別キーは `--set KEY=JSON`（例: `--set self_posts=true`）、Jev 連携は `--semantic-mode`（`auto`/`off`/`shadow`/`assist`/`enforce`）で指定できる。

### A-4. サービスの再同期と再検証（更新・復旧時）

過去版からの更新（データ移行・install.sh再実行を含む）は、AIエージェントに
[更新実行手順書](UPGRADE_AGENT.md)を読ませて実行できます。

```bash
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py services
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py check
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py doctor
```

`services` は launchd・hermes cron・gateway を再同期し、`check` は必須条件を検証し（失敗は exit 1）、`doctor` は状況を調べます。`doctor` の結果を共有するときは `--share` を付けます。

- `services` — 取込監視2本、抽出ワーカー3本、ヘルス監視と、`sdc.enabled` を省略または `true` にしたときの `local.mcs-sdc` をlaunchdへ登録（既定は7件、`sdc.enabled=false` なら6件）。hermes cronの定期8件も登録（冪等・
  `--dry-run` で確認可。内容差分は reconcile）。`backup.enabled=true`の場合は
  offsite backupを追加してcron 9件になる。`notify.interactive`
  が `discord`/`slack` のとき `hermes gateway install` + `start` で
  gateway 常駐化も行う。全 wrapper・plist は
  `~/.hermes/hermes-agent/venv/bin/python` で起動するよう描画される
  ため、このインタプリタが無い（または Python ≥3.14 でない）場合は
  何も描画せず exit 1 で止まる（install.sh の再実行でステージ 2 が
  venv を作り直す）
- `check` — 次の順に検証し、エラーを優先度順に並べる:
  1. 定期ジョブの実行基盤: services 用インタプリタ
     （`~/.hermes/hermes-agent/venv/bin/python`）、`hermes` が launchd の
     最小 PATH（`~/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin`）でも解決
     できるか、復旧 watchdog `org.mcs.recovery`（導入有無・repo 版との
     差分・`~/.mcs-recovery/repo_path` がこの checkout か・ロード状態）、
     llama-server agent（`ai.hermes.llamacpp`/`ai.mcs.llamaserver`）の
     ロード状態
  2. config: 読める JSON か、必須キーの型、任意キーの範囲
  3. マシン: Keychain 存在と読取可否、Chrome バイナリ、ローカルLLM
     到達性とスロット数、`hermes send` の解決、gateway の supervised
     状態、semantic 有効時の TYPESAFE_API_KEY、LaunchAgent の配置と
     ロード状態、admission broker の経路表
  4. 配置 drift: `~/.hermes/scripts/` の wrapper が repo から描画した
     内容と一致するか

  出力は `注意:` / `問題:` 行の後、エラーがあれば
  `動作を妨げる問題がN件あります。次の順で修正してください:` に番号付きで要約（各項目に
  `対処:` 行）、最後に `設定確認: 正常／要修正 （問題N件、注意N件）`。
  上から順に直して再実行する
- `doctor` — 既定ではローカルの読取りだけで、configuration・
  interpreter・runtime・recovery_runtime などの範囲ごとに状態と
  error/warning の件数だけを表示する（パス・値・メッセージは出さない）。
  `check` は実行しない。`llm`・`services`・`credentials`・`data` は既定で
  `not_checked` で、`not_checked` は正常を意味しない。`--probe llm` /
  `--probe services` で明示した範囲だけ追加確認する。終了コードは
  いずれかの範囲が `blocked` のときだけ 1。drift・`hermes` の解決・
  Keychain・launchd agent のロード状態を含む blocker 一覧は `check` で確認する

### A-5. 動作確認

#### 初回の専用Chromeとセッション確認（両モード共通）

初回は、専用プロファイルの準備・本人のログイン・CDPの稼働・MCSセッションへの到達・収集を別々に確認します。ソフトの導入やCDPの応答だけでは、MCSへ接続済みとは扱いません。CDPも保存済みトークンもない状態では初期認証が`bootstrap_error`で止まるため、自動再ログインがChromeを準備することを前提にしません。

CDPは同じMacの別ユーザーからも到達できるため、他にログイン可能なアカウントがある、または確認できない環境では、以下のCDP起動・セッション確認へ進まず管理者に相談します。`manual_required:multi_user_host`が出た場合は停止を保持します。専用OSユーザーを追加しただけで解消したとせず、アカウントの削除や安全ゲートの解除で回避しません。

1. 本人の端末で次を実行します。導入時のMCS保存先にある`chrome-profile`を専用プロファイルとして、MCSのログイン画面を専用Chromeで開きます（普段のChromeプロファイルはコピーしません）。同じプロファイルのChromeがすでに動いていればそれを使い、重ねて起動しません。

   ```bash
   ~/.local/bin/mcs setup browser
   ```

2. 開いた専用Chromeで、本人がMCSへログインします。ID・パスワード・Cookie・トークンを端末やチャットへ入力・貼付けしません。コマンドはログイン欄を自動入力しません。
3. ログインできたらターミナルでEnterを押します。コマンドは既存のアダプターを使い、読取りだけでセッションを1回確認します。確認できたトークンは定期収集と同じ本人専用のキャッシュに保存し、トークンや患者情報は表示しません。まだ確認できなければ、ログインを済ませて再度Enterを押します（`q`で中止）。ログイン済みなのに確認できない場合は、少し待ってからもう一度Enterを押します。続く場合は、このMacからMCS（www.medical-care.net）へプロキシを通さずに接続できるかを管理担当者に確認してください。

   ログイン中のアカウントの表示名と施設を確かめます。初回に「このアカウントは薬局共有のMCSアカウントですか？」と尋ねられたら、この薬局の共有アカウントと確認できた場合だけ `y`、`はい`、`1` のいずれかを入力してください。本人ID（`mcs_account_user_id`）を保存します。個人や他の薬局のアカウント、または不明な場合はEnterだけを押し、登録を見送ります。

   **薬局を登録したMacでは、初回に専用Chromeでログインしただけでは収集は始まりません。** 本人IDを確認できない場合や登録と一致しない場合は、収集・既読化・スタンプの処理を止めます。`mcs setup browser` をもう一度実行し、薬局の共有アカウントで「ログインした状態を確認しました」と表示されるまで進めてください。
   従来の未登録環境ではプロフィールを取得できなくても、警告を出して収集を始めます。スタンプ送信や、まちそいの固定URL・職員登録（`mcs setup accounts` / `postinstall`）には共有アカウントの確認が必要です。
   `q` でログイン確認を中止しても、アカウントを確認済みのMacや従来の未登録環境では、定期収集（添付の取得と既読化を含む）が動くことがあります。
4. `停止:`と表示された場合は、続く`対処:`に従います。他にログインできるOSアカウントがあると`manual_required:multi_user_host`と同じ理由でChromeを開かずに止まります。標準の対話設定（`mcs setup`）では、MCSアカウントの確認後にまちそいの固定URLを設定し、テナント管理者の個人端末とパスキーを登録します。中断した場合は `mcs setup accounts` で続けます。固定URLを使わない場合は職員登録を省略します。

5. セッションを確認したら、承認した範囲の初回収集を確かめます。通知を追加した場合は到着も確認します。未実施・失敗なら、その段階を未確認として残します。standaloneは[独立モード](STANDALONE.md)のPythonを使います。

**初回の履歴と新着通知**　Hermes・standaloneともに、通常の導入では10分ごとに未読を確認します。複数のグループに未読があるときは、MCSの一覧で最後の投稿時刻が新しいグループから取得します。履歴を取り込んでいる間も、新着の通知は履歴の完了を待ちません。

各グループを初めて認識した時刻より前の投稿と、投稿時刻が分からないものは、履歴として保存します。過去の投稿にその時刻以降の返信が付いたときは、返信に通常の通知条件を適用します。収集後の配送状況や親スレッドの確認によって、到着までに時間がかかることがあります。[新しく認識した患者の履歴](USER_GUIDE.md#新しく認識した患者の履歴)

以下のPath Aの例は実データの取得・通知・既読化を伴うため、その範囲が承認済みの場合だけ進めます。

次のコマンドは、収集を手動で1回実行します。以後は cron が定期実行します。`PY` には `install.sh` が作った venv の Python を指定します（標準の `python3` 3.9 系は不可）。

```bash
PY=~/.hermes/hermes-agent/venv/bin/python
"$PY" mcs/ingest/run_check.py --json --download-files --mark-read
```

続けて状態を確認します。`health.json` は収集・抽出の状態、`mcs.log` は実行ログです。

```bash
"$PY" mcs/views/mcs_view.py status
"$PY" mcs/views/mcs_view.py signals
cat ~/.mcs/data/health.json
tail ~/.mcs/data/mcs.log
```

Discord を使う場合は、対象チャンネルで新着投稿があるとカードが投稿
され、コンパニオンスレッド `💬 患者名 — MM-DD` に本文＋添付が届く。

### A-6. 運用上の注意

- **macOSの常駐処理はユーザーログイン中だけ動く** — 停電・macOS更新・不意の再起動のあとは、導入したユーザーがログインするまで収集・通知・ローカルAI・復旧監視は再開しない。常時稼働させるMacでは、再起動後のログイン担当、スリープ停止、停電後の自動起動を管理担当者と決める。自動ログインはFileVaultと併用できず、物理アクセスと画面ロックの管理が必要
- **`hermes_plugin/` のコードを変更・更新したら `hermes gateway
  restart` が必須** — gateway は plugin を起動時に読み込む長寿命
  プロセス。再起動しないと新形式 spec を旧 worker が処理し、カード
  だけ届いてスレッド本文・添付が欠落する。
  リンクボタン（`MCSで開く`）や人名表示（`parts.mentions`）を含む
  カードは、旧 worker では配送されず保留される（再起動後に配送）
- **カードを操作できる人を増やす（Discord）** — 薬局スタッフ全員に
  ロールを付け、そのロール ID を `allowed_role_ids` に入れる:
  `~/.local/bin/mcs setup --plugin-role-ids <role id>[,<role id>]`
  （または `hermes -p <profile> config set
  plugins.entries.mcs-discord-commands.settings.allowed_role_ids
  '["<role id>"]'`）。guild ID（@everyone ロール）は指定できない。
  ロールを取得できないメンバーは許可されない（fail closed）。ユーザー単位なら `allowed_user_ids` に列挙する。
  いずれも設定後に `hermes gateway restart`。Slack は
  `slack_allowed_user_ids` に複数の member ID を列挙する
- Slack カードを使う場合は `notify.interactive="slack"` +
  `notify.slack` ブロック（`profile`・`application_id`・`team_id`・
  `channel_id`、**guild_id は不可**）。wizard/init の対応で
  プラグイン settings（`slack_adapter_enabled: true` +
  `slack_team_id`/`slack_application_id`/`slack_channel_id`/
  `slack_allowed_user_ids`/`slack_profile`/`project_ids`/
  `data_root`）と `SLACK_BOT_TOKEN`/`SLACK_APP_TOKEN` を serving
  profile に自動で書き込む — 既設定の値は保持される
- **Slack カードを送るのは `slack_profile` で指定した profile だけ** —
  複数 profile を1つの gateway で動かす場合、他の profile が同じ plugin
  settings を引き継いでいても、その Slack 接続はカード配送を始めない。
  見送った接続はイベントログ `hermes.plugin.mcs_slack` に
  `worker_disabled`（`reason=profile_mismatch`）を1行残す。カードが
  届かないときは、`slack_profile` が配送させたい bot の profile 名と
  一致しているかを先に確認する。plugin のコードを更新した後は上記の
  とおり `hermes gateway restart` で反映する
- **配送の失敗を手作業で再送しない** — `channel_not_found` だけを根拠に
  再送しない（接続した bot の profile 違いでも起きる）。成否不明
  （`unknown`）や再送上限（`resend_exhausted`）の配送も、保存データの
  書換えや強制再送で解除しない。原因を直したうえで、既存の確認・解除の
  手順だけを使う。対応する解除手順がないものは保留を維持し、未解決として
  報告する

### A-7. checkout の場所と移動

導入物は install.sh を実行した checkout の**絶対パス**を指す:
`~/.hermes/plugins/mcs-discord-commands` の symlink、services が描画する
wrapper・plist（`__REPO__`）、復旧ツールが復旧する checkout を記録した
`~/.mcs-recovery/repo_path`（1行のパス。無い場合 `mcs_recover.py` は
`~/.mcs` を復旧対象とみなす）。

- **checkout を移動・再 clone したら、新しい場所で `./install.sh` を
  再実行する**（ステージ 3・5・6 が新しいパスへ張り替える）。移動だけ
  では plugin・定期ジョブ・watchdog が旧パスを指したまま壊れる
- 旧 checkout がまだ存在する場合、install.sh は
  `この Mac は別フォルダ（<旧パス>）から導入されています。` で始まる案内を表示して停止する
  （preflight では 「既存の導入先は別のフォルダです」 の 要対処）。
  切り替える意図なら `./install.sh --force-repo`、そうでなければ旧 checkout
  側の `install.sh` を使う。旧パスが既に存在しなければ競合扱いにならない
- 記録のずれは `check` が
  `復旧監視の対象は<パス>です。` で始まる案内で、現在の導入先との違いを警告する

## 3. Path B — スタンドアローン（Hermesなし・全MCS機能）

収集・保存・検索・抽出に加え、Slack / Discord / LINE WORKSの通知、
対話カード、人承認操作、定期実行、監視、更新・復旧を独立して動かせます。
Hermesが導入済みでも`runtime_mode=standalone`を明示すれば独立モードを使えます。
未指定の既存設定は従来のHermesモードを維持します。

### B-1. 導入・設定

同じcheckoutのルートで実行します。macOSの共通前提条件は§1を参照してください。

[質問票](SETUP_QUESTIONNAIRE.md)で導入方法を決めた場合は、最後に表示された事前確認と導入のコマンドを1行ずつ使います。事前確認の実行には本人の承認が必要です。事前確認に成功し、本人が導入を承認したら、導入の行を実行してください。どちらの行にも `--defer-setup` が付き、インストーラーは今回だけ初期設定を後回しにします。回答は自動で保存されません。

質問票を使わず、標準構成で新規導入する場合の例です。

```bash
./install.sh --mode standalone --preflight
```

```bash
./install.sh --mode standalone
```

- 質問票を使った場合は、本人が初回ログイン前に `mcs setup init --sections` で始まる行を実行し、内容を確認して保存します。`--defer-setup` でソフトの準備を終え、初期設定のコマンドが手元にないときは `~/.local/bin/mcs setup survey install` を実行してください。保存済みの導入方法を引き継ぎ、初期設定だけを案内します。ソフトの再導入は不要です。
- 通常の新規導入で初期設定を始めるか聞かれたら、`1` で続けるか、`2` で後回しにします。後から始める場合は `~/.local/bin/mcs setup` を使います。[設定の進め方](#setup-wizard)で `1` を選ぶと、初回のログインまで続けて進めます。

設定を保存した後、ログインだけなら `~/.local/bin/mcs setup browser`、固定URLや管理者の登録も行う場合は `~/.local/bin/mcs setup accounts` で続けます。

`--no-services` で定期処理の登録を省いた場合は、本人が登録と起動を承認したときだけ `~/.local/bin/mcs setup services` を実行してください。定期処理を登録して起動したら、次のコマンドで設定と稼働状況を確認し、`mcs setup postinstall` で初回の収集を確認します。

```bash
PY="$HOME/.mcs/venv/bin/python3"
"$PY" mcs/ops/mcs_setup.py check --require-accounts
"$PY" -m mcs_standalone status
```

導入のコマンドは確認のコマンドと `&&` や `;` でつなげず、単独で実行してください。`install.sh` は初回導入のとき、設定を作る前に実行中のMCSの処理を調べます。つなげて実行したり、AIエージェントが複数の行を1回の実行にまとめたりすると、つなげたコマンドが実行中の処理として検出され、導入が `既存の MCS の処理または登録を検出しました` で止まります。

新規のMacには独立したPython環境、接続SDK、ローカルLLM、常駐処理、復旧用の監視処理を用意します。

固定URLの選択では「1」（推奨）を選ぶと、Tailscaleがない場合に限りHomebrewでインストールします。「2」で後回しにできます。対話なしで新規導入する場合の標準は「1」です。固定URLを使わないときは、事前確認と導入の両方に `--without-tailscale` を付けます。`--no-brew` で固定URLを使う場合は、先にTailscaleを用意してください。

HomebrewがTailscaleをインストールするときは、Macの管理者パスワードを求められます。AIエージェントなどターミナル以外から導入する場合は入力できないため、導入の前に本人がターミナルで `brew install --cask tailscale-app` を実行してください。

[初回登録](EASY_SETUP.md#アカウント初期設定の分岐)では、テナント管理者本人が証明書に記録される名前と権限を確認し、個人端末で職員認証を済ませます。`--yes` で基本設定を保存しても、固定URLの有効化や本人確認は行いません。外部通知を追加するときだけ、宛先や許可範囲、接続情報を設定します。
設定後の`check`はHermes未導入をエラー扱いせず、実際の必須条件を検証します。
`設定確認: 要修正`を想定内として無視しないでください。

### B-2. 接続・常駐・更新

[独立モードの接続・設定・移行手順](STANDALONE.md)を使用します。
SlackはBot/App token、DiscordはBot tokenをowner-onlyの専用ファイルへ保存します。
LINE WORKSの秘密情報は[LINE WORKS手順](LINEWORKS.md)に従い、HTTPS Callbackはカード・操作を使う場合だけ設定します。

独立hostが既存と同じ8定期ジョブ、cmd/cmd_int取込、抽出worker3本を所有します。昼間（JST 08〜20時）は背景2枠、夜間（20〜08時）は背景3枠を使い、新着が来れば次に空く枠を優先して割り当てます。
Hermes cron、手動crontab、旧抽出LaunchAgentを同時に登録しないでください。
既存モードからの切替では`services`が旧manifest所有のMCSジョブだけを停止します。
手動登録のジョブや別プロセスのLINE WORKSアダプターは、対象を確認して別途停止します。
共有Hermes gatewayや他用途のジョブは停止しません。

独立モードの更新後はhost自身が処理終了・ロック解放後に新コードで再起動します。
独立モード非対応の旧タグへは戻せません。必要なら先にHermesモードへ移行します。

## 4. config.json 設定リファレンス

`~/.mcs/config.json`（0600）に保存します。`init` の詳細コースでは、選んだ機能に応じた項目を順に確認できます。`--set KEY=JSON` で指定することもできます。新規にまちそいだけを使う場合、MCSのログインIDを入力すると、通知先には `off` が入ります。

| キー | 型 | 既定 | 説明 |
|---|---|---|---|
| `runtime_mode` | choice | 新規は `standalone` | `hermes` / `standalone`。既存の設定で省略されていればHermes連携を維持 |
| `mcs_login_id` | str | — （必須） | MCS のログインID |
| `notify_target` | str | 新規のローカル設定では `off` | 患者情報の送り先。カードも無効なら `off` で患者ごとの外部通知を停止。通知を送る場合は `discord:<チャンネルID>`・`slack:<チャンネルID>`・`lineworks:<トークルームID>` など |
| `notify.interactive` | choice | `off` | `discord`/`slack`/`lineworks` は対話カード。`off` でも送り先があれば文字で通知 |
| `notify.discord.profile` | str | — | 配送に使う hermes プロファイル（interactive=discord 時必須） |
| `notify.discord.application_id` | str | — | Discord アプリケーションID（同上） |
| `notify.discord.guild_id` | str | — | Discord サーバーID（同上） |
| `notify.discord.channel_id` | str | — | カードの投稿先チャンネルID（同上） |
| `notify.slack.profile/application_id/team_id/channel_id` | str | — | Slack 版の配送スコープ（interactive=slack 時必須。guild_id 不可） |
| `notify.lineworks` | object | — | 独自アダプターの Bot・ドメイン・部屋・許可ユーザー・プロジェクト範囲。[設定手順](LINEWORKS.md) |
| `notify.operator` | str | なし | 運用者の Discord ユーザーID |
| `notify.card_thread` | bool | `true`（ウィザードの初期値。設定ファイルで省略するとオフ） | Discordなどでカードに付くスレッドに本文や添付を送る。Slackの投稿カードは、オフでも元投稿のスレッドに本文・添付や返信カードを送る |
| `notify.reply_cards` | bool | `true`（版の既定に従う） | Discordで後から届いた返信を1件ずつ別のカードにする。`notify.card_thread=true` のときだけ働く。Slackは設定にかかわらず返信カード、LINE WORKSは対象外 |
| `notify.card_local_link` | bool | `false` | [まちそい](LOCAL_CHAT.md#スマホから使う常駐モード)をTailscaleで設定し、対象が1件に決まる場合に「まちそいで開く」を追加。直接接続のURLには `:8443` が付きます。URLには確認項目の識別子だけを加え、患者名・患者ID・部屋ID・投稿IDや登録コードは入れません。閲覧には端末の登録と対象患者への権限が必要です。 |
| `notify.card_thread_archive_min` | int | `10080` | スレッドのアーカイブ時間（分）。設定の保存のみで、まちそいはスレッドを自動でアーカイブしません。 |
| `notify.preview_privacy` | `full` / `initial` / `minimal` | `full` | 通知プレビュー、Discordのスレッド名、LINE WORKSの通知文、まとめ配信に出す情報を選択。患者ごとのカード本文は変わりません。[各設定で表示する内容](#preview-privacy)を確認してください。 |
| `notify.route_epoch` | int | `1` | 配送先を変えたとき +1 する番号 |
| `notify_bot_profile` | str | なし | 通知投稿に使う hermes プロファイル（`[a-z0-9_-]+`）。自動作成したMCSLOGだけは、現在の送り先・接続設定と一致する作成記録のprofileを使う。患者情報と既存の明示した運用先のprofileは変更しない |
| `notify_system_target` | str | なし | 稼働状況・エラー・復旧などの送り先。空欄だと通常の運用通知は送信されません。独立モードではSlack・Discord・LINE WORKSを指定でき、復旧用コピーはSlack・Discordのみです。`local`はHermes連携の送り先です。患者情報の本文・カード・まとめ配信にSlackを使う場合は、各送り先と分離を確認できる明示先が必要です。患者の通知が埋もれにくくなるため別の送り先を推奨し、未設定・同一先は `check` が案内する。[分離の条件](STANDALONE.md#患者情報と運用通知の送り先) |
| `notify_max_age_h` | num | なし | この時間より古い投稿は通知しない。設定時は期間内の新規取込みを既読でも通知（既読投稿は投稿時刻が必要） |
| `notify_all_replies` | bool | false | 新しく取得した返信を既読でも通知。通知期間（`notify_max_age_h`）は返信にも適用する。初回認識前の投稿、初回認識したグループで投稿時刻が不明のもの、履歴の一括取込みは対象外 |
| `hermes_bin` | str | 自動検出 | `hermes` コマンドのパス |
| `daily_digest.enabled` | bool | `false`（版の既定に従う） | [朝のまとめ通知](USER_GUIDE.md#朝の日次サマリーと期限の通知)をカードの送り先に送る。カードを使わない場合は `notify_target` に送る。両方がオフなら設定を保持し、配信しない。運用通知先には振り替えない |
| `daily_digest.hour_jst` | int(0-23) | `8` | 日次ダイジェストを送る時刻（JST。この時刻以降の最初の実行で1日1回） |
| `daily_digest.include_names` | bool | `false` | 朝のまとめ通知の一覧で project ID に患者名を添える |
| `daily_digest.homecare_notices` | bool | `false` | 在宅台帳の「台帳のお知らせ」の規則ごとの件数を日次ダイジェストに載せる（患者名・薬の名前は載せない）。範囲を絞った一覧（`施設:`・`患者:`・`個人宅` など・`職員:`）では出さない |
| `periodic_summary.enabled` | bool | `false`（版の既定に従う） | まとめ配信（前回のまとめ以降に届いた投稿の要約。患者名を含む）を使う |
| `periodic_summary.target` | str | なし | まとめ配信の専用の送り先（`slack:<チャンネルID>`・`discord:<チャンネルID>`・`lineworks:<トークルームID>`）。Slack は `slack:new` で非公開チャンネル `mcs-matome` を自動作成して、そのIDに置き換える。Discord・LINE WORKS はチャンネル「MCSまとめ配信」を作って指定する。未設定ならチャットへは送らず、記録だけ残す。患者ごとの通知先・運用通知先・カードのチャンネル（LINE WORKS のトークルームを含む）・`notify.routes` の経路と同じチャンネル（スレッド指定や書き方の違いを含む）は設定エラーになり、送信時も送らない |
| `periodic_summary.schedule` | list | 毎日 8:00〜20:00 に60分おき | まとめを出す時刻のルール。各ルールは `days`（`all`・`weekday`＝月〜金で `holidays` 以外・`holiday`＝土日と `holidays`、既定 `all`）と、`times`（例 `["07:30"]`）か `start`・`end`・`interval_min`（10〜720分）のどちらか。JST。書き方は [USER_GUIDE](USER_GUIDE.md) の「まとめ配信」 |
| `periodic_summary.holidays` | list | `[]` | 土日と同じ扱いにする日付（例 `["2027-01-01"]`）。祝日は自動では判定しない |
| `followup_items.retention_days` | int | 180 | 「今日」の確認項目で、対象が解消して閉じた項目を残す日数（1以上の整数）。過ぎた項目は次の派生処理で削除する。開いている項目は消さない |
| `self_posts` | bool | `false` | 自分の投稿も取り込んで通知（latest probe 経由） |
| `care_team_metadata` | bool | `true`（版の既定に従う） | 他職種一覧に使う参加メンバーの事業所と職種を取得。オフにするには `false` を指定します。再びオンにしても以前の名簿や電話の確認結果は引き継ぎません |
| `metadata_shadow` | bool | `false` | 監視対象のスタンプを保存のみ再取得。未読保持の実証と監視集合・予算の運用合意後に限り有効化する。shadowの反応値はカード・digest・CLIの反応表示に出さず、CLIでは取得状態・日時・理由のみ参照できる |
| `metadata_refresh_publish` | bool | `false` | `metadata_shadow`の再取得が成功した値をカード・digest・CLIの反応表示へ反映する。失敗時と保存済みのshadow値は反映しない。未読保持の実証と`mcs/views/metadata_report.py`での照合後に限り有効化する |
| `metadata_actors` | bool | `false` | `metadata_shadow=true`も必要。直近7日に動きのあったスレッドの全投稿（先頭・返信）について、スタンプを押した人の氏名・所属・職種を取得し、Slack・DiscordのスレッドとLINE WORKSの原文投稿に氏名・職種を表示する（アイコンは保存しない）。最後の観測状態は無期限に保持し、取消観測時刻を残す（再押下時は解除、全操作履歴は復元しない）（#22-D2・D3、2026-10-03）。shadowと同じtickの予算内で最大4件。氏名の保存・通知先の閲覧範囲と未読保持を確認して有効化する |
| `deep_history` | bool | `true` | 初回に全履歴を遡って保存 |
| `discover_archived` | bool | `false` | アーカイブ済み患者も収集対象にする |
| `trickle_pages` | int(1-40) | `3` | 1回の実行で履歴を遡るページ数 |
| `job_budget_seconds` | num(>0) | 未設定 | 内部処理の秒数（10億以下）を保存するだけです。収集の制限時間は変わりません。意味解析の1ジョブの制限時間は `semantic.job_budget_seconds` で設定します。 |
| `signals.notify` | bool | `false`（版の既定に従う） | アラートを通知に出す |
| `signals.digest` | bool | `true`（キー未設定時。ウィザード既定は `false`） | 複数候補をダイジェストにまとめる |
| `signals.digest_interval_h` | num | 既定 | ダイジェスト間隔・時間 |
| `signals.self_reaction_response` | bool | `false`（版の既定に従う） | 依頼投稿そのものに本人の承知・完了スタンプが観測されたら、薬剤師宛依頼の未応答候補から外す。見ました・他者のスタンプ・未取得は数えない。切替え時に既存候補のresolve・再openが起き得る（#22-D5） |
| `stamps.enabled` | bool | `true`（版の既定に従う） | まちそいと通知カードからのスタンプ送信をまとめて切り替える。送信にはMCSアカウント（`mcs_account_user_id`）と操作する人の登録（`stamps.operators`）が必要。ウィザードはカード通知と操作者を設定した場合に質問する。通知カードを使わない場合も、書き込み可能なまちそいに職員の操作者（`homecare:<職員ID>`）を登録すると質問が出る。MCSアカウントが未設定の間はオフか既定のままを選べる。[スタンプの仕様](../specs/stamp-management.md) |
| `attachment_ocr.enabled` | bool | `false`（未設定は `false` と同じ） | 添付の画像・PDFの文字をこのMacで読み取る。`attachment_ocr.executable`（絶対パス）が必要で、ウィザードはオンにしたときに質問する。[添付の文字起こし](ATTACHMENT_OCR.md) |
| `extract.patient_context.enabled` / `publication` | bool | `true` / `true`（版の既定に従う） | 患者コンテキストの作成 / 作成結果の限定閲覧。以前の名前 `extract.patient_context_nightly` だけがある設定では、ウィザードもその名前のまま読み書きする |
| `extract.patient_state_context` | bool | `false`（版の既定に従う） | 同じ患者の以前の報告を新着の抽出の参考に渡す（効果は確認中） |
| `extract.fewshot_select` | bool | `false` | 投稿の抽出に添える合成の例を、ルール抽出の候補に合うものだけに絞る（効果は確認中）。選んだ例は抽出の参考情報と一緒に保存し、結果の識別に含める。有効時は抽出の結果が変わり得る。真偽値以外は設定の誤りになる |
| `extract.thin_cue_coverage` | bool | `false` | 抽出結果が薄いかを、本文300字以上で項目2件未満という基準に加えて、本文にある手掛かりの種類（バイタル・検査値・薬剤・今後の日付・依頼）ごとに対応する項目があるかでも判定する。足りない種類があれば、既存の1回だけの問い直しを行う（効果は確認中） |
| `drug_info_watch` | bool | `true`（版の既定に従う） | 公開されている薬情報の定期的な更新確認。`false` で止める。真偽値以外は設定の誤りになる |
| `auto_recovery.enabled` | bool | `true`（版の既定に従う） | 止まった常駐処理の再起動と通知の修復を、安全を確認できた場合に限り自動で行う |
| `signals.self_organizations` | list[str] | 自動検出 | 自施設名（MCS プロフィールから自動検出を上書き） |
| `signals.self_professions` | list[str] | 自動検出 | 自職種（同上） |
| `signals.request_targets` | list[str] | なし | 依頼先として数える宛名 |
| `signals.med_exclude_names` | list[str] | なし | 薬剤判定から除外する語 |
| `urgency_escalation.mode` | choice | `off` | LLMが緊急度を「高」と判定した投稿と自事業所宛ての依頼から、再確認の候補（E1/E2）を選びます。`shadow` は監査用に記録するだけで通知しません。`on` には `notify.interactive` でのカード通知の設定が必要です。`slack` または `discord` では `notify.card_thread` を `true` にしてください。再確認の通知は元のカードのスレッドに届きます。`lineworks` ではトークルームに届きます。まちそいで再通知を受けるのは、その投稿の通知をまだ開いていない職員です。確認者と通知先を決め、運用に合意してから有効にしてください。 |
| `urgency_escalation.room_cooldown_min` | num(>0) | — （mode が off 以外では必須） | 同じ部屋への再確認通知の冷却時間・分。未指定・不正値では機能が無効のままとなり、`check` がエラーを出す |
| `urgency_escalation.after_min` / `repeat_min` / `request_after_min` | num(>0) | `30` / `60` / `240` | 最初の再確認までの共通の待ち時間 / 再通知を繰り返す間隔 / 自事業所宛ての緊急でない依頼の待ち時間（いずれも分）。まちそいでは共通と依頼用の待ち時間がともに過ぎてから依頼を再確認します。通知カードでは配送後に判定が付くと、依頼用の待ち時間が過ぎていれば、共通の待ち時間を待たずに知らせる場合があります。 |
| `urgency_escalation.max_repeats` / `max_per_day` | int(>=0) | `2` / `10` | 1投稿あたりの再通知回数 / 1日の上限 |
| `urgency_escalation.source` | choice | `llm` | 判定元。`llm`のみ対応 |
| `vital_urgency.mode` | choice | `off` | `off` ではバイタル値で緊急度を判定しません。`flag` は基準に該当した値を確認用に記録・表示するだけです。`high` は同じ記録を残し、緊急度が「高」でなければ「高」に引き上げて根拠を `urgency_evidence` に保存します。バイタル欄には測定対象や時点が残りません。前後の文から、本人以外の測定、条件付きの話、過去の報告、測定できなかった場合を除外しますが、すべてを正しく区別できるとは限りません。有効化と閾値の設定には臨床責任者の承認が必要です。 |
| `vital_urgency.thresholds` | object | SpO2≤90 / SBP≤90 / SBP≥180 / BS≤70 | 閾値の上書き（`spo2_lte` / `sbp_lte` / `sbp_gte` / `bs_lte`） |
| `local_llm.url` | str | `http://127.0.0.1:8080/v1/chat/completions` | ローカルLLMのエンドポイント（loopback http のみ — それ以外は `check` が拒否。別ポートの自前サーバを指せる） |
| `local_llm.model` | str | `Qwen3.5-9B`（install.sh の新規導入では選択値を保存） | モデル名（OpenAI 互換 API の `model` フィールド） |
| `semantic.mode` | choice | `assist` | `off` で意味解析を停止。明示した停止は更新後も維持します。ほかのモードでは `semantic.judge` で判定先を選びます。`shadow` は記録のみ、`assist` は既存の支援、`enforce` は評価・承認を満たした判定への使用です。 |
| `semantic.judge` | choice | `semantic.mode` を省略し、Jevキーがなければ `local`。それ以外は `jev` | 明示した判定先を優先します。`jev` はTypeSafeの外部Jev APIを使い、キーと送信承認が必要です。`jev` の場合、未処理分の意味解析と要約は、それぞれの送信設定・承認・予算の範囲でAnthropicまたはOpenAIにも送信できます。`local` は同じ形式の設問と回答をこのMacで検証し、判定を `local-jev/<モデル>` と記録します。意味解析の未処理分とその要約をAnthropic・OpenAIへ新たに送りません。実モデルでの同等性は未確認です。 |
| `semantic.project_ids` | list[int] / null | mode省略で対象も省略なら全対象 | 対象プロジェクトID。手動でmodeを有効にする場合は明示必須。`null`=全対象、`[]`=対象なし |
| `semantic.extract_qc` | choice | `off` | `annotate`=抽出結果への Jev 形式の監査注記 |
| `semantic.daily_request_budget` | int | mode省略は10000、明示modeは0 | 外部Jev APIへの日本時間の1日あたりHTTP要求数。再試行も加算。0は停止、10000超でも実効上限10000。`semantic.judge=local` のローカル推論には適用しない |
| `semantic.job_budget_seconds` | num | `45` | 意味解析の1ジョブの時間予算・秒（5〜1260）。バックログでは1220以上で、通信後に実行ロックを取り直す余裕540秒を全量確保 |
| `semantic.reprocess_daily_job_limit` | int | 1000 | 過去投稿の再処理が日本時間の1日に再採用する投稿の上限（0〜10000）。再採用の理由がある投稿1件を1と数える。新着投稿と1件の明示的な再実行は対象外。上限後は翌日0時（日本時間）まで待ち、同じ位置から再開。0は上限なし |
| `semantic.reprocess_patient_daily_limit` | int | 50 | 同じ再処理が日本時間の1日に1患者で再採用する投稿の上限（0〜1000）。超えた投稿は飛ばしたことにせず、翌日にその投稿から再開。0は上限なし |
| `update.mode` | choice | `notify`（版の既定に従う） | `off`/`notify` — 新しい版の通知。`notify` では毎朝 GitHub へ接続して公開済みの版を確かめる。確認を止めるには `off` と明記する。適用には人の承認が要る。以前の `auto` は `notify` と同じ動きになる |
| `update.auto_delay_h` | num | — | 現在は使わない（以前の `auto` の適用遅延。値が残っていても動作に影響しない） |
| `update.developers` | 登録一覧 | なし | 画面とチャットから更新・ロールバック・DB復元を承認できる人。Macの端末の `mcs update developers` だけで変更する |
| `update.include_prerelease` | bool | `false` | プレリリースを更新対象に含める |
| `health.max_missed_runs` | int | `2` | 欠測許容回数。10分間隔の予定実行と完了猶予から判定 |
| `health.attachment_ocr_retained_warn_days` | int | `30` | OCRの結果が無いまま残る添付の原本について、警告を出すまでの日数（1〜3650）。範囲外の値は設定の確認でエラーと表示し、実行時は既定値。警告に出すのは件数と最も古い原本の経過日数だけで、原本は自動で削除しない |
| `health.heartbeat_url` | str / null | `null` | 任意の外部死活監視URL。未指定または `null` では何も送らない。通常は `https`（loopback のみ `http`）。未読収集の snapshot を取れた tick で本文なし GET を1回送る。患者情報・件数・hostnameは送らない。URL は秘密として扱い、`mcs settings` では値を設定できない |

再確認の待ち時間をいつから数えるかは、通知の種類によって異なります。

- **まちそいの緊急通知**は、その投稿を緊急通知として最初に同期した時刻が基準です。同期記録がない場合は、一覧に残る未読の緊急通知のうち最も早い時刻を使います。
- **まちそいの緊急でない依頼**はMCSの投稿時刻から数えます。投稿時刻が分からない場合は元の通知を同期した時刻を使います。再通知で元の通知が一覧から隠れても、数え直しません。
- **通知カード**は緊急の投稿も依頼も初回の配送確認時刻が基準です。

自事業所宛ての緊急でない依頼は、それぞれの時刻から48時間以内に限り、新しい投稿から再通知の対象かどうかを判定します。再通知（`urgency_escalation`）は確認の記録を書き換えないため、「今日を締める」の未確認件数と二重には数えません。夜間だけ待たせる特別な時刻帯は設けていません。夜勤・当番のある運用では夜間の依頼も同じ待ち時間で確認の記録を促し、昼間だけの運用は機能自体を有効化しないか、待ち時間を事業所の運用に合わせて設定してください。

死活監視を使う場合は、施設が契約・運用を決めた監視サービスで ping 用 URL と警報の受取人を発行し、`config.json` の `health.heartbeat_url` を所有者だけが読める権限のまま直接編集します。URL には患者名・施設名・件数・hostname を入れず、サービスが発行した不透明な合図用 URL を使ってください。path/query が合図用の秘密を含むことがあるため、コマンド引数・チャット・Issue・ログへ貼らないでください。保存後に `mcs setup check` で設定を検査します。この設定は監視サービスへの合図だけで、警報を誰へどう送るかはサービス側の設定です。既定では送信しません。

<a id="preview-privacy"></a>
### 通知プレビューで表示する情報を選ぶ

ロック画面に出る内容は端末の設定にもよります。各職員の端末でも、[通知プレビューの表示設定](USER_GUIDE.md#画面イメージ)を確認してください。患者ごとのカードを開いたときの本文と閲覧権限は、以下の設定では変わりません。

| 設定 | 新着の通知プレビュー | まとめ配信 |
| --- | --- | --- |
| `full`（既定） | 患者名、発信者、所属、要約や原文の一部など | 対象の氏名、場所、要約など |
| `initial` | 患者名は空白で区切った各部分の先頭だけを残し、発信者名を省きます。所属や本文は表示され、要約や原文中の氏名も残ります。 | 患者名を同じ方法で伏せ、居室番号を省きます。施設グループの名称、施設・ユニット、要約などは残ります。 |
| `minimal` | 患者名と本文を省きます。通知の種類に応じて、緊急度、依頼の有無、確認候補の件数などを表示します。 | 氏名、施設の情報、要約を省きます。 |

LINE WORKSの通知文とDiscordのスレッド名にも設定が反映されます。Discordで `minimal` を選んでも、スレッドの区別にプロジェクト番号と日付（分かる場合）を使います。

導入後は `mcs settings list` で現在値を調べられます。たとえば `mcs settings plan --preview-privacy minimal` で、保存せずに変更案を確認できます。実際に変更するときは[設定変更の手順](SETTINGS.md)と `mcs settings apply --help` を読んでください。変更案に表示された `expected_config_hash` を `--expected-config-hash` に渡すと、途中で設定が変わった場合に気づけます。人が内容を確認し、`--confirm-human` と `--reason` を指定します。

## 5. 秘密情報の配置

| 場所 | 内容 | 備考 |
|---|---|---|
| Keychain `mcs-adapter` | MCS パスワード | `auto_login` がフォーム投入時に読む |
| `~/.mcs/config.json` | `health.heartbeat_url`（任意。監視URLの path/query が合図用の秘密を含み得る） | 権限を保って直接編集。ログ・チャット・Issueへ貼らない |
| `~/.mcs/.env` (0600) | `MCS_PASSWORD`（Keychain ロック中のフォールバック）・`TYPESAFE_API_KEY`・`MCS_ANTHROPIC_API_KEY`・`MCS_OPENAI_API_KEY`。`runtime_mode=standalone` の互換トークン入力。`init`は私有JSONへ取り込み、run/sendはJSONを優先する | 平文 — FileVault/物理セキュリティ前提 |
| `~/.mcs/data/{slack,discord}-credentials.json` (0600) | 独立Slack/DiscordのBot/App token。`mcs_standalone init`が非表示入力または既存の私有 `.env`から登録 | run/sendが優先して検証。秘密値の環境自動取得なし |
| hermes profile `.env`（Path A のみ） | `DISCORD_BOT_TOKEN` / `SLACK_BOT_TOKEN`+`SLACK_APP_TOKEN` | `init` または `hermes config set --stdin` で書込み（argv に載せない） |

## 6. スケジュール構成（Path A 導入後）

Hermes cronは定期8件を実行します。`backup.enabled=true` の場合は外部バックアップを加えた9件です。launchdでは `local.mcs-cmd`・`local.mcs-int` が取込み、`ai.mcs.extract-drainer`・`ai.mcs.extract-drainer-2`・`ai.mcs.extract-drainer-night` が抽出、`local.mcs-health` がヘルス監視を担当します。`sdc.enabled` は省略すると有効なので、`sdc.enabled=false` でなければ `local.mcs-sdc` も登録し、既定は7件です（`false` なら6件）。復旧監視 `org.mcs.recovery` とLLMサーバーは導入時の選択に応じて別に登録します。

ジョブ・スケジュール・実行スクリプトの一覧表は
[deployment/launchagents/README.md](../../deployment/launchagents/README.md)
に一本化している。正本は `mcs/core/scheduled_jobs.py` の `CRON_JOBS`
（hermes cron）と `mcs/ops/services/service_contract.py` の `desired_agent_labels`（launchd）で、`services` はこれを
登録する。MCSサーバーの負荷対策として、未読収集は24時間を通じて10分間隔で実行する。
`mcs_check.sh` に夜間の間引きはない。
既存環境では更新後に `mcs setup services` で取得ジョブを再設定する。
`health.tick_interval_s` を300秒と明示している場合は、
`mcs setup init --yes --set health.tick_interval_s=600` で600秒へ変更する。
未指定時の既定は600秒。ローカルのヘルス監視自体は5分間隔を維持する。

## 7. トラブルシューティング

まず `./install.sh --preflight`（導入前・導入途中）または
`~/.local/bin/mcs setup check`
（導入後）を実行し、出力されたメッセージを下の表で引く。どちらも
直し方を `対処:` 行に出すので、基本はそれを上から順に実行して再実行する。
1.0.12以前の導入で`mcs`が無い場合は、導入方式に対応するvenvのPythonで
`mcs/ops/mcs_setup.py check`を実行する（1.0.0・1.0.1では`mcs/mcs_setup.py`）。
更新後は`~/.local/bin/mcs`へ移行する。

### 7-1. `install.sh --preflight` / `install.sh` のメッセージ

| 表示内容の要旨（パス・版番号などは環境によって異なります） | 原因 | 対処 |
|---|---|---|
| 管理者 root で実行されています | `sudo` や root で実行した | 普段のユーザーで `sudo` なしに再実行 |
| `macOS <版> は古すぎます` | macOS 13 未満 | macOS をアップデート |
| `Xcode Command Line Tools が未導入です`／`git が未導入です` | 開発ツール未導入 | `xcode-select --install` |
| Homebrew が未導入です | Homebrew 未導入、または導入済みの Homebrew が PATH に反映されていない | `対処:` 行の Homebrew 公式インストールコマンドを実行（brew を使わないなら `--no-brew`）。導入済みなのに同じ表示が出る場合は、ターミナルで `eval "$(/opt/homebrew/bin/brew shellenv)"` を実行してから再実行する。AIエージェントのように、コマンドごとに環境が元へ戻る実行方法では、事前確認と導入のそれぞれを `PATH="/opt/homebrew/bin:$PATH" ./install.sh …` の形で実行する（Intel の Mac では `/usr/local/bin`） |
| 実行できる Python 3.14 が見つかりません | `--no-brew` 等で brew が Python を入れられない | `brew install python@3.14`（brew があれば stage 1 が入れるので 要対処 にならない） |
| `ディスク: <パス> の空きは N GB です（必要容量は約 N GB、モデルは…）` | 空き容量不足（必要容量は選択されたモデルで変わる） | 空きを作って再実行 |
| `通信: <接続先> に接続できません` | clone・モデル DL に必要な通信ができない | ネットワーク・プロキシを確認し、表示された `対処:` 行のコマンドで再確認する。モデル配信元（Hugging Face）は別のホスト（`*.hf.co` など）へ転送するため、`対処:` 行が転送先を示したときはそのホストへの接続も許可する（`curl -sS -m 10 -o /dev/null -w '%{http_code}\n' https://<転送先ホスト>/` で 000 以外の数字が出れば接続できています）。`-L` なしの `curl -sSf <URL>` は最初の転送を受け取った時点で成功するので、転送先の確認にはなりません |
| `ポート8080が AI サーバー以外の処理に使用されています` | 別のプロセスが :8080 を使用 | `lsof -nP -iTCP:8080 -sTCP:LISTEN` で特定して停止、または自前 LLM なら `--no-llm` |
| 既存の導入先は別のフォルダです | 別の checkout から導入済み | 旧 checkout の `install.sh` を使うか、切り替えるなら `./install.sh --force-repo`（§A-7） |
| `常駐サービスは独自の HERMES_HOME（<パス>）に対応していません` | `~/.hermes` 以外を引数に指定 | 既定の `~/.hermes` を使うか `--no-services` を付ける |
| `<パス> は存在しますが Git で取得したフォルダではありません`／`<パス> の現在の版（HEAD）を読み取れません` | hermes-agent ディレクトリが壊れている | `対処:` 行の `mv ... .bak` で退避して再実行（stage 2 が clone し直す） |
| `Hermes は <現在の版> です。検証済み固定版 <指定版> と異なります（現状を保持します）` | 既存 checkout が検証済み commit と違う（保持される） | 実行環境が Python 3.14 で動いているか、その Hermes が Python 3.14 に対応していれば、そのまま続行できる。段階2が `Python 3.14 対応を宣言していません` で止まった場合、その Hermes を使っていなければ `hermes-agent` フォルダーを別の場所へ移して再実行する（固定版を取得し直す）。使っている場合は移さず、Hermes を Python 3.14 対応の版へ更新するか、`--mode standalone` で導入する。版を変える場合はリリースの更新手順（更新ツール）を使う。手作業で checkout すると依存関係が更新されない |
| `Git の作業用フォルダ（<パス>）から実行しています` | worktree から実行している | main checkout から実行する。AIエージェントが一時的な作業フォルダに取得した場合は、`python3 scripts/install_local.py` で恒久的な置き場所へ導入する（[手順](LOCAL_AGENT_INSTALL.md)） |
| Google Chrome が未導入です | Chrome 未導入（brew があれば stage 1 が入れる） | `brew install --cask google-chrome` |
| `Tailscale は未導入です。段階1で導入します` の下に `対処:` 行が出る | 固定URLを使う構成で Tailscale が未導入のまま、ターミナル以外（AIエージェントなど）から実行している。導入時に求められる Mac の管理者パスワードを入力できない | 導入の前に、本人がターミナルで `brew install --cask tailscale-app` を実行する。固定URLを使わないなら `--without-tailscale` を付ける |
| `Tailscaleをインストールできませんでした` | stage 1 で Tailscale の導入に失敗した（管理者パスワードを入力できない実行方法、または Homebrew の失敗） | 上に出た Homebrew のエラーを確認する。本人がターミナルで `brew install --cask tailscale-app` を実行してから、同じコマンドを再実行する。固定URLを後回しにするなら `--without-tailscale` を付ける |
| `この Mac に他のログインユーザー（N 件）があります`（注意） | 複数のユーザーがログインできる Mac では、専用 Chrome の自動起動が安全保護（`manual_required:multi_user_host`）で止まる | ソフトの準備までは進むが、MCS へのログインと収集を始められない。専用の Mac として使えるかを施設の管理担当者に相談する。ユーザーの削除や安全確認の解除で回避しない |
| `未対応のオプションです` | 存在しないオプション | `./install.sh --help` で確認 |
| `<フォルダー名> の所有者または書き込み権限を確認できません` | フォルダーの所有者が本人でない、本人以外も書き込める、または権限を確認できないため、設定の変更前に停止した | 表示された場所を `ls -ld` で確認する。標準の場所はホームが `~`、設定が `~/.mcs`、データが `~/.mcs/data`。設定先がシンボリックリンクなら、リンク先の親フォルダーでも止まることがある。リンク、共有フォルダー、施設管理のMac、所有者が本人でない場合は権限を変えず管理者に確認する。個人で管理・所有する通常のフォルダーで、グループかその他のユーザーに書き込み権限があるだけなら、そのフォルダーだけに `chmod go-w` を適用し、同じ引数でやり直す |
| `既存の MCS の処理または登録を検出しました` | 初回導入で、以前の導入の常駐設定、Hermes の定期ジョブ、実行中の MCS の処理のどれかが見つかった。導入のコマンドと同じ行に MCS のコマンド（`mcs_standalone`・`mcs/ops/` を含むものなど）をつなげた場合も、そのコマンドが検出される | 設定は作成されていない。表示された場所（`~/Library/LaunchAgents` の `ai.mcs.*`・`local.mcs-*`・`org.mcs.recovery`、`launchctl list`、`hermes cron list --all`、`ps`）を確認して競合を解消し、同じ引数で再実行する。導入のコマンドは単独で実行する |
| `既存の処理や登録との競合の有無を確認できません`／`既存の Hermes 実行環境を確認できないため、処理や登録との競合の有無を確認できません` | 実行中の処理や常駐サービスの一覧を取得できない。MCS単独の導入で Hermes のフォルダー（既定は `~/.hermes`）が残り、その定期ジョブを確認できない場合（`hermes` コマンドが見つからない・応答しない・`profiles` フォルダーにプロファイルがある）にも起きる。2つ目の表示は、Hermes 連携の導入で、既存の Hermes 実行環境を実行できない場合に出る | 設定は作成されていない。表示された説明に従って原因を解消し、同じ引数で再実行する。Hermes を使っていなければ、そのフォルダー（2つ目の表示では、表示された `hermes-agent` フォルダー）を別の場所へ移す |
| 導入を中断しました。失敗した段階の原因を確認してください。<段階名>の段階で止まっていました。同じコマンドを再実行すると途中から再開します | 表示された段階で停止した | 直前の `エラー:` 行（無ければ、その前に出た Homebrew・uv などのエラー）に従って直し、同じフラグで `./install.sh` を再実行（完了分は skip） |
| 初回導入を中断しました。設定はまだ保存していません。表示された原因を解消し、同じコマンドを再実行すると初回導入を再開します | 初回導入が、設定を保存する前に停止した | 直前の `エラー:` 行（無ければ、その前に出た Homebrew・uv などのエラー）に従って直し、同じフラグで `./install.sh` を再実行する。`~/.mcs` の中の記録は消さない |
| `導入は保留中です。設定と記録を保持し、担当者に確認してください`／`初回導入が中断された記録があります。設定と記録を保持し、担当者に確認してください` | 初回導入が設定の作成中に打ち切られた形跡などがあり、既存のデータを守るために止まっている | 同じコマンドを繰り返しても同じ所で止まる。`~/.mcs` の設定や記録を削除・編集せず、表示されたエラーの全文を添えて担当者に確認する |
| `ローカルAIの切替フォルダー の所有者または書き込み権限を確認できません` | モデルの切替に使うフォルダー `~/.mcs-llm-switch` がリンクになっているか、所有者が本人でない、または本人以外も書き込める。モデルの切替を使ったことがない Mac には、このフォルダーはない | 中の復旧の記録を消さずに、`ls -ld ~/.mcs-llm-switch` で所有者と権限を確認する。所有者が本人で、グループかその他のユーザーに書き込み（`w`）が付いているだけなら、`chmod go-w ~/.mcs-llm-switch` で外して再実行する。リンクの場合と所有者が本人でない場合は変更せず、管理者に確認する |
| `/v1/models のモデル一覧を確認できません` | stage 4 でローカルAIの起動を、待ち時間内に確認できなかった | 表示されたログ（`~/.mcs/data/mcs.log`）で原因を確認する。引数やモデルの形式に対応していない旨のエラーが出ていれば、`brew upgrade llama.cpp` を実行してから再実行する。モデルの読み込みが間に合わないだけなら、表示のとおり `MCS_INSTALL_LLM_WAIT_SECONDS` で待つ秒数を指定して再実行する |
| `モデル取得に失敗しました` | モデル DL が途中で失敗 | 通信を確認し、導入時と同じ引数で `./install.sh` を再実行（`.part` から再開） |
| `モデルの整合性が確認できません（SHA256: <検証値>）` | DL 結果が `install.sh` 記録の sha256（`MCS_ALLOW_MODEL_SHA_OVERRIDE=1` 指定時は `MCS_MODEL_SHA256`）と不一致 | 通信経路を確認し、上書きしている場合は値を確認して再実行（`.part` は削除済みで最初から DL） |
| `既存モデルの整合性が確認できません（SHA256: <検証値>）` | 保存先に、固定版と内容が違う同名のモデルファイルがある | ファイルは残っている。表示の末尾に出たファイルを別の場所へ移し、導入時と同じ引数で再実行する（固定版を取得する） |
| Hermes 導入に失敗しました | Hermesのcheckout内での `uv pip install` の失敗（通信・コンパイラ等） | 上に出たエラーを直して同じフラグで `install.sh` を再実行する（依存導入をやり直す）。Hermes経路では `pip` への自動切替えは行わない |
| llama-server が見つかりません | llama.cpp 未導入 | `brew install llama.cpp`、または `--no-llm` |
| プラグインの有効化に失敗しました | hermes CLI・profile 設定の問題 | hermes の設定を直すか profile の `config.yaml` の `plugins.enabled` に `mcs-discord-commands` を追加して再実行 |
| `常駐サービスの登録に問題があります` | stage 5 の `mcs_setup.py services` が失敗 | 直前の services の出力を確認、`~/.local/bin/mcs setup check` の blocker を直して再実行 |
| `まちそいで使うPythonのSQLiteがデータ保存の安全条件を満たすか確認できません` | 既存の実行環境や導入に使うPythonのSQLiteが§1の要件を満たしていないか、版を確認できません。復旧監視を省く場合も対象です。 | 既存の実行環境は削除しないでください。Homebrewなら `brew install python@3.14`（導入済みなら `brew upgrade python@3.14 sqlite`）で準備し、同じ引数で `--preflight` をやり直してください。 |
| `復旧サービスのテンプレートに問題があります: Python の安全条件を満たさないか、確認できません`／`復旧用 Python の安全性が確認できないか、稼働設定と一致しません` | 復旧用Pythonが3.14未満、SQLiteが§1の要件を満たさない、版が不明、または導入済みの復旧監視と設定が一致しない場合です。 | 独立したPythonを準備します。Homebrewを使う場合は必要に応じて `--recovery-python "$(brew --prefix)/opt/python@3.14/bin/python3.14"` で指定して事前確認をやり直してください。導入済みの復旧監視と一致しない場合は[復旧用Pythonの修復手順](UPGRADE_AGENT.md#recovery-python-repair)に従います。導入済みのMCS単独では `--no-recovery` を指定しても、不一致のまま再導入を伴う更新を適用できません。 |
| `<パス> が PATH にありません` | シェルから `mcs`（Hermes 連携では `hermes` も）を名前だけでは実行できない | シェルの profile で `~/.local/bin` を PATH に追加する。追加するまでは、`mcs …` と表示されたコマンドを `~/.local/bin/mcs …` と入力する（定期ジョブは独自の PATH を使うので影響しない） |
| `AI サーバーの起動設定を更新しましたが、稼働中の処理は保持しました` | plist 更新時にサーバが応答中だった | 処理が空いた時に表示された `launchctl bootout ...; launchctl bootstrap ...` を実行 |
| `Hermes 管理の <パス> は未起動で、ポート8080の応答もありません` | hermes 管理の LLM agent が止まっている | 表示された `launchctl bootstrap ...` を実行 |


### 7-2. `mcs_setup.py check` / `doctor` のメッセージ

| 表示内容の要旨（詳しい説明と対処は診断結果に表示されます） | 原因・対処 |
|---|---|
| 設定ツールにはPython 3.14以上が必要です | macOS標準のPythonや古い実行環境を使っている可能性があります。`install.sh` で導入したPython（3.14以上）を使ってください。1.0.17以前の仮想環境は[更新手順](UPGRADE_AGENT.md)に従って更新ツールで移行します。 |
| 常駐処理のSQLiteに安全なデータ保存の修正がありません／復旧監視: 実行環境のSQLiteに、データ保存の安全性に必要な修正がありません | 定期ジョブ（または復旧 watchdog）を実際に動かす Python のリンクする SQLite が影響版。`services`・`update` は変更前に停止し、`doctor` は `checks.runtime` / `checks.recovery_runtime` を blocked にする（`runtimes.*` は事実の表示だけ） — 修正済み SQLite（§1 の要件）をリンクした Python で venv を作り直す。Homebrew の Python なら、まず `brew upgrade python@3.14 sqlite` を実行する。解消せず、初回導入の途中（`~/.mcs/data/ledger.db` と `~/.mcs/data/service_manifest.json` がどちらもない）なら、`~/.mcs/venv`（Hermes連携では `~/.hermes/hermes-agent/venv`）を別の名前へ移し、導入時と同じ引数で `install.sh` を再実行する。導入済みの環境では移さず、[更新手順](UPGRADE_AGENT.md)に従う。復旧側は `--recovery-python` / `init --recovery-python` で安全な独立 Python を指定する |
| Pythonが見つからないか、実行できません | 定期ジョブが起動できない — `./install.sh` を再実行（stage 2 が venv を作り直す）→ `~/.local/bin/mcs setup services`。`services` もこの状態では何も描画せず止まる（独立モードでは専用venvを診断する） |
| この操作環境ではHermesを使えますが、常駐処理の検索先では見つからず、定期処理から通知できません | 手元の shell では見えるが定期ジョブから見えない — 表示の `ln -s <hermes> ~/.local/bin/hermes`、または `init --set hermes_bin='"<パス>"'` |
| 設定ファイルを読み取れないか、形式が不正です | [設定ファイルがない場合と壊れた場合](#setup-config-recovery)を確認する。登録済みのMacで壊れた設定を退避して作り直すときは、`mcs setup init --yes` に登録時と同じ `--login-id` と以前の `--notify-target` が必要。退避や保存が完了しない場合は、現在の設定と退避先を確認する |
| 必須の設定項目がありません（mcs_login_id、notify_target） | `mcs setup` で不足分を設定。外部通知が不要なら「まちそいだけで使う」を選択 |
| キーチェーンに'mcs-adapter'が見つかりません | パスワード未登録 — `init` で登録（`.env` `MCS_PASSWORD` があれば警告に格下げ） |
| キーチェーンに'mcs-adapter'はありますが、読み取れません | login keychain がロック中 — `security unlock-keychain` か GUI ログイン。再起動後も収集が必要な場合は `init` の `.env` フォールバック設定を確認 |
| Chromeが見つかりません | Chrome が `/Applications` に無い — `brew install --cask google-chrome`。Homebrew が導入済みと表示して戻らない場合は `brew reinstall --cask google-chrome` |
| ローカルAIに接続できません | llama-server 未起動 — Path A-1 または [スタンドアローン導入](STANDALONE.md)。収集自体は動く（警告） |
| AIサーバーの同時処理枠は{N}ですが、設定では3です | `-np` が選択スロット数（3）未満 — plist の `-np 3` を確認 |
| ローカルAIの常駐処理は導入済みですが読み込まれておらず、AIは停止しています | LLM サーバが止まっている — 表示の `launchctl bootstrap gui/<uid> <plist>` |
| ローカルAIの常駐設定がありません（注意） | 自前サーバを `local_llm.url` で使うなら問題なし。そうでなければ `./install.sh`（stage 4）。`--no-llm` を付けて導入した環境では表示されません |
| 更新の復旧監視が未導入です（注意） | `./install.sh`（stage 6。`--no-recovery` で導入しなかった場合は想定内） |
| 復旧ツールが配布版と異なります（注意） | 復旧ツールが古い — `./install.sh` を再実行（旧版は `.prev` に残る） |
| 復旧監視の対象が、この導入先とは異なります（注意） | checkout を移動した・別 checkout から実行している — 正しい checkout で `./install.sh`（§A-7） |
| 復旧監視は導入済みですが読み込まれていません | 表示の `launchctl bootstrap gui/<uid> ~/Library/LaunchAgents/org.mcs.recovery.plist` |
| 常駐処理は導入済みですが読み込まれていません | MCS の agent が止まっている — `~/.local/bin/mcs setup services`。LINE WORKS のアダプターは、表示された `launchctl bootstrap` で起動する |
| 常駐処理が未導入です（注意） | `services` 未実行 — `~/.local/bin/mcs setup services`。LINE WORKS のアダプターは、表示された手順で導入する |
| 配備済みの定期処理が配布版と異なります | 更新後に services を再実行していない — `~/.local/bin/mcs setup services` |
| 定期処理が未配備です（注意） | `services` 未実行 — `~/.local/bin/mcs setup services` |
| このセッションから常駐処理の管理先に接続できないため、稼働状態を確認できません（注意） | ssh 等 GUI セッション外で実行している — ログイン中の端末で再実行して確認 |
| Hermesコマンドが見つかりません | hermes 未導入（Hermesモードのエラー。独立モードならSTANDALONE.mdを確認。Path Aなら `install.sh` 再実行か `hermes_bin` 設定） |
| Hermesの接続サービスが常駐管理されていません（注意） | `services` を実行（`hermes gateway install`+`start` で常駐化） |
| 接続サービスが使うプログラムが稼働中のサービスより新しくなっています（注意） | `hermes gateway restart`（§A-6） |
| TYPESAFE_API_KEYを取得できないため、Jevでの確認は行いません（no_api_key） | `semantic.judge=jev` で `semantic.mode` を `off` 以外に明示し、キーがない環境で表示されます。警告に「意味解析はJevなしで続けます」とあり、Jevを使わないなら、対処は要りません。この文がないときは、意味解析が動かない設定です（機能がすべて `off`、対象が空、`semantic.until` の期限切れなど）。Jevでも確認する場合は、キーを `~/.mcs/.env` に登録します。`semantic.judge=local`、`mode=off`、mode を省略しキーがない環境は Jev を使わず、この警告は出ません（最後の環境は「情報: Jev: 未導入」を1行表示） |
| 抽出の監査注記（semantic.extract_qc=annotate）は作成されません（extract_qc_inactive） | 警告文が理由に合う対処を示す。semantic の設定に問題があるときは、まず同じチェックの問題・注意に従って設定を直す。`semantic.mode=off` を明示している場合は mode を `off` 以外に変え、`semantic.project_ids` を設定する。`semantic.judge=jev` でキーがない場合は TYPESAFE_API_KEY を登録する。上限が0の場合は 0 より大きい `semantic.daily_request_budget` を設定する（mode を明示すると上限の既定は0）。施設の確認で保留されている場合は、キーの再登録ではなく施設の確認で Jev を含めて記録する。`semantic.judge=local` では Jev のキーと上限は不要。注記が不要なら `extract_qc` を外す |


### 7-3. その他の症状

| 症状 | 原因・対処 |
|---|---|
| 「認証切れ」（`session_expired`）の通知が来る | 自動再ログインに失敗した。`mcs setup browser` を実行し、[薬局の共有アカウントを確認する](#初回の専用chromeとセッション確認両モード共通) |
| 薬局を登録したMacで収集が止まり、失敗通知が届かない | [収集処理と監視の通知条件](#セッション失効keychain-状態の読み方)が異なるため、`mcs doctor --probe data` で原因を確認する。本人IDを確認できない場合や登録と一致しない場合は、[専用Chromeでの確認](#初回の専用chromeとセッション確認両モード共通)をやり直す |
| カードだけ届きスレッド本文が無い | gateway が旧 plugin を保持 — `hermes gateway restart`（§A-6） |

### セッション失効・Keychain 状態の読み方

- 自動再ログイン（`auto_login`）は、セッションが切れた処理ごとに1回、1回の収集につき最大3回まで試みます。実行ログの `relogin_attempts` に試行記録が残ります。再ログインに成功し、必要な本人照合も済むと「自動再ログインで復旧」（`session_recovered`）を通知し、処理を再開します。収集が完了したかは別に確認してください。
- 薬局を登録したMacで本人IDを確認できない場合（`account_unverified`）や登録と一致しない場合（`account_mismatch`）は、収集・既読化・スタンプの処理が止まります。**本人照合が済んでいない回は、収集処理から通知を出しません。** ログイン切れ、通信障害、取得制限で照合まで進めなかった場合も同じです。
- 別に動く[監視（`health_watch`）](COLLECTION_DIAGNOSTICS.md#通知のタイミング)は対処が必要なときに警報を出します。未読の取得も収集も一度も成功しておらず、初回のログインや共有アカウントの確認だけが未完了の場合は、監視の期限（既定で30分）まで警報を待ちます。登録と異なるアカウントや通信障害など、別の異常もある場合は待ちません。
- 導入後に行う `mcs setup postinstall` の確認時間は、既定で最長10分です。監視の期限とは別に、[初回収集の完了待ち](SETUP_AGENT.md#7-1-正常動作の継続確認)のまま時間切れになることがあります。
- `keychain_locked` は「エントリはあるが login
  keychain がロック中で読めない」状態 — `security unlock-keychain` または
  GUI ログインで解除してから次回 run を待てばよい(エントリ再登録は不要)。
- `~/.mcs/.env` の `MCS_PASSWORD` はリブート直後のロック中にも効く
  フォールバック(`mcs_setup init` が Keychain と併記する; 平文のため
  FileVault/物理セキュリティ前提)。頻発する場合はログイン状態と Keychain の
  読み取り可否を確認し、自動ロックを収集失敗の回避策として無条件に解除しない。
- `manual_required:no_form` は、ログイン画面にパスワード欄が見つからず、既存のセッションも確認できなかったときに表示される。[専用Chromeとセッション確認の手順](#初回の専用chromeとセッション確認両モード共通)に沿って本人がログインし、端末でEnterを押す。
- `manual_required` は、自動ログインでパスワードを取得できない場合や、送信後もログインを確認できない場合に表示されます。薬局を登録したMacでは、ログイン欄にあるIDが登録と異なる場合も自動入力や送信を止めます。本人が専用Chromeで薬局の共有ログインIDを確認してください。パスワードが未登録と分かった場合だけ、A-3の設定ウィザード（`mcs setup`）で登録します。

## 付録A: Discord 接続設定（hermes-agent リポジトリより転記）

Discordは非推奨です。既存の接続はそのまま使えます。外部チャットを新しく追加する場合は、[Slack](#付録b-slack-接続設定hermes-agent-リポジトリより転記)を推奨します。

> 以下は `hermes-agent` リポジトリの
> `website/docs/user-guide/messaging/discord.md` から、MCS の通知・
> カード配送に必要な部分を転記したもの。最新の全文は
> hermes-agent checkout の同ファイルを参照。

### Discord の bot 作成（Step 1–8）

**Step 1: Create a Discord Application** — Go to the Discord Developer
Portal and sign in. Click **New Application**, enter a name, click
**Create**. On the **General Information** page, note the
**Application ID**.

**Step 2: Create the Bot** — In the left sidebar, click **Bot**.
Under **Authorization Flow**, set **Public Bot** ON (recommended) and
leave **Require OAuth2 Code Grant** OFF.

**Step 3: Enable Privileged Gateway Intents** — On the **Bot** page,
scroll to **Privileged Gateway Intents** and enable **Server Members
Intent** and **Message Content Intent** (both required — without Message
Content Intent the bot cannot see message text). Click **Save Changes**.
If your bot is in 100+ servers, Discord requires a verification
application for privileged intents.

**Step 4: Get the Bot Token** — Still on the **Bot** page, under
**Token** click **Reset Token** (2FA code if enabled). **Copy it
immediately — the token is shown only once.** Never share or commit it.

**Step 5: Generate the Invite URL** — Option A (recommended): sidebar →
**Installation** → enable **Guild Install** → **Discord Provided Link**;
under Default Install Settings select scopes `bot` and
`applications.commands` plus the permissions below. Option B (manual):

```text
https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=274878286912
```

Required permissions: View Channels, Send Messages, Embed Links,
Attach Files, Read Message History. Recommended additions: Send
Messages in Threads, Add Reactions. Permission integers: minimal
`117760`, recommended `274878286912`.

**Step 6: Invite to Your Server** — open the invite URL, select your
server, **Authorize** (requires Manage Server permission).

**Step 7: Find Your Discord User ID** — Discord Settings → Advanced →
Developer Mode ON → right-click your username → **Copy User ID**.
Channel/Server IDs are copied the same way.

**Step 8: Configure** — `hermes gateway setup`（対話）または
`~/.hermes/.env` に `DISCORD_BOT_TOKEN` と `DISCORD_ALLOWED_USERS`
を書き、`hermes gateway` で起動。MCS では `mcs_setup.py init` が
token を serving profile の `.env` に自動登録する（§A-3）。

### MCS に必要な最小権限（Discord）

カード配送・コンパニオンスレッドには上記に加えて:

- **Create Public Threads** — `💬 患者名 — MM-DD` スレッドを立てる
- **Send Messages in Threads** — スレッド内に本文・添付を投稿
- **Attach Files** — PDF・画像の添付配送

`Message Content Intent` は thread 内本文の remote-match（重複配送
防止）と `/mcs` コマンドのメッセージ照合に必要。

## 付録B: Slack 接続設定（hermes-agent リポジトリより転記）

外部チャットへの通知を使う場合は、Slackを推奨します。

standaloneではStep 1の`From scratch`とStep 2〜7・9を使います。Step 8のHermes用設定は行わず、[独立モードの認証情報登録](STANDALONE.md#slackとdiscordの接続準備)へ進みます。以下のHermes用manifest・profile・gateway設定はPath A向けです。

> 以下は `hermes-agent` リポジトリの
> `website/docs/user-guide/messaging/slack.md` から転記。Hermes は
> Socket Mode（WebSocket・公開URL不要）で Slack と接続する。

### Slack のアプリ作成（Step 1–9）

**Step 1: Create a Slack App** — Option A（推奨）: `hermes slack
manifest --agent-view --write` で `~/.hermes/slack-manifest.json` を
生成し、[api.slack.com/apps](https://api.slack.com/apps) →
**Create New App** → **From an app manifest** に貼り付け（スコープ・
イベント・Socket Mode が自動設定される。既定の非公開チャンネル自動作成 `mcs` / `mcslog` を使う場合は Bot Token Scopes に `groups:read`・`groups:write` が、スラッシュコマンド `/mcs-summary`・`/mcs` を使う場合は `commands` が manifest に含まれているか確認し、不足していれば追加してワークスペースへ再インストールする）。Option B: **From scratch**
で手動作成し Steps 2–6 を実施。

**Step 2: Bot Token Scopes** — **Features → OAuth & Permissions** の
Bot Token Scopes に追加: `chat:write`, `app_mentions:read`,
`channels:history`, `channels:read`, `groups:history`, `im:history`,
`im:read`, `im:write`, `mpim:history`, `mpim:read`, `users:read`,
`files:read`, `files:write`, `groups:read`, `groups:write`
（channels:history/groups:history が無いとチャンネルメッセージを受け取れません。
既定のSlackカード導入では非公開の`mcs`と`mcslog`を自動作成するため、
`groups:read`と`groups:write`も必要です）。

自動作成では、非公開チャンネルの作成・操作者の招待に`groups:write`、チャンネルと所属の確認に`groups:read`を使います。権限を追加した既存アプリは、ワークスペースへ再インストールして反映します。新規作成する`mcs`と`mcslog`は非公開とし、既存の患者情報先は移動しません。作成結果が不明な場合は、別名の作成や公開チャンネルへの変更をせず保留します。分離済みの既存チャンネルIDをすべて明示し、自動作成しない設定では`groups:write`は不要です。

非公開チャンネルの外部共有を確認するには`groups:read`が必要です。権限がない場合は種別を未確認と記録し、送信を続けます。ただし、外部共有を確認済みの送り先では、再照会に失敗してもカード通知と、MCS単独で患者情報を送る文字通知を保留します。Hermes経由の文字通知は自動で保留されません。

Slackカードを使う導入・更新（`notify.interactive=slack`）では、この準備を自動で行います。
新規導入で患者情報先がなければ`mcs`と`mcslog`を作り、操作を許可したユーザーだけを招待します。
既存の患者情報先と、別に明示された運用先は保持します。`interactive=off`のテキスト専用設定でも、
`notify_target=slack:new`の明示指定では不足している患者情報用・運用情報用のチャンネルを作成し、確定した分離済みIDを保存します。
まとめ配信（`periodic_summary.enabled=true`）の送り先を`periodic_summary.target=slack:new`にすると、患者情報用・運用情報用の準備のあとに非公開チャンネル`mcs-matome`を作り、操作を許可したユーザーを招待して、確定したIDを`periodic_summary.target`に保存します。Slack の API ではチャンネル名に英小文字・数字・`-`・`_`しか使えないため、表示名を「MCSまとめ配信」にしたいときは作成後に Slack で名前を変えてください（IDは変わらないので送り先はそのままです）。この準備の記録は`data/slack-summary-channel.json`に別に残り、止まっても患者情報用・運用情報用の通知には影響しません。同名のチャンネルがすでにあって止まったときは、そのチャンネルのIDを`periodic_summary.target`に指定してください。作成や招待の結果が分からずに止まったときは、作り直しません。Slack でチャンネルと招待を確かめてから、そのIDを`periodic_summary.target`に指定してください。チャンネルを作成できたあと、チャンネルやメンバーの確認の読み取りだけが失敗して止まったときは、`periodic_summary.target=slack:new`のまま setup をやり直すと、同じチャンネルを作り直さずに確認し直します（接続と操作を許可したユーザーが作成時と同じ場合だけ）。作成の応答が届いてIDが記録済み（`data/slack-summary-channel.json`の`record.id`）なら、作成したBotから送ります。作成の応答が届かずIDが記録されていないときは、通常の送信用プロファイル（`notify_bot_profile`、未設定ならHermesの既定）のBotで送るので、そのBotが非公開チャンネルに参加していることも確かめてください。運用情報の送り先が Slack 以外でも、Slack の接続（`notify.slack`）があれば作成できます。カード操作を許可するユーザーの一覧は変えません。
チャンネルを作る前に、操作を許可したユーザーのIDがSlackにあるかを`users:read`で確認します。Slackが「見つからない」と答えたIDがあれば、チャンネルを作らずに止まります。

途中で止まった場合は、表示された条件を直し、表示されたコマンドでやり直してください。
初期設定（`mcs setup`）の途中で止まったときと、IDを入力し直すときは`~/.local/bin/mcs setup`、設定を保存した後に準備だけを再開するときは`~/.local/bin/mcs setup slack-channels`です。
作成済みのチャンネルは作り直さずに確認し直します。結果が不明な作成・招待は自動で繰り返しません。

トークンを間違えて登録した場合は、次のとおりです。

- MCS単独で、`~/.mcs/data/slack-credentials.json`がまだない場合：`~/.mcs/.env`の`SLACK_BOT_TOKEN`と`SLACK_APP_TOKEN`の行を両方とも削除し、`~/.local/bin/mcs setup`で入力し直します。
- MCS単独で、このファイルがある場合：登録済みのトークンは差し替えられません。管理担当者に相談してください。
- Hermes連携の場合：`~/.local/bin/mcs setup api-keys`の「2) Slack」で入力し直します。

担当者がSlackで同名のチャンネルの有無を確認し、保留中の準備記録を退避すると決めた場合だけ、次のコマンドを使います。`REQUEST_ID` は `data/slack-channel-setup.json` の `request_id` に置き換え、末尾の `''` の間に秘密や個人情報を含まない退避理由を入れてください。導入直後で `data/ledger.db` がまだないときは、最初の定期収集（10分ごと）が終わってから実行します。使用中のチャンネルの記録は退避できません。

```sh
~/.local/bin/mcs setup slack-channels --discard-hold --request-id REQUEST_ID --confirm-human --reason ''
```

退避した記録は `data/slack-channel-setup.discarded-<request_id>.json` に残り、承認記録も作られます。すでに作成されたチャンネルを使う場合は、そのIDを通知先に指定してから、上の方法でやり直してください。名前の競合で止まったのに同名のチャンネルが見つからない場合は、Slackで別名のチャンネルを作ってアプリを招待し、準備記録を退避してから、そのIDを通知先に指定します。

Slack公式仕様: [チャンネル作成](https://docs.slack.dev/reference/methods/conversations.create/)・[非公開チャンネルの管理権限](https://docs.slack.dev/reference/scopes/groups.write/)・[操作者の招待](https://docs.slack.dev/reference/methods/conversations.invite/)。

**Step 3: Enable Socket Mode** — **Settings → Socket Mode** を ON、
`connections:write` スコープで **App-Level Token** を生成 →
`xapp-` トークンをコピー（`SLACK_APP_TOKEN`）。

**Step 4: Subscribe to Events** — **Features → Event Subscriptions**
を ON → Subscribe to bot events: `message.im`, `message.mpim`,
`message.channels`, `message.groups`（推奨）, `app_mention` → Save。

**Step 5: Enable the Messages Tab** — **Features → App Home** →
Show Tabs → **Messages Tab** ON → 「Allow users to send Slash commands
and messages from the messages tab」をチェック（これが無いと DM が
完全にブロックされる）。

**Step 6: Install App to Workspace** — **Settings → Install App** →
Install → Allow → `xoxb-` の **Bot User OAuth Token** をコピー
（`SLACK_BOT_TOKEN`）。スコープやイベントを変えたら再インストール
が必要。

**Step 7: Find User IDs** — ユーザー名 → View full profile → ⋮ →
**Copy member ID**（`U01...` 形式）。

**Step 8: Configure** — `~/.hermes/.env` に:

```bash
SLACK_BOT_TOKEN=xoxb-…
SLACK_APP_TOKEN=xapp-…
SLACK_ALLOWED_USERS=U01ABC2DEF3        # カンマ区切り Member ID
SLACK_HOME_CHANNEL=C01234567890        # 任意: cron/通知の既定ch
```

**Step 9: Invite the Bot** — 各チャンネルで `/invite @<app名>` を
実行（bot は自動参加しない）。

### MCS に必要な設定（Slack）

- runner 側 config: `notify.interactive="slack"` +
  `notify.slack={"profile","application_id","team_id","channel_id"}`
  （`guild_id` は不可 — team_id を使う）
- plugin settings（`hermes config set
  plugins.entries.mcs-discord-commands.settings.<key>` で手動）:
  `slack_adapter_enabled: true`, `slack_team_id`,
  `slack_application_id`, `slack_channel_id`,
  `slack_allowed_user_ids`, `slack_profile`, `project_ids`,
  `data_root`, `snapshot`

### 任意: `/mcs-summary`（本人専用の要約サマリー）

カードの「全体の新着集計」に加え、Slackのslash commandからも呼び出せます。
使う場合だけ、Slackアプリ設定で次を追加して**アプリを再インストール**します。

- **Slash Commands** → Create New Command: Command `/mcs-summary`、
  Short Description「MCS 要約サマリー（本人専用）」、Usage Hint `all / mine / station:施設名 / project:ID / days:1-7`
  （Socket Modeでは Request URL は不要）
- **OAuth & Permissions** の Bot Token Scopes に `commands`（manifest生成済みなら含まれているか確認）

Hermes連携では plugin settings の `snapshot` が必要です（未設定だと「元データが設定されていません」と返します）。
実行できるのはカード配信対象の患者通知用指定チャンネル内のみです。返答は実行した本人だけに見え（ephemeral）、同一アプリの未許可ユーザーが指定チャンネルで実行した場合や、許可ユーザーが対象外チャンネル（`#mcslog` など）で実行した場合も、本人にのみエフェメラルで案内を返します。
同名のコマンドを他アプリ・Hermes側で登録していないことを確認してください。

### 任意: `/mcs <JSON>`（全機能の閲覧・依頼管理・運用承認）

Slackアプリの **Slash Commands** に `/mcs`、Usage Hint `<JSON>` を登録し、
Bot Token Scopesの `commands` を確認してアプリを再インストールします。
Socket ModeではRequest URLは不要です。`/mcs-summary` は引き続き使えます。
許可ユーザー・カード配信対象の指定チャンネル・公開snapshot（未作成時は `snapshot_not_ready` を返します）・cmd inboxとinteractive設定が必要です。同一アプリの権限外ユーザーや対象外チャンネルからの実行時は、本人にのみエフェメラルでエラーJSONを返します。
Hermesでは既存Slack接続を使い、独立モードでは同じコマンドを独立SDK接続に登録します。

```text
/mcs {"op":"read","kind":"qc","project_id":1}
/mcs {"op":"read","kind":"signals","project_id":1}
```

全コマンドと人承認のpreview/confirm形式は[plugin手順](../../hermes_plugin/README.md)を参照してください。
変更コードの反映にはHermes gatewayまたは独立Slackアダプターの再起動が必要です。
