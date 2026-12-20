# hermes-mcs

### MCSの連絡を、探せる記録と次の確認へ。

**MedicalCareStation（MCS）の記録を、自分のMacで収集・整理・検索。** MacやiPhoneで事業所の固定URLを開き、職員ごとのパスキーでログインします。**ケアボード**で患者の経過をたどり、訪問の予定・記録・報告を在宅台帳に残せます。Slack・Discord・LINE WORKSへの通知は任意です。

| 導入のメリット | 具体的に |
|---|---|
| 連絡を見落としにくくする | 新しい連絡と返信を患者ごとにたどれます |
| 次の担当を共有する | カードから確認・担当・タスクを記録できます |
| 経過をまとめて確かめる | 薬・症状・予定・添付OCRを出典付きで整理し、過去の原文へ戻れます |
| 在宅の記録と書類をまとめる | 訪問の予定・記録・計画・報告と在宅協力薬局の案件を、薬局の在宅台帳で扱えます |
| データを手元に置く | 基本保存先は自分のMacです。外部送信の境界は導入前に確認できます |

[画面を見る](#screens) · [ケアボード](#homecare) · [できること](#features) · [導入する](#quickstart) · [データの行き先](#data) · [対象版](#release)

> AIエージェントで導入・更新・復旧する場合は、最初に [docs/guides/AGENT_START.md](docs/guides/AGENT_START.md)（[raw](https://raw.githubusercontent.com/yusuketakuma/hermes-mcs/main/docs/guides/AGENT_START.md)）を読んでください。

<a name="screens"></a>

## 画面イメージ

[ケアボードと職員認証の使い方](docs/guides/LOCAL_CHAT.md)を先に確認できます。Slack・Discord・LINE WORKSの画面は、外部通知を追加した場合の例です。掲載画像の名前・投稿・数値はすべて架空です。

### Slack：通知から確認・担当・タスクまで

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

### Discord・LINE WORKS

![Discord通知カードの画面例](docs/screenshots/discord-card.png)

![Discordの返信スレッドの画面例](docs/screenshots/discord-thread.png)

Discordでも、カードとスレッドで同じ確認・担当・タスク操作を使えます。

![LINE WORKS通知：要約カード・原文・添付を連続投稿する画面例](docs/screenshots/lineworks-gallery/01-delivery.png)

![LINE WORKSの1:1トーク：タスク入力・確認・確定の画面例](docs/screenshots/lineworks-gallery/02-task-confirm.png)

![LINE WORKSの朝ブリーフ画面例](docs/screenshots/lineworks-gallery/03-morning-brief.png)

LINE WORKSでは共有トークルームへ連続投稿し、入力や確認は本人との1:1トークで行います。朝ブリーフは、通常通知先とは別に設定した専用トークルームへ届きます。

<a name="homecare"></a>

### ケアボードで訪問の予定と記録を管理する

ケアボードでは、訪問前の確認、当日予定、訪問後の記録、処方歴を扱います。台帳はこのMacの`data/homecare.db`に保存し、登録した職員の権限に応じて操作します。始め方は[台帳の使い方](docs/guides/LOCAL_CHAT.md#homecare)を参照してください。

「今日」には、確認の記録がない依頼と、未取得の投稿があるMCSの部屋を表示します。電話などMCSの外で済んだ対応も記録できます。

![患者の訪問時の情報](docs/screenshots/visit-pharmacy/01-visit-sheet.png)

訪問先・連絡先・次回の予定・前回の記録・直近の処方を確認できます。

![当日の訪問予定](docs/screenshots/visit-pharmacy/04-visits.png)

当日の予定を時刻順に確認し、訪問カードから患者情報へ戻れます。

![携帯画面の訪問予定](docs/screenshots/visit-pharmacy/05-mobile-visits.png)

スマートフォン幅でも訪問予定を確認できます。

![訪問記録の入力](docs/screenshots/visit-pharmacy/02-register.png)

患者ごとに連絡先や担当者を確認し、訪問記録を更新できます。

![処方歴の確認](docs/screenshots/visit-pharmacy/03-prescription.png)

処方日・医療機関・処方医ごとに薬剤の明細を確認できます。

![職員と権限の管理](docs/screenshots/visit-pharmacy/06-staff.png)

職員の資格・管理者権限・在籍状態を管理します。

Tailscaleに接続したiPhoneやMacから、ブックマークに保存した固定URLを開けます。事業所で承認した共用PCでは、[職員ごとにパスキーでログイン](docs/guides/LOCAL_CHAT.md#共用pcで職員を切り替える)し、自分の権限で台帳を編集できます。

![MCSタイムライン](docs/screenshots/visit-pharmacy/07-timeline.png)

保存済みの投稿を患者別にたどり、原文で確認できます。

### 運用確認

![ケアボードで患者の経過を確認する画面例](docs/screenshots/local-chat/01-patient-workspace.png)

ケアボードで患者ごとの記録と原資料を確認できます。

![初期設定と診断の画面例](docs/screenshots/setup-check.png)

初期設定と診断の状態を確認できます。

![signals-cliの候補表示](docs/screenshots/signals-cli.png)

![view-statusの処理状態表示](docs/screenshots/view-status.png)

処理候補、取得状況、待ち件数、費用の状態を、本文を出さない診断画面で確認できます。

<a name="features"></a>

## できること

| したいこと | hermes-mcsでできること |
|---|---|
| 新しい連絡を確認する | ケアボードで患者ごとに要約と原文を確認。希望すればSlack・DiscordのカードやLINE WORKSの連続投稿でも確認 |
| 急ぎと通常を分ける | 新規導入時の外部通知は既定でオフです。通知を有効にすると原則1件ずつ送ります。患者ごとのまとめを設定しても、緊急・未判定の投稿と自事業所宛て・宛先不明の依頼は即時に送ります |
| 患者ごとに経過をたどる | チャットの「処方・経過」で処方変更と測定値を見比べ、確認事項から元の投稿に戻れます。薬局機能がない場合は「経過」と表示します |
| 長い連絡の要点を読む | 薬・症状・依頼・バイタル・検査値を出典付きで整理 |
| 患者の記録をまとめて見る | 薬・最新バイタル・次回予定・未完了タスクなどを暫定集約 |
| 確認・担当を共有する | カードの確認・担当を記録し、設定時に押下した人を表示できます |
| タスクを進める | 内容・担当・期限・理由を確認してから登録し、対応中・完了を記録 |
| 添付を読む | 画像・PDFを保存し、有効化した環境ではOCR結果を出典付きで整理 |
| 運用を診断する | 失敗理由・待ち件数・処理時間・費用を本文なしで点検 |
| 今日の対応を締める | 確認が要る投稿を巡回で1件ずつ記録し、MCSの外で済んだ対応も手段と理由つきで残して、1日を締めます |
| 訪問を計画・記録する | 繰り返しの訪問・予定の確認・急な訪問の空き探し、構造化した訪問記録、医師・ケアマネジャーへの報告を台帳で扱います |
| 処方と計画を管理する | 電子処方せんの記録条件に沿って剤ごとに用法・用量を入力し、前回の処方との違いを確認できます。薬学的管理指導計画と計画書（確定前は「下書き」）も扱えます |
| 在宅協力薬局と連携する | 利用状態・代行案件・月次精算・実績報告を管理します。MCSの定型投稿は、職員が対応付けた部屋だけ患者情報や案件に反映し、共用の部屋や未確認の部屋では患者未確定の記録として保存します |
| 個人端末や共用PCから使う | [同じ固定URL](docs/guides/LOCAL_CHAT.md#固定urlとパスキーでログインする)から開き、職員の権限に応じて台帳を編集 |

詳しい操作は[利用者ガイド](docs/guides/USER_GUIDE.md)と[ケアボード](docs/guides/LOCAL_CHAT.md)、画面の根拠は[Slack画像の案内](docs/screenshots/slack-gallery/README.md)と[LINE WORKS画像の案内](docs/screenshots/lineworks-gallery/README.md)を参照してください。

<a name="quickstart"></a>

## 導入の流れ

macOS 13以降のMac（Apple silicon推奨）、Xcode Command Line Tools、Homebrew、約12GB以上の空き容量、利用権限のあるMCSアカウントが必要です。必要な空き容量はローカルモデルによって増えます。標準構成ではMCS単独で動かし、事業所のTailscale内でケアボードを使います。

```bash
git clone https://github.com/yusuketakuma/hermes-mcs.git
cd hermes-mcs
sh scripts/mcs install --mode standalone --preflight
sh scripts/mcs install --mode standalone
```

1. `--preflight` で導入を妨げる問題を0件にします。
2. 固定URLの選択は「1」（推奨）で進めます。MacにTailscaleがなければHomebrewで自動インストールします。「2」で後回しにできます。初期設定では「ケアボードだけで使う」を選び、専用ChromeでMCSへログインします。
3. 固定URLを使う場合は、配信元のMacでTailscaleに接続し、公開される端末名などを確認して固定URLを有効にします。最初のテナント管理者が個人端末で氏名とパスキーを登録します。中断したら `~/.local/bin/mcs setup accounts` で続けられます。登録後に `~/.local/bin/mcs setup remote --url` で表示した固定URLをブックマークします。
4. `~/.local/bin/mcs setup postinstall` で導入後の状態を確認します。

外部通知を追加する場合の推奨はSlackです。Discord・LINE WORKSは非推奨です（既存の接続は引き続き使えます）。通知先と操作を許可する範囲は `~/.local/bin/mcs setup` で設定します。更新時は既存の接続方法と通知設定を引き継ぎます。

詳しい手順は[初めての導入・更新](docs/guides/EASY_SETUP.md)と[導入ガイド](docs/guides/INSTALLATION.md)へ。Hermesを使わない構成は[スタンドアローン](docs/guides/STANDALONE.md)、LINE WORKSは[接続ガイド](docs/guides/LINEWORKS.md)、更新・復旧は[UPGRADE_AGENT](docs/guides/UPGRADE_AGENT.md)を参照してください。AIエージェントに任せる場合は[AGENT_START](docs/guides/AGENT_START.md)を最初に読ませてください。

<a name="data"></a>

## データの行き先と安全

| 確認する境界 | 内容 |
|---|---|
| 保存先 | 投稿・患者情報とローカルAIによる整理結果は、このMacのSQLiteへ保存します。添付の実体は、MCS保存領域の`data/attachments/`へファイルとして保存します。SQLiteへ保存するのは`local_path`などの管理情報です。通常のSQLiteコピーには添付実体が含まれませんが、暗号化外部バックアップのformat v3では、検証済みの添付実体も暗号化して含めます。 |
| 通知先と画面 | 通知を有効にすると、患者名・本文・要約・対象添付がSlack・Discord・LINE WORKSへ送られます。端末のロック画面にも患者名や本文が表示され得るため、通知プレビュー設定と閲覧権限を確認してください。 |
| 外部AI | 外部AIは任意です。TypeSafe Jev、Anthropic、OpenAIへは、患者名を含み得る本文や文脈を匿名化なしで送ります。MCS投稿の処理では、新規導入では施設の確認記録に含めたサービスだけを利用します。確認制度導入前の既存環境では、確認記録がなくてもキーと設定に応じて自動利用します。AnthropicまたはOpenAIの送信が有効で、期間予算か、全体と提供元別の日額・月額の費用上限がある間は、保存済み投稿の再抽出と意味解析の未処理分も既定で送ります（意味解析は`semantic.judge=local`の間は送りません）。送信を止めるには `~/.local/bin/mcs cloud-llm stop --confirm-human --reason '停止理由'` を実行します。`provider`が`auto`のときは、新しい処理を使える提供元へ振り分け、認証・支払いの停止、提供元ごとの上限、一時的な障害ではもう一方へ切り替えます。合計の上限は共通です。在宅台帳の推論はローカルが既定です。所有者の決定によりAPIキー登録済みのクラウドも使えますが、電話番号・住所の番地以下・連絡先のメモ・入り方のメモ・NSIPS由来の処方は送りません。対象・費用・停止条件は[クラウドLLM設定](docs/guides/CLOUD_LLM.md)で管理します。 |
| Tailscaleからの接続 | 直接接続では、接続元の端末と職員の両方を確認します。共用PCには管理者の承認と本人のパスキーが必要です。台帳の書き込みではOriginとCSRFトークンも確認します。証明書の発行時に端末名とtailnetのDNS名が公開の証明書台帳に記録されるため、端末名に患者名や秘密情報を入れないでください。 |
| 人の承認 | 依頼の登録・更新やアラートの却下は職員が確認して実行します。ケアボードでは許可された職員がスタンプを押すと、確認画面を挟まずMCSへ送信・切替・取消を行います。いずれも承認記録を残します。外部AIの施設確認が必要なMCS投稿処理では、確認記録に含めたサービスだけへ送信します。MCSへの依頼投稿を自動化しません。 |
| 暫定集約 | 患者情報とアラートは取得済み記録からの暫定集約です。確定した処方一覧ではなく、記録がないことを「対応していない」「情報がない」と断定しません。 |
| 既読化 | 患者単位の既読化は、取得完了・DB保存・snapshot timestampを条件にします。返信は原則として本文を補完してから既読化します。ただし、保存済み抜粋の取得が再試行上限に達した場合は既読化を進めます。確認後に届いた返信も既読になる場合があります。 |

詳細な安全境界は[SECURITY.md](SECURITY.md)、法令・ガイドライン対応は[COMPLIANCE](docs/guides/COMPLIANCE.md)を確認してください。

<a name="release"></a>

## 対象版とリリース情報

<!-- BEGIN GENERATED:release -->

対象版 **v1.5.0**。[今回の変更と更新時の注意](docs/releases/v1.5.0/changelog-1.5.0.md) · [全変更履歴](CHANGELOG.md) · [GitHub Releases](https://github.com/yusuketakuma/hermes-mcs/releases)

<!-- END GENERATED:release -->

<a name="docs"></a>

## ドキュメント

| 読む目的 | 文書 |
|---|---|
| 使い方・画面・データの読み方 | [利用者ガイド](docs/guides/USER_GUIDE.md) |
| 自分の端末や共用PCから使う | [ケアボードと職員認証](docs/guides/LOCAL_CHAT.md) |
| 導入・接続・設定 | [初めての導入](docs/guides/EASY_SETUP.md) · [導入ガイド](docs/guides/INSTALLATION.md) · [スタンドアローン](docs/guides/STANDALONE.md) · [LINE WORKS](docs/guides/LINEWORKS.md) |
| AIエージェントによる導入・更新 | [AGENT_START](docs/guides/AGENT_START.md) · [SETUP_AGENT](docs/guides/SETUP_AGENT.md) · [UPGRADE_AGENT](docs/guides/UPGRADE_AGENT.md) |
| 安全・外部送信・法令対応 | [SECURITY](SECURITY.md) · [COMPLIANCE](docs/guides/COMPLIANCE.md) · [クラウドLLM](docs/guides/CLOUD_LLM.md) |
| 更新・バックアップ・復旧 | [ライフサイクル仕様](docs/specs/lifecycle-spec.md) · [鍵の保管と復元](docs/guides/BACKUP.md) |
| 開発・リリース | [開発リファレンス](docs/development/DEVELOPMENT.md) · [リリースノート規則](docs/development/RELEASE_NOTES.md) · [README運用](docs/development/README_MAINTENANCE.md) |

目的別の全体索引は[文書を探す](docs/README.md)を参照してください。

## ライセンス

Proprietary — All Rights Reserved。利用者・導入先・用途・改変や再配布の可否は書面の個別契約に従います（[LICENSE](LICENSE)）。
