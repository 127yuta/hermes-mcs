# MCS セットアップ実行手順書（AIエージェント用）

CodexやClaude Codeで新規導入・更新を依頼されたら、実行前に[機能ごとの質問票](SETUP_QUESTIONNAIRE.md)を使ってください。既存の選択や回答を引き継ぎ、未決の機能は質問画面で1問ずつ確認します。現在の設定を使うか、変更するか、後で決めるかを選べるようにしてください。質問画面を使えない場合は、会話で1問ずつ選択肢を示してください。氏名、ログインID、パスワード、APIキーは会話で尋ねず、本人が端末の専用欄に入力します。人が直接操作する場合は[はじめての導入・更新](EASY_SETUP.md)を参照してください。

このガイドは現行のinstall/update/setup/doctorと、下記のinstall.sh・init・bootstrap・plan/apply・doctorの手順を説明する。
統一入口は `sh scripts/mcs install`、導入後は `mcs setup`・`mcs update`・`mcs doctor`。
URLだけを渡されても、新規か導入途中か既存更新かを確認し、[AGENT_START.md](AGENT_START.md)の表から分岐する。新規のstandalone指定はPhase 1で`--mode standalone`付きの事前確認を行い、Phase 6へ進む。既存のcheckoutがあれば新しくcloneしない。ソフトの準備が済んで初期設定だけが残っていれば、同じ場所から再開する（[Path Bの初期設定](#6-3-初期設定)）。設定済みのMacで更新前に機能を見直す場合は `mcs update survey` を使う。更新・復旧は[UPGRADE_AGENT.md](UPGRADE_AGENT.md)に従う。ローカル操作の権限がなければ、利用者のMacで実行するコマンドを案内し、導入済みとは報告しない。
導入する公開タグの仕様はCHANGELOGと[更新ガイド](UPGRADE_AGENT.md)で確認する。合成検証と実機受入は区別し、実接続・鍵・通知先の受入は各環境で確認する。

> **この文書は AI エージェント（Devin / Claude Code / Codex 等）が
> 読み込み、ユーザーと対話しながら MCS を自動セットアップするための
> 実行手順書です。** 人間向けの設定リファレンス・経路説明は
> [INSTALLATION.md](INSTALLATION.md) を参照してください。

**LINE WORKS が指定された場合（非推奨・既存の接続向け）:** [LINEWORKS.md](LINEWORKS.md)を併読し、
本体の依存導入後に MCS の `notify.interactive=lineworks` と明示した操作範囲を
設定します。`lineworks_adapter init` は秘密値をユーザー自身の端末で入力し、
`check`（ローカル診断）で終えます。Hermes連携でカード・操作を使う場合だけ、続けて`run`（独自プロセス）へ進みます。テキストだけなら`run`は不要です。
公開 HTTPS Callback の配備・テナントへの試験送信は、その範囲の承認を使います。
Hermes の plugin 設定・gateway を LINE WORKS 用に追加しません。
Hermes連携（Path A）でカード・操作を使い、常駐させる場合は
`python -m lineworks_adapter service` で候補を生成し、
[常駐サービス手順](LINEWORKS.md#常駐サービスの候補を作る)に従って
plist/unit を検証します。サービス配置・起動は既存承認の範囲で行います。
スタンドアローン（Path B）では独立hostがアダプターを起動するため、
候補を作らず、`run` も別に起動しません。
候補生成だけでは常駐開始と報告しません。checkout と Python の絶対パスを
確認し、手動 `run` との二重起動を避けます。設定・dataの既定保存先は
本体と同じ `~/.mcs` で、checkoutと分離できます。`--root`を使う場合は
全コマンド・サービス候補・本体の保存先を揃えます。

## 0. エージェントへの実行契約（最初に読むこと）

セットアップ実行が依頼された範囲で適用する。文書の閲覧・レビューだけでは、
インストール、既読化、通知送信、サービス起動の承認は追加されない。
現在の明示指示・既存承認・AGENTS.md を優先する。

以下を厳守して実行すること:

1. **フェーズを順に実行する。** 各ステップは【実行】→【検証】のペア。
   検証をスキップして次に進まない。
2. **【ユーザー確認】は未決事項だけを確認する。** 既存の回答・承認・
   設定を再利用する。権限や対象が変わる不明点は確認し、それに依存しない
   許可済み作業を続ける。秘密値や対象IDを捏造しない。
3. **秘密情報は会話・コマンドライン・ログ・コミットに出さない。**
   §0-1 の秘密情報プロトコルに従う。
4. **既存状態を保護する。** 再実行前に設定・登録・receipt を照合する。
   既存承認の範囲で変更し、未承認の破壊操作・配備・外部送信だけ確認する。
   同じ操作を承認済みなら聞き直さない。
5. **失敗時。** 【失敗時】の対処を実行し、それでも解決しなければ
   原因を報告してユーザー判断を待つ。自己判断でスキップしない。
6. **完了時。** 「7-3. 完了報告」の形式で結果を出力する。

導入を AI エージェントへ依頼するときは、`https://github.com/127yuta/machisoi`
を読み込ませた Codex・Claude Code・Devin などのセッションで行うことを推奨する。
ソフト導入が終わってもセッションを閉じず、初期設定・専用Chromeログイン・
Phase 7 の継続確認が正常終了するまで同じセッションで修正と再確認を続ける。
本人が定期収集の登録を見送った場合は、継続確認を保留し、未確認の項目を報告する。

作業ディレクトリはこの checkout のリポジトリルートに揃える。開いている
cwd に `./install.sh` があれば、その checkout をそのまま使う。無い場合だけ
既存の clone 先を探すか、許可済みの clone を行ってそのルートへ移動する。
以後のコマンドはすべて同じルートで実行し、`cd hermes-mcs` を繰り返さない。

開いている checkout が一時的な作業フォルダ（デスクトップ版のエージェントが取得したフォルダ、git worktree など）の場合は、そこで導入を実行しない。常駐サービスと復旧監視は導入に使った checkout を参照するため、フォルダが消えると動かなくなる。`--preflight` と `--dry-run` は読取り専用なので、一時フォルダの `./install.sh` で実行してよい。導入だけを `python3 scripts/install_local.py --mode standalone` に置き換える（[LOCAL_AGENT_INSTALL.md](LOCAL_AGENT_INSTALL.md)。`--dest` と `--dry-run` 以外の引数は install.sh と同じものを付ける）。このコマンドは恒久的な置き場所を `恒久的なソースフォルダ: <パス>` と表示してから、その場所の install.sh を実行する。導入後は表示されたパスへ移動し、以後のコマンドをそこで実行する。一時フォルダに残ったまま `mcs/ops/mcs_setup.py` などを相対パスで実行すると、一時フォルダのプログラムが動く。`~/.local/bin/mcs` で始まるコマンドは、どのフォルダから実行しても導入先のプログラムを使う。

install.sh（`sh scripts/mcs install`・`scripts/install_local.py` も同じ）は、1回のコマンド実行に単独で入れる。`&&`・`;`・改行で、MCS のほかのコマンド（`-m mcs_standalone`、`mcs/ops/` 配下のスクリプトをフルパスで呼ぶものなど）を同じ実行にまとめない。手順書のコードブロックに続きの行があっても、まとめて貼り付けない。install.sh は初回導入のとき、設定を作る前に実行中の MCS の処理を調べる。エージェントのシェルは渡されたコマンドの全文を1つの処理として実行するため、まとめたコマンドの名前が実行中の処理として検出され、導入が `既存の MCS の処理または登録を検出しました` で止まる。

導入にはモデルの取得（数GB以上）や Homebrew の処理が含まれ、数十分かかることがある。エージェントのコマンド実行に時間制限がある場合は、制限を延ばすかバックグラウンドで実行して出力を追い、途中で打ち切らない。

install.sh が止まったときは、最後に表示される `エラー:` 行で次の操作を決める。原因の行が `エラー:` で始まらないこともある（Homebrew・uv・pip が出したエラー、引数や環境変数の誤りの案内）。その場合は下に挙げた締めの行の直前に出たエラー、締めの行が無ければ最後に出た文を、原因の `エラー:` 行として読む。エラーやコマンドを利用者に伝えるときは、認証情報と患者・職員の個人情報を伏せる。

- `同じコマンドを再実行すると途中から再開します`、または `同じコマンドを再実行すると初回導入を再開します` で終わる場合は、その前の `エラー:` 行に書かれた原因を直し、同じコマンドを同じ引数で再実行する。
- `導入は保留中です。設定と記録を保持し、担当者に確認してください` の場合と、原因の `エラー:` 行が `担当者に確認してください` で終わる場合は、同じコマンドを繰り返さない。`~/.mcs` の設定ファイルや記録（`.install-claim.json`、`data/` 配下の記録など）を削除・編集せず、表示されたエラーの全文と直前に実行したコマンドを利用者に報告して判断を待つ。初回導入が途中で打ち切られた形跡などを見つけたときに、既存のデータを守るために止まる経路で、再実行しても同じ所で止まる。
- `導入を中断しました。失敗した段階の原因を確認してください` だけで終わる場合は、その前の `エラー:` 行に書かれた対処を済ませてから、同じコマンドを同じ引数で再実行する。
- 上の3つの場合のどれにも当たらず、原因の `エラー:` 行だけで終わる場合は、導入の段階に入る前で止まっている。その行に書かれた対処で次の操作を決める。
  - `事前確認で導入を妨げる問題が N 件見つかりました` を含む行の場合、設定やファイルは変更されていない。上に出た `要対処` の行ごとに、Phase 1 の【失敗時】3 に従って `対処:` を済ませ、要対処がなくなったら同じコマンドを同じ引数で再実行する。Phase 1 で【ユーザー確認】とした項目と、`対処:` が担当者への確認や依頼を求める項目は、利用者に報告して判断を待つ。
  - 対処が、進行中の導入・更新・モデルの切替が終わるのを待つこと、不足しているソフトを導入すること、`sudo` を外すこと、環境変数や引数の誤りを直すことのどれかなら、済ませてから再実行する。行が同じコマンドの再実行だけを求めている場合は、そのまま再実行する。
  - それ以外は上の2番目の場合と同じに扱う。同じコマンドを繰り返さず、`~/.mcs` の設定ファイルや記録を削除・編集せずに、表示されたエラーの全文と直前に実行したコマンドを利用者に報告して判断を待つ。`確認できません`・`保持してください` で終わる行、対処が書かれていない行、既存の設定・ファイル・常駐サービスの確認や変更が要る対処（設定の内容を確認する、ファイルを退避する、サービスを停止する）が書かれた行がこれに当たる。`所有者または書き込み権限を確認できません` を含む行もこの扱いで、確認する内容は INSTALLATION.md §7-1 にある。

### 0-1. 秘密情報プロトコル

対象: **MCS パスワード・Discord bot token・Slack token・
TYPESAFE_API_KEY・LINE WORKS の Client Secret / Bot Secret / Private Key**。

- **禁止:** ユーザーにチャットへ平文で貼らせること。自分で生成した
  値を入れること。argv（`ps` に残る）に直接渡すこと。
- **方法 X（ユーザーが直接入力できる安全な tty がある場合）:**
  ユーザーの端末のシェル（macOS 標準の zsh でも bash でも動く書き方）で `read -rs` により受け取り、同じシェルプロセス内で
  `export` して使う。`init` の非対話実行が secrets を env で
  読む（`MCS_SETUP_PASSWORD`・`TYPESAFE_API_KEY`・`DISCORD_BOT_TOKEN`・
  `SLACK_BOT_TOKEN`・`SLACK_APP_TOKEN`）。

  ```bash
  printf 'MCS パスワード: '; read -rs MCS_SETUP_PASSWORD; echo; export MCS_SETUP_PASSWORD
  ```

- **方法 Y（tty が無い/ユーザーに任せたい場合）:** secrets を含む
  コマンドはユーザー自身の端末で実行してもらう。完了したら
  エージェントが結果だけを検証する（例: `.env` の存在と Keychain
  エントリの有無を確認する — **中身は表示しない**）。

## 質問画面の案内

導入方法の選択、進捗、エラーと次の操作は `install.sh` に日本語で表示されます。導入後の手順だけを読むには `mcs setup guide` を使ってください。9項目の一覧が開きます。番号か英字の項目名を付けると、その案内だけを読めます。`mcs setup guide 1` と `mcs setup guide start` はどちらも「初回の準備」です。設定や台帳を読み書きしません。

新規のMCS単独導入で質問票を使うと、導入オプションに `--defer-setup` が付きます。インストーラーは今回だけ初期設定を後回しにします。回答は自動で保存されません。導入後、本人がMacのターミナルで質問票の最後に表示された `mcs setup init --sections` で始まる行を実行します。

ターミナルの質問票でEnterを押すと、通常は保留です。新規導入で同梱の医薬品辞書を使うか聞かれたときだけ「オンにする（初期設定で確認）」を選びます。CodexやClaude Codeでは、回答がなければ辞書も未決です。`default` を本人の回答として扱わないでください。

質問票でオンを選ぶと `--sections` に `dictionary` が加わります。オフを選ぶと辞書を作りません。オンを選んだ場合も、初期設定で本人に辞書を作るか確認してください。作る場合は本人が利用条件と採用方針を確かめ、確認日と確認者を入力します。照合を承認しなければ、辞書の用途は参照だけです。設定済みの辞書は引き継ぎます。更新時は未設定でも自動でオンになりません。

質問票を使わない通常の新規導入で初期設定を始めるか聞かれたら、`1`「続けて初期設定を始める」と `2`「後で設定する」から選びます。後から始める場合は `~/.local/bin/mcs setup` を使います。初期設定の画面で本人が選べる進め方は次の3つです。

- 初回は `1`「必要な項目だけ設定する」を推奨します。新規導入の標準は「まちそいだけで使う」です。`2` では通知の表示、収集範囲、AIや追加解析などの詳細も確認します。
- `3`「必要な機能を選ぶ（複数選択可）」では14項目から1つ以上を選びます。たとえば `2,7` で参加メンバーの取得とOCRを設定します。通知先を新しく作る場合は `4`「外部通知の送り先・接続・表示」も選びます。まとめ配信の送り先を変更する場合は `4` と `5` を一緒に選びます。番号を選ぶのは質問の範囲を決めるためです。外部送信や課金、辞書の照合などの利用に必要な承認は別に確認します。
- `3` でMCSのパスワードを尋ねるのは、ログインIDを初めて設定するときだけです。設定済みのパスワードや、選ばなかった外部通知の接続、外部AIのキー、医薬品辞書、状態監視・遠隔支援（CSDC）の案内は変更しません。専用Chromeの起動、固定URLの有効化、職員登録は行いません。保存後、本人が[6-3の再開手順](#6-3-初期設定)で必要な操作を続けます。

質問票で参加メンバーの取得と医薬品辞書をオフにし、文字読み取りを選んだ場合の例は `~/.local/bin/mcs setup init --sections team,ocr --set care_team_metadata=false` です。取得の質問は繰り返しません。未設定ならオンのため、本人に保存前の一覧で「参加メンバーの職種の取得」がオフであることを確かめてもらいます。初回ログイン前に保存し、反映を確認してください。基本設定だけなら `--sections basic` を使います。`--sections` と `--yes` は併用できません。

**初期設定の画面での回答方法**

- 質問の日本語を先に読み、必要なら下の「設定項目」で設定キーを確認できます。
- Enter は既存の値を保持します。既存値がなければ表示された既定値を使います。
  必須項目に既定値がなければ、入力するまで先へ進みません。
- はい／いいえの質問は `1`（はい）・`2`（いいえ）、または `はい`・`いいえ`・`y`・`n` で回答できます。
  選択式の質問は表示された番号でも、`hermes` など従来の値でも回答できます。
- 複数のIDは半角カンマで区切ります。ユーザー名・チャンネル名とIDは別物です。
  接続先IDの取得手順は本書のPhase 4、[導入ガイド](INSTALLATION.md)、
  [LINE WORKS](LINEWORKS.md) の該当する導入手順を参照してください。
- パスワードとトークンは本人の端末で非表示入力します。AIとの会話へ貼り付けません。
- Jev・Anthropic・OpenAIのキーは `mcs setup api-keys` の「1」、利用先と予算は「5」で設定できます。初期設定では、選択中の提供元（キーが未登録ならAnthropic）と、患者コンテキストの作成・品質修復に使うモデルと推論度を保存前に表示します。利用先の設定では、API別・合計の上限を保存前に、用途別モデルと推論度を保存後に表示します。本文と文脈の送信先、費用、保持条件を利用者に確認してもらいます。
- 意味解析（`semantic.mode`）はウィザード上の `auto`（「未指定に戻す」＝設定ファイルに `semantic.mode` を書かない）が既定です。
  未指定時はJevキーの有無にかかわらず `mode="assist"` で動きます。判定先（`semantic.judge`）も省略し、Jevキーがない場合は、このMacで判定します（`local`）。
  キーがあるか `semantic.mode` を指定した場合、判定先の既定は `jev` です。`semantic.judge` を指定した場合はその指定を使います。`semantic.mode=off` なら意味解析を停止します。
  ローカル判定では同じ形式の設問をローカルLLMで確認し、TypeSafeへは送りません。実モデルでの同等性は未確認です。
  外部Jevへの送信にはこのMCSの `.env` に登録した `TYPESAFE_API_KEY` が必要です。モード・対象範囲・上限を省略すると全対象で1日10000要求までです。モードを指定して有効にするには対象範囲の指定が必要で、予算を省略すると上限は0です。指定した対象範囲と低い上限は維持します。
  新規導入では施設の確認記録（Phase 7 の 7-2）を済ませるまで、キーがあってもJev・Anthropic・OpenAIへは送信しません。

患者コンテキストの作成・更新、投稿の抽出、意味解析は外部AIを使わない設定でもこのMacのローカルLLMで動きます。OpenAI・Anthropicへ新規に送る対象は、患者コンテキストの作成・更新、同じコンテキストの品質修復、保存済み投稿の初回抽出・再抽出、判定先がJevの場合の意味解析の未処理分と要約です。保存済み投稿の処理と意味解析では、必要な費用上限がある間は既定で送り、`cloud_llm.reextract_backlog_until`・`cloud_llm.semantic_backlog_until` に終了日時か `null`（送信しない）を指定すると止められます。ローカル判定では意味解析の未処理分と要約をクラウドへ新たに送りません。

意味解析のリアルタイム処理ではクラウドへ送りません。未処理分でも、スレッド内に新着・通知・編集から10分以内の投稿があれば送信の対象外です。事実の抽出（facts）は専用のバックログワーカーが、要約の生成（summary）は送信期間内のバックログ処理が送信を担います。添付OCRへの新規送信は行わず、過去の課金済み回答と送信結果不明の回復・保留は維持します。

AnthropicとOpenAIを合わせた費用上限の既定値は1日40ドル・1か月360ドルです。保存前に対象・モデル・予算と送る情報を確認します。

質問を省略する既存の `--yes`・`--set` は引き続き使用できます。
質問票のJSONには初期設定の再開を示す `resume` が加わりました。新規導入の医薬品辞書の設問では `default` がEnterを押したときの選択肢を示します。
OSや依存ソフトが返す技術的な詳細には英語が含まれることがあります。

## Phase 1 — 前提条件の確認

先に既存の回答、導入形態、通知先、操作範囲を照合する。ソフトの導入前は導入方法の5問と共通の16問を使う。未対応の版などで質問票のコマンドを使えない場合は[設問の一覧](SETUP_QUESTIONNAIRE.md)を参照する。導入方法に未決の項目があれば、導入前に確認する。

対応版では導入前に `sh scripts/mcs install --survey --json` を使う。`questions` から `next` が示す設問だけを提示する。本人の回答は設問と選択肢の識別子だけを `--answer` で引き継ぐ。本人が「後で決める」を選んだ項目も含め、全問に答えると `plan` に手順が出る。回答を設定変更、外部送信、費用の発生への同意として扱わない。

`--defer-setup` でソフトの準備を終え、初期設定がまだなら、必要に応じて `mcs setup survey install --json` で質問票を開き直す。`resume` が `true` なら、保存済みの導入方法を使うため最初の5問を省く。`plan.install_options` は空のまま、`plan.after` に初期設定の手順だけが出る。再導入せず[6-3の初期設定](#6-3-初期設定)に進む。設定済みのMacを更新する場合は `mcs update survey` を使う。

依存ソフトの導入と収集開始は分けて進める。専用Chromeの起動とMCSログインは初回収集の直前に確認する。

通常の保存先 `~/.mcs` を使う場合、1台のMacに登録できるのは1テナントだけ。現在のテナント種別は「薬局」のみ。登録後はテナント種別・事業所・共有MCSアカウントを変更できない。同じ事業所で職員が交代しても登録はそのまま使えることを本人に伝える。

既存の台帳があれば[初回登録の条件](INSTALLATION.md#薬局と台帳の初回登録)を確認する。在宅台帳は登録する事業所のものか本人に確かめてもらう。エージェントの判断で別の場所から台帳を取り込まない。対象の事業所が不明なら保存に進まない。

従来環境で本人IDが未確認なら、収集が許可されていることを確認し、本人が `mcs setup browser` で事業所の共有MCSアカウントを確認する。定期収集でMCSの本人情報を取得してから登録に進む。台帳を1秒待っても使えない場合は登録を中止する。設定を保存する前にパスワードや辞書の準備が済んでいることがあるため、処理の終了と保存状況を確かめてから再開する。

新規導入ではMCSログインIDを初めて保存するときにテナントを登録する。対話形式では本人が保存前に同じIDをもう一度入力する。入力内容は表示されない。`--yes` は再入力を求めないため、[本人の端末で2回入力する例](#noninteractive-shared-login)を使う。基本設定の保存前には `mcs setup browser` に進まない。登録が中断した場合や登録後にログインIDの設定を失った場合は、本人が `mcs setup` から同じIDで再開する。

ログインIDが設定済みでテナントが未登録の従来環境では、通常の対話での保存や `init --yes --set KEY=JSON` では登録しない。未登録でも共有MCSアカウントは変更できない。テナントの登録を明示的に依頼された場合だけ `mcs setup init` に `--register-device` を付ける。対話形式では保存前に本人が登録先を確認し、同意する。

テナントが未登録の従来環境でログインIDの設定を失った場合は、台帳や設定を削除せず、本人が `mcs setup` に以前と同じログインIDを入力する。収集済みの台帳を確認できれば、通常の保存では未登録のままになる。保存後に `mcs setup browser` を開き、以前と同じ共有アカウントか確かめ直す。[テナントを登録する場合](INSTALLATION.md#薬局と台帳の初回登録)だけ、MCSの本人IDを照合して `--register-device` を指定する。

以下を順に確認する。Path B と決まっている場合は install.sh に
`--mode standalone` を付ける。ソフトの導入前に質問票を使った場合は、本人の承認後に `plan.install_options` の引数をすべて付けて事前確認する。空なら導入方法の保留や矛盾を先に解消する。不合格は【失敗時】
の指示に従う。**Python の事前確認はしない** — 新規 Mac の `python3` は
3.9 系で、Path A では `install.sh` が `python@3.14` と hermes-agent の
venv を用意する。MCS のスクリプト（`mcs_setup.py` 等）は素の `python3` で
実行しない（Path A は `~/.hermes/hermes-agent/venv/bin/python`、
Path B は `~/.mcs/venv/bin/python3`）。`HERMES_HOME`を変更した場合は、Path Aの例を`<Hermesホーム>/hermes-agent/venv/bin/python`に読み替える。

| # | チェック | コマンド | 合格条件 |
|---|---|---|---|
| 1 | macOS である | `uname -s` | `Darwin` |
| 2 | 現 checkout のルート | `ls ./install.sh`。無ければ既存 clone 先へ移動する。新規取得の承認があれば、職場の指定と正式公開を確認し、対象のタグを指定する。v1.5.3の例は `git clone --branch v1.5.3 https://github.com/127yuta/machisoi.git hermes-mcs` → `cd hermes-mcs` → `git tag --list --points-at HEAD`（git が無ければ先に `xcode-select --install`） | ルートに `./install.sh` が存在し、新規取得時は対象のタグが表示される |
| 3 | 前提一式（読取り専用の予備確認） | `./install.sh --preflight` | exit 0・最終行 `事前確認: 導入を妨げる問題 0件、注意 N件`。mode未指定のため新規導入ではstandaloneとして確認される。Path A/Bを選んだ後は、そのmodeで再確認する |
| 4 | 既存の MCS 設定 | `ls ~/.mcs/config.json 2>/dev/null` | 有無だけでは初期設定の完了を判断しない。既存値を表示せず、保持して不足項目を確認する |

`--preflight` は何も書き込まず、root 実行・macOS 版・CPU・Xcode CLT・
Homebrew・Tailscale（固定URLを使う構成だけ）・Python（brew が入れられない場合のみ 要対処）・
この Mac のほかのログインユーザー・復旧用 Python・git・空き容量・
github.com / huggingface.co / pypi.org（Path B だけ）への疎通・
実行環境（Path A は既存の hermes-agent checkout と venv、Path B は `~/.mcs/venv`）・
git worktree からの実行・別 checkout からの既存導入・`~/.local/bin/mcs` の参照先・Chrome・:8080 の使用状況を
`正常`/`注意`/`要対処` で出す。導入時に入れるものは `--` で始まる情報の行に出る。
要対処と、一部の注意・情報の行には `対処:` 行が付く。

【失敗時】

- 3: **要対処の行ごとに、その下の `対処:` を実行してから `--preflight` を
  再実行する**（要対処がなくなるまで）。ソフトウェアの導入を伴う fix
  （Homebrew 公式インストーラ・`xcode-select --install`・
  `brew install ...`）はユーザー承認のうえで実行、または GUI 操作が
  要るのでユーザー自身に実行してもらう。次は必ず【ユーザー確認】:
  - 「既存の導入先は別のフォルダです: <パス>」 → 旧 checkout を使うか、
    `--force-repo` でこの checkout に切り替えるか（既存導入の張替え）
  - 「ポート8080が AI サーバー以外の処理に使用されています」 →
    そのプロセスを止めるか、`--no-llm` で自前サーバを使うか
  - 「常駐サービスは独自の HERMES_HOME（<パス>）に対応していません」 → 既定 `~/.hermes` にするか `--no-services` か
  - 「管理者 root で実行されています」 → エージェント自身が sudo/root で動いていないか確認
  - `対処:` が既存のファイルやフォルダーの退避（`mv`）を求めている → 退避してよいか

  Homebrew を導入済みなのに「Homebrew が未導入です」が出る場合は、エージェントのシェルに PATH が
  反映されていない。事前確認と導入のそれぞれを `PATH="/opt/homebrew/bin:$PATH" ./install.sh …` の形で
  実行する（Intel の Mac では `/usr/local/bin`）。

  注意は続行可。内容はユーザーに伝える（例: 「Google Chrome が未導入です（MCS ログインに必要）」 は
  stage 1 が入れない構成なら `brew install --cask google-chrome`）。
  ただし、次の3つは導入を完了できるかどうかに関わるため、続行の前に対処する:
  - 情報の行「Tailscale は未導入です。段階1で導入します」の下に `対処:` 行が出た → ターミナル以外
    （エージェントのシェルなど）から実行している。Tailscale の導入は Mac の管理者パスワードを求め、
    エージェントのシェルでは入力できないため、このまま導入すると段階1で止まる。固定URLを使うなら、
    導入の前に本人のターミナルで `brew install --cask tailscale-app` を実行してもらい、
    `--preflight` をやり直して「Tailscale: 導入済みです」を確認する。使わないなら
    `--without-tailscale` を付ける
  - 注意「この Mac に他のログインユーザー（N 件）があります」 → 【ユーザー確認】。この状態では
    専用 Chrome を開けないため、ソフトの準備までは進められるが、MCS へのログインと
    Phase 7 の継続確認を完了できない。施設の管理担当者に相談してもらう。ユーザーの削除や
    安全確認の解除で回避しない
  - 注意「Git の作業用フォルダ（<パス>）から実行しています」 → そのフォルダでは導入しない。
    §0 の一時フォルダの手順（`scripts/install_local.py`）で恒久的な置き場所へ導入する
- 4: 導入が作っただけの設定ファイル（実行方法・復旧用 Python・ローカルAIのモデル名・クラウドAIの初期予算だけが入ったもの）は、初期設定の完了を意味しない。保存された選択を保持し、ソフトの準備が完了していれば同じ checkout の初期設定から再開する。完了していなければ、§0 の分岐に従って同じ導入コマンドを同じ引数で再実行する。値をチャットに出さない。不正・読取不能な場合は削除や上書きをせず調査する。
- 4: それ以外の既存 `~/.mcs/config.json` がある → 指示・回答から維持/再設定が
  決まっていればその方針を使う。未決の場合だけ **【ユーザー確認】**:
  「既存の MCS 設定が見つかりました。上書きせず維持して確認のみ
  進めますか？それとも `init` で再設定しますか？」

## Phase 2 — 導入形態の選択【ユーザー確認】

新規のMacでは、このMacで動くまちそいを使うMCS単独のPath Bを推奨します。Hermes Agentと連携するPath Aは新規導入では推奨していません。Apple siliconを推奨します。外部通知は任意で、使う場合の推奨はSlackです（DiscordとLINE WORKSは非推奨）。指定済みの選択は聞き直さず、既存の方式を変えません。未決の項目があれば、次の違いを説明します。

- **B**（推奨）は、事業所のTailscale内で固定URLを使う標準構成です。最初のテナント管理者が個人端末でパスキーを登録します。外部チャットは後から追加できます。
- **A**（新規導入では非推奨）は、導入済みのHermes Agentとの連携を続ける構成です。通知の有無と、固定URLを使うかどうかは別に選べます。

固定URLを使うかどうかは新規導入の事前確認までに決めます。Path Aで使う場合は `--with-tailscale`、Path Bで使わない場合は `--without-tailscale` を付けてください。エージェントのシェルなど、質問を表示できない環境では、指定がなければ新規のPath Bは固定URLを使う構成になります。

Path Bでソフトの導入前に[質問票](SETUP_QUESTIONNAIRE.md)を使った場合は、以下の例の `--mode standalone` を `plan.install_options` の引数すべてに置き換えてください。事前確認、変更予定の確認、導入には `--defer-setup` を含めて同じ指定を使います。Path Aや設定済みのMacの更新には付けません。

固定URLを使う構成でTailscaleが未導入なら、導入の段階1がHomebrewでTailscaleを入れます。このときMacの管理者パスワードを求められ、エージェントのシェルでは入力できません。エージェントが導入を実行する場合は、導入の前に本人のターミナルで `brew install --cask tailscale-app` を実行してもらいます。Tailscaleが導入済みなら、この操作は不要です。

- A → `./install.sh --mode hermes --preflight` が exit 0 であることを確認してPhase 3
- B → `./install.sh --mode standalone --preflight` が exit 0 であることを確認してPhase 6

mode付きのpreflightは読取り専用です。mode未指定の予備確認が通っても、選んだ方式の前提確認を省略しません。

### 既存環境で外部通知を止める場合（両方式共通）

常駐処理を導入・再起動する前に、次の順で確認します。新規導入で既存の通知経路がなければこの確認は不要です。

1. 患者通知、運用通知、専用の送り先があるまとめ配信、LINE WORKSの訪問前の個別通知を分けて確認します。通常の患者通知を止めても、承認済みの個別通知は続くことがあります。
2. 停止対象の送信元を調べます。Hermesの定期ジョブ、MCS単独の常駐処理、別に起動したアダプター、手動実行やcrontabも対象です。承認された範囲で停止するか、外部配信しない設定に切り替えます。保留中の通知は削除しません。
3. 設定と稼働状態の両方で停止を確認します。停止や設定変更の承認がない場合や停止を確認できない場合は、未確認の経路を明示し、配信を再開し得る導入・起動や実データの収集を保留します。読取り専用の確認は続けられます。

`init --yes` で通知先を省いても既存の `notify_target` は残ります。`notify.interactive=off` だけでは文字の通知を止められません。

`run_check.py --no-notify` が省くのは、その回の通知の一括送信です。カードの保守処理や別のジョブは止まりません。送信待ちの通知が後で届くこともあります。

## Phase 3 — Path A: 依存の自動導入

Path A は新規導入では推奨していない。導入済みの Hermes との連携を続けると決まっている場合だけ、Phase 3〜5 へ進む。

### 3-1. install.sh

Phase 2 で確認した `./install.sh --mode hermes --preflight` が exit 0 であることが前提。

【実行】Phase 1 で確認した同じリポジトリルートで、1つずつ実行する。どちらにも Phase 1 の【ユーザー確認】で決めたフラグ（`--no-llm`・`--force-repo` など）を付ける。1つ目は任意で、作成・変更されるものを表示するだけで何も書き込まない。

```bash
./install.sh --mode hermes --dry-run
```

```bash
./install.sh --mode hermes
```

【検証】`ソフトの準備が完了しました` と 6 ステージ分の結果が表示される。
終了コード0でも、初期設定を後回しにした場合は利用開始前の作業が残る。
初期設定を開始して失敗・中断した場合は非0となるが、ソフトの再導入は不要。
表示された再開コマンドと、次の確認で段階を区別する:

```bash
~/.hermes/hermes-agent/venv/bin/python -V
ls -la ~/.hermes/plugins/mcs-discord-commands
curl -sf -m 3 http://127.0.0.1:8080/v1/models
cat ~/.mcs-recovery/repo_path
```

上から順に、次のとおりであることを確かめる。

1. 3.14 と表示される（以後の `mcs_setup` はこのインタプリタで実行する）。
2. symlink がこの checkout の `hermes_plugin/` を指す。
3. llama-server が応答する（`--no-llm` を付けた場合は自前のサーバー）。
4. この checkout の絶対パスが表示される（`--no-recovery` を付けた場合を除く）。

導入結果の「次にすること」に従う。基本設定や接続先が未設定なら、Phase 5で `~/.local/bin/mcs setup` を使う。設定を引き継いだ場合は、未完了の手順だけを進める。`--no-services` を付けた場合は、定期処理を登録するための `mcs setup services` も表示される。

【失敗時】§0の「install.sh が止まったときは」の段落に従う。install.sh は失敗したステージで止まり、`エラー: <原因と直し方>`
と `エラー: 導入を中断しました。失敗した段階の原因を確認してください。<段階名>の段階で止まっていました。同じコマンドを再実行すると途中から再開します` を出す（後続ステージは実行されない。更新処理の一部として動いた導入では `mcs recover` の確認を案内する）。止まった段階は `~/.mcs/data/install_progress.json` にも記録され（初回導入で bootstrap 検査が data/ を厳密に確認する区間の brew・runtime 段階は記録対象外）、`mcs setup check` の注意にも残った記録が出る（診断の注意であり、初期設定や実接続の完了を意味しない）。§0 で再実行してよい場合に限り、`エラー:` 行の指示を
実行し、同じフラグで `./install.sh --mode hermes` を再実行する — 完了済みの部分は
skip され、中断した clone/checkout・venv・依存導入・モデル DL
（`.part` から再開）は続きから進み、再実行の冒頭に前回の記録が残っている段階の案内が出る（記録は実行中かどうかを証明しないため、案内は「残っています」と「実行中なら完了を待つ」形で、時間経過だけで中断とは断定しない）。よくある原因と対処は
INSTALLATION.md §7-1。`注意:` 行（`~/.local/bin` が PATH に無い、
llama plist の再読込保留、hermes 管理 LLM agent の未ロード等）は
install を止めないが、表示されたコマンドをユーザーに案内する。

## Phase 4 — Path A: 通知先の準備【ユーザー確認】

### 4-1. 通知先の選択

【ユーザー確認】未決の場合のみ確認。既に指定されていればその経路へ進む。

> 既定では外部チャットに通知しません。希望する場合の推奨はSlackです。DiscordとLINE WORKSは非推奨ですが、既存の接続はそのまま使えます。

- `slack` → 4-2
- `discord` → 4-3
- `lineworks` → [専用導入手順](LINEWORKS.md)。Phase 5のMCS設定では
  `notify.lineworks`の許可範囲を指定し、専用CLIで秘密値を入力・診断する。
  Slack/Discord用plugin設定・gateway同期は行わない
- `off` を選んだ場合、新規導入では `notify_target=off` を保存し、カードも使わない。既存環境ではPhase 2の手順で対象の配信が止まったことを確認してからPhase 5に進む。

### 4-2. Slack の場合（推奨）

INSTALLATION.md 付録B を案内し、次を収集:

1. `SLACK_BOT_TOKEN`（xoxb-）・`SLACK_APP_TOKEN`（xapp-）— secrets
2. `team_id`・`application_id`（api_app_id）・`channel_id`
3. `slack_allowed_user_ids`（member ID カンマ区切り）
4. `slack_profile`・`project_ids`

Slack も `init` が設定ブロックとトークンを書き込む。`init` を使えない
場合の手動設定手順は 5-3 を参照。

Slackカード（`notify.interactive=slack`）とSlackのテキスト通知のどちらも、導入時に
患者情報用の`mcs`と運用情報用の`mcslog`について、不足するチャンネルを非公開で自動作成する。
患者情報用チャンネルを新設する場合は`notify_target=slack:new`を指定し、招待する操作者のIDを明示する。
設定には確定したIDを保存する。空の`notify.slack.channel_id`にも同じIDを補完し、既存値は保持する。
既存の患者情報先と、明示された別の運用先も保持する。
テキスト専用の`interactive=off`は維持し、カードの利用を有効にはしない。
新規作成にはSlackアプリの`groups:write`と`groups:read`が必要で、追加後は再インストールする。
`install.sh --no-services`は自動準備を省略する。後で`mcs setup slack-channels`から再開できる。
作成や招待の結果が不明なら繰り返さず保留する。
`mcslog`を患者情報の閲覧・操作を許可する先へ追加しない。

### 4-3. Discord の場合

Discord は非推奨で、既存の接続を続ける場合の手順である。新しく追加するなら 4-2 の Slack を勧める。

未確認の項目だけを1つずつ確認する。秘密情報は本人の端末で入力する。各値の取り方は
INSTALLATION.md 付録A を案内する（Developer Portal での手順を
必要に応じて説明する）。

【ユーザー確認 — 値の収集】

1. `DISCORD_BOT_TOKEN`（§0-1 の秘密情報プロトコルで受け取る）
2. `application_id`（General Information の Application ID）
3. `guild_id`（サーバーID — 開発者モードで右クリック）
4. `channel_id`（カード投稿先チャンネルID）
5. `allowed_user_ids`（カード操作を許可する Discord user ID・
   カンマ区切り）
6. `allowed_chat_ids`（`/mcs` を受け付けるチャンネルID — 通常は
   channel_id と同じ）
7. `plugin_profile`（Discord を受け持つ hermes profile —
   分けていなければ空欄＝既定）
8. `project_ids`（対象の MCS project ID — `mcs_view status` で
   確認するか後で plugin に `project_ids_auto: true`）

【ユーザー確認 — bot 準備の確認】

> Discord Developer Portal で bot を作成済みですか？未作成なら
> INSTALLATION.md 付録A の Step 1–7 を案内します。**Message
> Content Intent・Server Members Intent・Create Public
> Threads・Send Messages in Threads・Attach Files の権限が
> 必要です。**

## Phase 5 — Path A: init・services・check

installer 内で初期設定を完了した場合は `init` を繰り返さず、結果を確認して次へ進む。後回し・中断した場合は保存済みの設定を保持し、同じ checkout の `mcs setup` から再開する。

### 5-1. 設定ウィザード実行

【ユーザー確認】対話ウィザードか非対話かを選んでもらう:

- **対話（推奨・初回）:** ユーザー自身の端末で
  `~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py init`
  を実行してもらう（`mcs_setup` は Python ≥3.14 必須 — install.sh が
   用意した venv インタプリタ）。[設定の進め方](#質問画面の案内)で選んだ範囲と、回答に応じた質問が出る。
- **非対話**では、本人が同じターミナルで[ログインIDを2回確認する例](#noninteractive-shared-login)を使う。新規導入で外部通知が不要なら通知先を省く。既存環境で配信を止める場合はPhase 2に従う。Slackを明示的に選んだ場合だけ、§0-1 に従ってトークンを環境変数に準備し、例の括弧内で `~/.local/bin/mcs setup init` で始まる1行を次の内容に置き換える。

  ```bash
  ~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py init --yes \
      --login-id "$MCS_SETUP_LOGIN_ID" --notify-target "slack:<channel_id>" \
      --set 'notify.interactive="slack"' \
      --set 'notify.slack={"profile":"P","application_id":"A","team_id":"T","channel_id":"C","allowed_user_ids":["<uid>"]}' \
      --plugin-profile "<profile>" \
      --plugin-user-ids "<uid,...>" \
      --plugin-project-ids "<pid,...>"
  ```

  `allowed_user_ids` には `--plugin-user-ids` と同じIDをすべて入れる。Slackの設定では保存前にこの値を確認するため、無い場合や一致しない場合は設定が完了しない。

  Discord の場合は `notify.interactive="discord"` +
  `notify.discord={"profile","application_id","guild_id","channel_id"}`
  と `--notify-target discord:<channel_id>`・`--plugin-chat-ids` を使い、
  トークンは `DISCORD_BOT_TOKEN` で渡す。

LINE WORKSは[専用導入手順](LINEWORKS.md#3-mcs-の配送先と操作範囲を設定する)の
設定を使い、`--plugin-*`やSlack/Discordトークンを指定しません。
MCS `init`の後に、ユーザー端末で`python -m lineworks_adapter init/check`を
行ってからMCS `check`を再実行します。秘密値を`--set`や環境変数へ渡しません。

登録済みのMacで設定ファイル `~/.mcs/config.json` がない場合は、本人が `mcs setup` で登録時と同じMCSログインIDを入力して再開する。ファイルが壊れているか、安定して読み取れないときは通常の `init` は保存せずに止まる。

**【ユーザー確認】** [設定ファイルを修正するか、退避して作り直すか](INSTALLATION.md#setup-config-recovery)を決める。退避して作り直す場合は `init --yes` だけでは復旧できない。`--login-id` に登録時と同じログインID、`--notify-target` に以前の通知先（外部通知なしなら `off`）を指定する。本人が[ログインIDを2回確認する例](#noninteractive-shared-login)を使い、括弧内の `mcs setup init` の行に `--notify-target` を追加する。パスワードやトークンは引数やチャットに書かず、§0-1に従う。

退避先は `config.json.corrupt-<日時>`。退避は、本人所有で内容を確認できる1 MiB以下の通常ファイル
またはシンボリックリンクを扱う。開始時に1 MiB超、読取不能、FIFO、複数のハードリンクが
ある通常ファイルの場合は退避せず停止する。コピーや保存に失敗した場合は表示された案内に従って状態を確認する。親フォルダーが
modeで本人以外に書き込みが許可される場合も停止し、シンボリックリンクではmodeで本人以外の
アクセスが許可される場合も停止する。ACLによるアクセスは別途確認する。
`init` は最後に `check` を自動実行する。

【検証】`config`・`.env`・Keychain が書かれたこと。`.env` は権限が 0600 であることだけを確かめ、中身は表示しない:

```bash
~/.hermes/hermes-agent/venv/bin/python - <<'PYSETUP'
import json
from pathlib import Path
cfg = json.loads((Path.home() / ".mcs/config.json").read_text())
assert isinstance(cfg, dict)
print("config JSON object: ok")
PYSETUP
ls -l ~/.mcs/.env
security find-generic-password -s mcs-adapter >/dev/null && echo keychain-ok
```

### 5-1a. 任意機能のセットアップ案内

状態監視・遠隔支援（CSDC）の質問は、本人の端末で `init` の `1` か `2` を選ぶと表示されます。`3` で表示するのは、CSDCの案内を選んだ場合だけです。選択肢は「既定に従う」「案内を表示する」「案内を省略する」です。既定では省略します。空欄のままEnterを押すと、現在の選択が残ります。ここで決めるのは案内の表示だけです。登録・同意・送信は行いません。

端末以外や `--yes` ではCSDCの質問を省き、案内の設定を変えずにほかの設定を保存します。後から変える場合は端末で `mcs setup features`（PATH未設定なら `~/.local/bin/mcs setup features`）を実行してください。[状態監視の説明](SDC_SELF_MONITORING.md)で内容を確認できます。

### 5-2. サービスの再同期（必要時のみ）

通常の初回導入では install.sh が cron/launchd を登録済みで、Slack・Discord を
使う場合は `init` が gateway を同期するため、この操作は不要。`--no-services` を使った場合、
または最終チェックが配置 drift・未登録を報告した場合だけ実行する。

外部通知を使わない場合と LINE WORKS を使う場合、`init` は gateway を起動しない。hermes cron の
定期収集は gateway が動いている間だけ実行されるため、`hermes gateway install` と
`hermes gateway start` を実行し、`hermes gateway status` に supervised が含まれることを確認する。

【実行】

```bash
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py services
```

【検証】cron/launchd/gateway が登録されたこと:

```bash
hermes cron list --all | grep -iE "mcs|llamacpp"
launchctl print gui/$(id -u) 2>/dev/null | grep -E "mcs|llamaserver" | head
hermes gateway status
```

1つ目には定期8件が出る（`backup.enabled=true` なら9件）。2つ目は抜粋で、MCS以外のLLMや復旧用の項目も出るため、件数の確認には使わない。3つ目には supervised が含まれる。

MCSが所有するlaunchdは、Path Aの既定で7件（`sdc.enabled=false` なら `local.mcs-sdc` を除く6件）。範囲と件数は次のループで確認する。`mcs setup check` は件数を表示せず、未導入・未読込などの異常だけを注意・問題として表示する:

```bash
for l in local.mcs-cmd local.mcs-int local.mcs-health ai.mcs.extract-drainer ai.mcs.extract-drainer-2 ai.mcs.extract-drainer-night local.mcs-sdc; do
  launchctl print "gui/$(id -u)/$l" >/dev/null 2>&1 && echo "読込済み: $l" || echo "未読込: $l"
done
```

LINE WORKSの通知はgatewayを通らないため、独立プロセスと公開Callback経路を別に
検証します。常駐用候補の生成・配置は[専用サービス手順](LINEWORKS.md#常駐サービスの候補を作る)。

### 5-3. Slack の手動設定（`init` を使わない場合のみ）

```bash
hermes config set plugins.entries.mcs-discord-commands.settings.slack_adapter_enabled true
```

`slack_team_id`・`slack_application_id`・`slack_channel_id`・`slack_allowed_user_ids`・`slack_profile`・
`project_ids`・`data_root`・`snapshot` も同様に設定する（INSTALLATION.md 付録B「MCS に必要な設定」参照）。

### 5-4. 必須条件の検証

【検証】`init` の自動チェックで exit 0・結果行
`設定確認: 正常 （問題0件、注意N件）` を確認する。設定・サービスを後から
直した場合だけ `~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py check`
を再実行する。

`check` の結果行は次の3種類ある。固定URLを使う構成では、2つ目の行が出ている間は初期設定が終わっていない。

| 結果行 | 終了コード | 意味 |
|---|---|---|
| `設定確認: 正常 （問題0件、注意N件）` | 0 | 動作を妨げる問題がない |
| `設定確認: 初期設定が残っています （問題0件、注意N件）` | 0 | 固定URLを使う構成で、薬局共有のMCSアカウントの確認、固定URLの有効化、テナント管理者の登録のどれかが済んでいない。`mcs setup accounts` を本人のターミナルで実行してもらう |
| `設定確認: 要修正 （問題N件、注意N件）` | 1 | 動作を妨げる問題がある。下の【失敗時】に従う |

`check --require-accounts` は、2つ目の状態も問題として数え、`要修正`（終了コード1）にする。Phase 7 の継続確認はこの指定で確認する。

【失敗時】`check` はエラーを優先度順（実行基盤 → config → マシン →
配置 drift）に並べ、最後に `動作を妨げる問題がN件あります。次の順で修正してください:` として
番号付きの要約と `対処:` 行を出す。**1 番から順に直して `check` を
再実行する**（上位の原因が下位のエラーを引き起こしていることがある）。
報告用の要約には `doctor` を使う — ローカルの読取りだけで範囲ごとの
状態と件数を出し、`check` は実行しない。`not_checked` は正常を意味せず、
終了コードは `blocked` の範囲があるときだけ 1（`check` が要修正 でも 0 に
なり得る）。`--probe llm` / `--probe services` で明示した範囲だけ追加確認する。
blocker 一覧と launchd agent の状態は `check` で確認する:

```bash
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py doctor
```

メッセージ別の対処は INSTALLATION.md §7-2。主なもの:

- 実行用Pythonが見つからない、または実行できない → `./install.sh` 再実行
  （stage 2 が venv を作り直す）→ `services`
- 定期実行からHermesを呼び出せない → 表示の
  `ln -s ... ~/.local/bin/hermes`
- 必須設定が不足している → `init` で再登録
- Keychainの登録内容を読み取れない → `security unlock-keychain` を
  ユーザーに依頼
- 常駐処理が導入済みなのに読み込まれていない → 表示の
  `mcs_setup.py services` を実行（1件だけ起動するときは、表示の個別の起動方法
  `launchctl bootstrap ...`）
- 配置済みのスクリプトが配布版と異なる → `services` 再実行
- 復旧監視が別の保存先を参照している → 正しい
  checkout で `./install.sh`（移動した場合。別 checkout が残っていれば
  `--force-repo` は【ユーザー確認】）
- `Hermesの接続サービスが常駐管理されていません` → `services` 再実行
- `AIサーバーの同時処理枠は{N}ですが、設定では3です` → plist の `-np 3` 確認

### 5-5. 動作確認

[専用Chromeとセッション確認](INSTALLATION.md#初回の専用chromeとセッション確認両モード共通)に従い、ユーザー端末の`mcs setup browser`で専用profile準備・本人ログイン・MCSセッションを確認し、初回収集は別状態で確認する。CDP応答だけで認証成功とせず、CDPもtoken cacheもない初回の`bootstrap_error`を自動再ログイン待ちだけで解消すると仮定しない。`manual_required:multi_user_host`は停止を保持し、専用OSユーザー追加だけで解決扱いしない。
実データの取得が承認済みの場合だけ、次の収集を実行する。外部通知を止める場合は、常駐処理の設定後にもPhase 2の停止状態を確認する。確認できなければ `--no-notify` を付けても収集しない。

常駐サービスを登録した導入（`--no-services` を付けていない導入）では、未登録の従来環境ならログインした時点で定期収集が始まる場合がある。テナントを登録したMacでは初回のログインだけでは始まらない。本人IDを確認できない場合や登録と一致しない場合は、収集・既読化・スタンプの処理が止まり、その回の収集処理からは失敗を通知しない。`mcs setup browser` で事業所の共有MCSアカウントの確認を終えると、初回収集をバックグラウンドで開始することがある。実際に収集が完了したかは別に確かめる。

定期収集は添付の取得と既読化を含む。既読化するのは、取得が完了し保存を確認できた患者だけである。ログインしてもらう前に、収集・添付の取得・既読化が始まることを利用者に説明し、了承を得る。了承が得られない場合はログインへ進まず、未完了として報告する。下の `run_check.py` は、この自動の収集とは別に、エージェントが確認のために手動で実行するものである。

固定URLを使わない構成でも、テナントを登録したMacでは共有MCSアカウントの確認まで行う。固定URLを使う場合は `mcs setup accounts` を開き、Phase 6の「6-3. 初期設定」に従う。既存のTailscale Serveの設定、管理者、職員権限は維持する。

手動で実行する `run_check.py` に添付の取得（`--download-files`）と既読化（`--mark-read`）を追加するのは、それぞれ承認済みの場合に限る。外部配信のテストは送信先と範囲を確認し、承認された場合だけ `--no-notify` を外して実行する。

【実行】

```bash
PY=~/.hermes/hermes-agent/venv/bin/python
"$PY" mcs/ingest/run_check.py --json --no-notify
"$PY" mcs/views/mcs_view.py status
```

【検証】`run_check` が exit 0 で終了し、`status` に患者・メッセージ
数が出る。外部配信をテストした場合は、新着投稿が通知先に届くことも本人に確認してもらう。

【失敗時】`data/mcs.log` の必要部分をローカルで確認し、状態・件数・
エラー分類だけを報告する。`session_expired`
なら `auto_login` の復旧を待つか INSTALLATION.md §7 の Keychain 節を案内。

## Phase 6 — Path B: スタンドアローン

Hermesなしで全MCS機能を使用する経路です。[STANDALONE.md](STANDALONE.md)と
INSTALLATION.md §B-1に従い、同じcheckoutから次を実行します。
Slack・Discordを新しく接続する場合は、先に[アプリと許可範囲の準備](STANDALONE.md#slackとdiscordの接続準備)を確認します。Path AのHermes用manifest・profile・gateway設定は使いません。

この経路では、エージェントが実行する操作と、本人がMacのターミナルで行う操作が分かれます。本人が行う操作を、エージェントが自分のシェルから代わりに実行することはできません。

| 手順 | 実行する人 | 内容 |
|---|---|---|
| 6-1 | 本人 | 固定URLを使う構成でTailscaleが未導入なら、ターミナルでTailscaleを導入する |
| 6-2 | エージェント | 事前確認と `install.sh` の実行 |
| 6-3 | 本人 | ターミナルで `~/.local/bin/mcs setup` を実行し、MCSのパスワードの入力、専用Chromeでのログイン、固定URLへの同意、パスキーの登録を済ませる |
| 6-4 | エージェント | 設定と常駐処理の確認。続けてPhase 7 |

本人がターミナルで6-2の導入から実行しても構いません。その場合は固定URLの質問で「1」（推奨）を選びます。導入の最後に表示される「続けて初期設定を始める（推奨）」を選ぶと、6-3まで続けて進みます。

### 6-1. 導入前の準備

固定URLを使う構成で、Phase 2の事前確認が「Tailscale は未導入です」と表示した場合は、本人にターミナルで次を実行してもらいます。Macの管理者パスワードを求められます。これとは別に、固定URLの有効化には6-3で管理者本人の同意が必要です。

```bash
brew install --cask tailscale-app
```

Tailscaleが導入済みの場合と、固定URLを使わない場合は、この手順は不要です。固定URLを使わない場合は、6-2の両方のコマンドに `--without-tailscale` を付けます。

### 6-2. 導入

以下は標準構成の例です。Phase 2で決めた導入オプションを使ってください。質問票を使った場合は、質問票が示す事前確認と導入の行を使います。同じ条件で事前確認に成功していれば、事前確認を繰り返す必要はありません。導入の承認を得たら、§0のとおり導入コマンドを単独で実行してください。

```bash
./install.sh --mode standalone --preflight
```

```bash
./install.sh --mode standalone
```

一時的な作業フォルダから導入する場合は、導入コマンドの先頭の `./install.sh` または `sh scripts/mcs install` だけを `python3 scripts/install_local.py` に置き換えます。導入オプションはすべて残し、導入後は表示された置き場所へ移動します（§0）。

【検証】終了コード0で、`ソフトの準備が完了しました。まだ利用開始前の初期設定が必要です。` と6段階の結果、`次にすること（上から順に）:` が表示されます。対話できないシェルでは固定URLの質問と、初期設定を始めるかどうかの質問は表示されません。`--no-services` を指定した場合を除き、この時点で常駐処理は登録済みです。事業所の共有MCSアカウントを確認するまで収集は始まりません。

【失敗時】§0の「install.sh が止まったときは」の段落に従います。メッセージ別の対処は INSTALLATION.md §7-1 にあります。この経路で起きやすいものは次のとおりです。

- `Tailscaleをインストールできませんでした` → 6-1を本人に実行してもらい、同じコマンドを再実行します。固定URLを後回しにする場合は `--without-tailscale` を付けて再実行します。
- `既存の MCS の処理または登録を検出しました` → 以前の導入で登録した常駐設定、Hermesの定期ジョブ、実行中のMCSの処理を、表示された場所で確認します。導入のコマンドとほかのコマンドを1回の実行にまとめていた場合は、単独で実行し直します。見つかった登録や処理の停止・削除は【ユーザー確認】。
- `既存の処理や登録との競合の有無を確認できません` → Hermesを使っていないMacにHermesのフォルダー（既定は `~/.hermes`）が残っている場合などに起きます。表示された説明を利用者に伝えます。フォルダーの移動は【ユーザー確認】。
- `/v1/models のモデル一覧を確認できません` → 表示されたログ（`~/.mcs/data/mcs.log`）で原因を確認します。引数やモデルの形式に対応していない旨のエラーが出ていれば、`brew upgrade llama.cpp` を実行してから再実行します。モデルの読み込みが間に合わないだけなら、表示のとおり `MCS_INSTALL_LLM_WAIT_SECONDS` で待つ秒数を指定して再実行します。

### 6-3. 初期設定

質問票に回答済みなら、[質問画面の案内](#質問画面の案内)に沿って本人がMacのターミナルで `--sections` を使います。初期設定をまだ保存しておらず、コマンドを控えていない場合は `~/.local/bin/mcs setup survey install` で質問票を開き直してください。導入方法の5問を省き、初期設定の手順だけを案内します。ソフトの再導入は不要です。

質問票を使わず、本人が初期設定の画面で機能を選ぶ場合は次を実行します。エージェントのシェルからは実行しません。パスワードの非表示入力、専用Chromeでのログインの確認、固定URLへの同意、パスキーの登録には、ターミナルでの本人の入力が必要です。

```bash
~/.local/bin/mcs setup
```

始めてもらう前に、次の3点を本人に伝えます。

- 新規導入で常駐サービスを使う場合、専用Chromeでログインし、ターミナルで事業所の共有MCSアカウントを確認すると定期収集が自動で始まります。固定URLを使わない場合も確認が必要です。定期収集は添付の取得と既読化を含みます（5-5の説明と同じ）。了承を得てから進めます。
- 他職種一覧に使う参加メンバーの事業所と職種の取得（`care_team_metadata`）は、初回も更新後も未設定ならオンです。質問票で保留しても、設定済みのオフや未設定時のオンは変わりません。本人IDを照合し、個人の部屋ごとに前回の試行から24時間以上あけて取得します。この取得では氏名や連絡先を保存しません。[取得しない場合](SETUP_QUESTIONNAIRE.md#他職種情報を取得しない場合)は、質問票からの設定か `2` の詳細設定でオフにし、初回ログイン前に反映を確認します。更新では予約・適用前にオフを確認します。
- 固定URLを使う構成では、最初の管理者本人のTailscaleアカウントと、本人が使うMacかiPhoneが必要です。

以下は初回に `1` を選ぶ場合です。インストーラー内で済ませた手順は繰り返しません。任意の項目への答え方は「質問画面の案内」のとおりです。

1. 「必要な項目だけ設定する」を選び、MCSのログインIDを入力します。初めて設定するときは、画面の案内に従って同じログインIDをもう一度入力します。新規導入でまちそいだけを使う場合は、通知先やBotの認証情報は不要です。
   保存前に内容を確認します。保存を選び、医薬品辞書について聞かれたら、[辞書の利用条件と照合の承認](#質問画面の案内)を本人に確認してもらいます。
2. MCSのパスワードを非表示の入力欄に入力します。空欄のまま進めるとパスワードは登録されず、設定確認が `キーチェーンに'mcs-adapter'が見つかりません` を問題として報告します。その場合は手順3へ進まずに終わるため、`~/.local/bin/mcs setup` をもう一度実行してパスワードを入力します。
3. 専用Chromeを開くかを尋ねられたら「1」を選びます。MCSにログインし、ターミナルに戻ってEnterを押します。「このアカウントは薬局共有のMCSアカウントですか？」と尋ねられたら、表示名と施設を本人に確かめてもらいます。この薬局の共有アカウントと確認できた場合だけ、本人が `y`（または `1`）を入力します。個人や別の薬局のアカウント、または不明な場合はEnterだけを押し、ここで止めます。本人IDを確認できない場合や登録と一致しない場合も、収集へ進みません。
   **共有アカウントを確認し、固定URLを使わない場合は、手順4と5を省いて6-4に進みます。** この構成でまちそいを開く方法は[LOCAL_CHAT.mdの「起動」](LOCAL_CHAT.md#起動)にあります。
4. **固定URLを初めて使う場合**は、配信元のMacで管理者本人がTailscaleにサインインします。MagicDNSとHTTPS証明書の設定、端末名とtailnetのDNS名が公開の証明書台帳に載ること、職員の閲覧・編集範囲を確認します。同意する場合だけ「1」を入力します。Enterだけでは有効になりません。本人が有効化を見送った場合は手順5を省き、初期設定は未完了と伝えます。後で `~/.local/bin/mcs setup accounts` から再開できます。
5. **固定URLを有効にした場合だけ**、最初の管理者がこのMacまたは同じTailscaleアカウントのiPhoneで氏名を登録し、パスキーを作成します。登録リンクやQRコードを会話へ転記しません。登録後に `~/.local/bin/mcs setup remote --url` で応答を確認し、本人に固定URLをブックマークしてもらいます。管理者の権限変更や共用PCの承認はこの手順には含みません。

中断した場合や、`3` で機能を選んで設定した場合は、本人のターミナルで必要な手順だけを続けます。

| 再開する内容 | コマンド |
|---|---|
| テナントの登録や基本設定の保存から（中断前と同じMCSログインIDを使う） | 質問票を使った場合は案内された `mcs setup init --sections` の行。それ以外は `~/.local/bin/mcs setup` |
| MCSへのログインだけ | `~/.local/bin/mcs setup browser` |
| MCSへのログイン、固定URL、管理者の登録 | `~/.local/bin/mcs setup accounts` |

<a id="noninteractive-shared-login"></a>
**初回に質問を省く場合**

新たにログインIDを決められるのは初回だけです。`--yes` は再入力を求めず、保存して登録が済むとテナント種別・事業所・共有MCSアカウントを変更できません。氏名・ログインID・パスワードはチャットで尋ねません。本人がターミナルで次の例を丸括弧ごと実行し、ログインIDを2回、続けてパスワードを非表示で入力します。IDが一致しない場合や空欄がある場合は、保存に進みません。入力した値は括弧内でのみ使います。

```bash
(
  set +x
  printf '事業所の共有MCSログインIDを入力してください\n'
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

パスワードを `MCS_SETUP_PASSWORD` で渡さない場合は手順2と同じ問題が報告されます。本人が基本設定の保存を確認してから先に進んでください。

`--yes` では共有アカウントの初回確認、固定URLの有効化、職員登録は済みません。固定URLを使う場合は `~/.local/bin/mcs setup accounts`、使わない場合は `~/.local/bin/mcs setup browser` で本人が確認を続けます。

固定URLを使う構成の `mcs setup accounts` は、入力を受け取れない実行では、登録が済んでいても終了コード1で終わります。登録が済んだかどうかは、6-4の `check --require-accounts` で確認します。

既存の外部通知を止める場合は、実データの収集前にPhase 2の停止状態をもう一度確認します。

### 6-4. 設定と常駐処理の確認

本人から6-3が終わったと連絡を受けたら、エージェントが次を実行します。2つ目は導入先のcheckoutのルートで実行します。

`--no-services` で定期処理の登録を省いた場合は、本人が登録と起動を承認したときだけ `~/.local/bin/mcs setup services` を実行します。登録を見送った場合は1つ目の設定確認までとし、常駐処理の稼働と初回収集は未確認と報告してください。2つ目と7-1の継続確認は登録して起動した後に行います。

```bash
~/.local/bin/mcs setup check --require-accounts
```

```bash
PY="$HOME/.mcs/venv/bin/python3"
"$PY" -m mcs_standalone status
```

【検証】1つ目が終了コード0で、結果行が `設定確認: 正常 （問題0件、注意N件）` であることを確認します。注意の内容は利用者に伝えます。

【失敗時】結果行が `設定確認: 要修正` の場合は、`問題:` の行と、末尾に並ぶ `対処:` に従います（5-4の【失敗時】と同じ）。この経路で多いものは次のとおりです。

- `配信元のMacで mcs setup accounts を実行してください。` で終わる問題 → 6-3の手順3から5のどれかが済んでいません。本人のターミナルで `~/.local/bin/mcs setup accounts` を実行してもらいます。本人が固定URLの有効化を見送った場合の扱いは、7-1の表にあります。
- `キーチェーンに'mcs-adapter'が見つかりません` → MCSのパスワードが未登録です。本人のターミナルで `~/.local/bin/mcs setup` を実行し、パスワードを入力してもらいます。
- 2つ目のコマンドが `failed ValueError` で終わる → 常駐処理が再起動中か、停止しています。1分ほど待って再実行し、続く場合は1つ目のコマンドの結果に従います。

Chromeは[両モード共通の初回準備](INSTALLATION.md#初回の専用chromeとセッション確認両モード共通)に従います。専用profile準備・本人ログイン・CDP稼働・MCSセッション・初回収集は別々に確認し、同節のPath A用Pythonではなく上の`$PY`を使います。収集・通知・既読化は承認した範囲でだけ確認します。

### 6-5. 承認と認証情報、Hermesからの移行

導入・外部配信・既読化の承認は§0の実行契約に従います。既に承認された範囲は
聞き直さず、MCSのログイン情報は本人に端末で入力してもらいます。通知先、操作できる人、対象プロジェクトは外部通知を使う場合に確認します。
Bot token等は端末の非表示入力に委ね、チャットやargvへ含めません。既存の秘密値は保持します。
`init --yes`も、§0-1で本人が準備した指定名の環境変数を認証情報登録の入力として使います。既存の保存値を優先し、必要な値が足りなければ新しい資格情報を保存せず停止します。実行時の`run`・`send`はroot配下の私有JSONを優先し、私有`.env`を互換経路として読むだけで、環境変数からトークンを推測しません。

SlackはBot/App token、DiscordはBot tokenを専用0600ファイルへ保存します。
LINE WORKSの認証は[専用手順](LINEWORKS.md)に従い、HTTPS Callbackはカード・操作を使う場合だけ設定します。
LINE WORKSのカード・操作では独立host内でアダプターが起動するため、同じ資格情報で別アダプターを常駐させません。文章だけの通知ではアダプターの常駐は不要です。

旧Hermes modeから移行する場合、`services`が旧manifest所有MCSジョブを停止します。
手動crontabなどmanifest外の既存経路は確認し、明示範囲内だけで停止してください。
独立hostは8定期ジョブ・3抽出worker・cmd/cmd_int取込を所有し、同じジョブを別途登録しません。

`check`の失敗は想定内として無視しません。モード・専用venv・scope・資格情報・常駐状態・
文書生成とのdriftを確認し、固定エラーコードで原因を報告します。
実MCS取得・通知・カード操作の検証は許可された対象だけで行い、未実施なら明記します。
Linuxのsystemd候補は実機適用・検証済みとは報告しません。

## Phase 7 — 導入後の継続確認と完了報告

### 7-1. 正常動作の継続確認

専用Chromeでの本人ログイン、薬局の共有アカウントの確認、必要な接続確認を終え、定期収集を登録して起動したら、AIエージェントのセッションを閉じずに次を実行する。Path A/Bのどちらでも同じコマンドでよい。

```bash
~/.local/bin/mcs setup postinstall
```

このコマンドは `check --require-accounts --offline` と `doctor --probe services --probe data --share` を最長10分、60秒間隔で繰り返し、連続2回正常なら exit 0 で終わる。収集の警告が時間切れ・先送り（初回取込の積み残し）だけなら正常と数える。

次の場合は「初回収集の完了待ち」と表示し、`mcs setup postinstall` の期限（既定で最長10分）まで修正依頼を作らずに待つ。待機中は正常と数えない。[常駐監視の警報](INSTALLATION.md#セッション失効keychain-状態の読み方)は別の仕組みで、初回の登録を待つ期限も異なる。

- 初回収集の記録がまだない（`data/health.json` 未作成など）。
- 未読の取得記録も収集の成功記録もなく、記録された失敗がないか、ログイン前や共有アカウントの確認前のもの（`session_expired`・`bootstrap_error`・`account_unverified`）に限られる。
- 警告に取得未完了の区分が含まれていても、確認が必要な理由がない。

**登録と異なるアカウント（`account_mismatch`）、閲覧権限の不足、通信障害は待機の対象外。** `account_unverified` と同時に記録された場合も待たない。収集の警告に自動では解消しない取得未完了の理由（`window_stalled` など）が含まれる場合は待たずに失敗とし、修正依頼にその理由コードを書く。

`services` は、Hermes 形態の macOS ではローカルAIの常駐なしなどの警告を合格扱いにし、standalone では本体の常駐ホストが未導入・停止中でも警告になるため正常だけを合格とする。失敗時は `~/.mcs/data/postinstall-watch/agent-repair-brief.md` に、秘密値を貼らずに修正へ戻るためのAIエージェント向け依頼を保存する。失敗が出た場合はセッションを閉じず、briefの失敗内容と `mcs setup check` の対処行に従って修正し、`mcs setup postinstall` を再実行する。修正が実データ・稼働サービス・外部送信へ及ぶ場合は、既存の明示承認の範囲だけで行う。

短く確認するときは `--once`、待つ時間や間隔は `--duration`・`--interval`・`--stable` で変えられる。exit 0 になるまでセットアップ完了とは報告しない。最長10分かかるため、エージェントのコマンド実行の時間制限がそれより短い場合は、制限を延ばすかバックグラウンドで実行する。

継続確認ではコマンドの出力を保存しません。失敗したときは、修正依頼に書かれた理由を読み、該当するコマンドで詳細を確認します。設定の確認は `~/.local/bin/mcs setup check --require-accounts --offline`、常駐サービスと収集の診断は `~/.local/bin/mcs doctor --probe services --probe data` です。`--offline` では外部サービスに問い合わせず、保存済みの結果を使います。

次の表の条件に当たる間は、修正を繰り返しても exit 0 にならない。当てはまる場合は修正を続けず、条件と選べる対応を利用者に報告して判断を待つ。表の対応で install.sh を再実行するときは、導入時に付けた `--mode` と `--no-*` も同じように付ける。`--no-*` は次回に引き継がれず、付けないと省略していた段階も実行される。

| 正常にならない条件 | 失敗する確認 | 対応 |
|---|---|---|
| 専用Chromeでのログインや共有アカウントの初回確認が未完了（`account_unverified` も対象。固定URLの有無を問わない） | `doctor`（表示は「初回収集の完了待ち」のまま期限になる。Path B では、ログインしないまま30分ほどたつか、定期収集が3回続けて失敗すると、`services` の失敗として「要修正」になる。このとき `~/.local/bin/mcs setup check --offline` の注意に `standalone_check_stalled` か `standalone_child_failing` が出る） | 本人が `~/.local/bin/mcs setup browser` を実行し、ターミナルで共有アカウントの確認を終える。Path B の `services` の注意は、確認後の定期収集が1回成功すると消える |
| 薬局の共有アカウントと一致しない（`account_mismatch`） | `doctor` | 待ち時間を延ばさず、本人が正しい共有アカウントを確かめ、`~/.local/bin/mcs setup browser` で確認をやり直す |
| 初回の収集がまだ終わっていない（薬局の共有アカウントを確認済みで、表示が「初回収集の完了待ち」のまま期限になった） | `doctor` | 修正はしない。時間を置いて再実行するか、`--duration 3600` のように待つ時間を延ばす（上限は3600秒） |
| 固定URLを使う構成で、薬局共有のMCSアカウントの確認、固定URLの有効化、テナント管理者の登録のどれかが済んでいない | `check` | 本人がターミナルで `~/.local/bin/mcs setup accounts` を実行する。本人が固定URLの有効化を見送り、使わないと決めた場合は、導入時の引数から `--with-tailscale` と初期設定前だけの `--defer-setup` を外す。`--mode` と、付けていれば `--no-llm`・`--no-services` などを残し、`--without-tailscale` を加えて install.sh を再実行する（固定URLと管理者の登録を求めなくなる）【ユーザー確認】 |
| Path B を `--no-recovery` で導入した（復旧監視の未導入が注意として残る） | `doctor` の `services` | `--no-recovery` を外して install.sh を再実行し、復旧監視を導入する。導入しない場合は、継続確認を未完了として報告する【ユーザー確認】 |
| Path B で、導入の段階4が「ポート8080の既存サーバーを保持」と表示した（ローカルAIの常駐設定なしが注意として残る） | `doctor` の `services` | そのサーバーを使い続ける場合は、`--no-llm` を付けて install.sh を再実行する（利用者が管理するサーバーとして記録され、この注意は出なくなる）【ユーザー確認】 |
| Path B を `--no-services` で導入し、常駐処理を登録していない | `doctor` の `services` | サービス起動の承認がある場合に `~/.local/bin/mcs setup services` を実行する |
| この Mac にほかのログインユーザーがあり、専用Chromeを開けない（`manual_required:multi_user_host`） | `doctor`（収集） | 施設の管理担当者に相談してもらう。ユーザーの削除や安全確認の解除で回避しない |

### 7-2. 外部AI送信の施設確認

新規導入で Jev・Anthropic・OpenAI を使う場合に行う。新しく導入した環境は確認待ちで始まり、キーを登録しても、この確認を記録するまで外部AIへ送信しない。外部AIを使わない場合や、確認記録の目印を作る前に導入した既存環境では不要。`status` の `external_transfer.state` が `pending` なら確認待ち、`acknowledged` なら記録済み、`not_required` なら不要、`unreadable` なら確認記録が読めない状態。`PY` には導入形態の Python を入れておく（Path A は Hermes の venv、Path B は `~/.mcs/venv/bin/python3`）:

```bash
"$PY" mcs/ops/mcs_compliance.py status
```

確認は初回収集（`run_check`）の後に行う。保存記録 `data/ledger.db` が無いうちは記録されず、その旨が表示される。

【ユーザー確認】施設の責任者に、次を確認してもらう。確認者の氏名・根拠・対象サービスは責任者本人の回答だけを使い、エージェントが作らない。

1. 送信先との契約で、入力が学習に使われず、保存期間と削除が定められていること
2. 外国にある第三者への提供の根拠（同意、または契約による体制整備）
3. 患者・利用者への周知

【実行】責任者が3点を確認したと回答した場合だけ、その回答の値で実行する（`--confirm-human` は人の確認を表す）。

```bash
"$PY" mcs/ops/mcs_compliance.py acknowledge --by "<確認者の氏名・役職>" \
  --reason "<確認した根拠>" --services "<サービス名>" --confirm-human
"$PY" mcs/ops/mcs_compliance.py status
```

`--services` は引用符付きの1つの引数として渡す。`<サービス名>` は、使う外部AIを `anthropic`・`openai`・`jev` から選んでカンマで区切った文字列（例: `anthropic,jev`）に置き換える。`<...>` の記号のまま実行するとシェルがリダイレクトとして解釈する。

【検証】`acknowledge` が終了コード0で、`outcome` が `applied`、`file_check` が `matched` の1行JSONを返す。記録に含めたサービスだけが施設確認のゲートを通る。実際の送信は、送信先・予算・設定の条件がそろった場合に限り行われる。`outcome` が `unknown`（終了コード1）か `busy`（終了コード3）のときは、表示された `command_id` を `--command-id` に指定して同じ内容で再実行する。それ以外（`rejected`、`file_check` が `matched` 以外など）は、同じ内容の再実行では解消しないことがあるため、表示を確かめて次の文書の条件に従う。詳細は[COMPLIANCE.md](COMPLIANCE.md#4-外部ai送信の施設確認新規導入)。責任者の回答が得られない間は記録せず、完了報告に未実施と書く。

### 7-3. 完了報告

セットアップ完了時に次の形式で報告する:

```text
【MCS セットアップ完了】
- 導入形態: A(hermes アドオン) / B(スタンドアロン)
- 事前チェック: install.sh --preflight = 導入を妨げる問題 0件 / 注意N件
- install.sh: 導入完了（runtime_modeと使用フラグ: …）
- 設定: ~/.mcs/config.json（notify_target=…、interactive=…）
- 秘密情報: Keychain mcs-adapter=登録済み / .env=設定済み
- LINE WORKS利用時: 認証ファイル=権限確認済み、独立プロセス=稼働/不要/未起動（standalone は host が起動）
- スケジュール: hermes cron=N件 / launchd=N件 / standalone host=稼働・未起動
- 検証: mcs_setup check = exit 0 / 警告N件（内容: …）
- 導入後の継続確認: mcs setup postinstall = exit 0（連続正常N回）/ 未完了（原因: …）
- 外部AI送信の施設確認: 記録済み（対象サービス: …）/ 外部AIを使わないため不要 / 未実施（責任者の回答待ち。確認までJev・Anthropic・OpenAIへは送信されない）
- 初回 run: 成功（messages=N, patients=N）/ 失敗（原因: …）
- 固定URLとテナント管理者の職員認証は確認済み／未完了／対象外
- 外部通知は使用しない／指定したサービスで受信確認済み／未確認
- 次の注意: Slack/Discord plugin更新はgateway、LINE WORKS更新は独立プロセスへ反映
```

未達項目があれば完了報告の末尾に「残タスク」として列挙する。
