## [1.5.0] — 2026-12-21

**ケアボードで患者ごとのチャット、処方の変化、訪問記録をまとめて確認**

ケアボードを開くと、閲覧できる患者の新着投稿が並びます。台帳の患者と照合できた個人の部屋では、処方の変更、測定値、申し送りを見比べ、そのまま元の投稿に戻れます。薬局機能を使う事業所では、処方の入力から訪問記録、報告書の作成までを同じ台帳で扱えます。

| これまで | v1.5.0 | 利用者のメリット |
| --- | --- | --- |
| 患者の部屋を開いて投稿を追う | 新着から患者の列を開き、確認事項と出典を並べる | 服薬状況や依頼を確認するときに、投稿を探し直す手間が減ります |
| 薬ごとに処方内容を確かめる | 用法・日数・服用期間などが同じ薬を剤ごとにまとめ、同じ処方元の前回の定期処方と比較 | 追加された薬、今回記載のない薬、分量の変更を確認できます |
| 訪問予定と報告書の材料を別々に確認する | 訪問前の確認、実績、報告書、1日の締めを台帳で管理 | 外出先で記録を残し、申し送りに使えます |

> **更新前にご確認ください**
>
> - **外部AIを利用中の事業所**では、送信を許可し、下記の費用上限を設定していると、保存済みの投稿も既定で再処理の送信対象になります。患者名を含む本文が対象です。旧版で再抽出を `none` にした場合も、送信したくないときは更新前に `mcs cloud-llm stop --confirm-human --reason '停止理由'` で止めてください。結果が `outcome=applied`、`control=paused` であることを確認します。再開前の設定は「更新時の注意」に記載しています。
> - **先行版で直接HTTPSを設定済みの事業所**では、常駐画面の再起動後、個人端末から職員の権限で台帳を編集できます。登録済みの本人のログインは元の期限まで有効です。職員画面で不要な端末をサインアウトしてください。閲覧だけにする手順は「更新時の注意」にあります。
> - **閲覧できる部屋を制限している事業所**では、患者別画面や薬局の確認一覧で見える範囲が変わります。対象の部屋と患者の対応付けを確認し、更新後はケアボードを読み直してください。設定の変更履歴とシステム通知の保留一覧は管理者のみ閲覧できます。
> - **運用通知を受け取る事業所**では、稼働警告やバックアップの控えを送る宛先 `notify_system_target` を確認してください。未設定の場合、患者の通知先には代わりに送りません。
> - **意味解析で `fact_source=canonical` を使っている事業所**では、承認を更新するまで意味解析が止まります。新しい判定規則での品質を確認してから承認してください。
> - **在宅台帳を利用中の事業所**では、台帳と添付ファイルのバックアップを確認してください。初回接続時に台帳を移行します。旧版に戻すには、台帳を別途復元する必要があり、更新後に書き込んだ記録は更新前のバックアップには含まれません。

[変更ごとの説明と更新時の注意](https://github.com/yusuketakuma/hermes-mcs/blob/v1.5.0/docs/releases/v1.5.0/changes-1.5.0.md)には、開発中に変更した仕様も収録しています。今回の設定と手順は以下をご覧ください。

### 新機能

- **患者の経過をチャットの横で確認**
  同じカルテの医療者側と患者側の投稿を一つの列で読めます。「処方・経過」の時系列に、処方の変更と日付を確かめられた本人の測定値を表示します。残薬や服薬、副作用の申告、依頼や返答は「確認事項」から原文を開けます。薬局機能を使わない場合は「経過」と表示します。

- **電子処方せんの記録条件に沿って用法・用量を入力**
  新規登録には幅700px以上の画面を使います。薬を選ぶと医薬品マスターの単位が入ります。候補にない薬はコード種別と薬品コードが必要です。剤内の「薬品を追加」か Shift+Enter で薬を追加できます。内服は1日量、頓服は1回量、外用・内服滴剤・注射・医療材料・不明は総量を記録します。旧形式の用法・用量は、処方を訂正するときや下書きから登録するときに入力し直してください。国のシステムでの発行や同システムへの送信には対応していません。

- **患者情報、職員間の連絡、訪問予定を一か所で管理**
  書き込み可能なケアボードでは、閲覧範囲内のMCSの記録から、カルテIDと氏名を確認できた患者を自動登録します。手入力で登録された未連携の同名患者がいる場合などは保留します。患者の状態や希望、連絡先、保険、関係機関、資料を記録し、連絡から担当者と期限を決めてタスクを作れます。

- **訪問の実績と報告書の管理**
  訪問の種類、実際の開始・終了時刻を記録し、月ごとに算定対象の回数を確認できます。算定の可否は職員が判断します。医師やケアマネジャー宛ての報告書を作成・確定し、渡した日と方法を記録できます。相手への送信は行いません。

- **在宅協力薬局の代行案件と月次精算**
  薬局機能と台帳がある場合、MCSの定型投稿から連携状況を取り込みます。職員が患者と対応付けた部屋だけで患者情報や案件に反映し、共用の部屋や未確認の部屋からの記録は患者未確定のまま残します。

- **同じ患者の処方から下書きを作成**
  同じ患者の履歴から処方を選ぶと、処方日と服用期間を空欄にした下書きを作れます。元の記録は変わりません。薬歴や申し送りには、処方の全体、前回との違い、選んだ1行をコピーできます。

#### 開発時の変更履歴（以下は旧仕様です）

> **公開版では別の患者へ処方を複製できません。** 患者の取り違えで取り消した処方は再利用できません。正しい患者を選び、新規に登録してください。

- **処方の内容を文字で写せるようにし、どの処方からでも下書きを作れるようにする**
  処方の内容を「全体」「前回との違い」「1行だけ」の3つの書式で文字として写せるようになりました（薬歴・申し送り・連絡文への打ち直しが要らなくなります）。写した事実は出力の記録に残り、文字そのものは記録に入りません。写す文字の先頭には「患者名」の行が入ります。履歴のどの処方からでも交付日の空いた下書きを開け、保存を押すまで台帳は変わりません。患者の取り違えで取り消した処方は、元と先の患者の氏名を並べて確かめてから、正しい患者への下書きを開けます。

### 改善

- **チャットと患者画面の待ち時間を短縮**
  一覧や患者の概要を先に表示し、詳細がそろうまで読み込み中の箇所を示します。患者を切り替えた後に、前の患者の応答で表示が上書きされるのを防ぎます。原文は必要なときに開けます。

- **薬の候補を絞り込みやすく**
  薬品名の入力が止まってから検索を始めるまでの待ち時間を300ミリ秒から120ミリ秒に短縮しました。日本語の変換中は検索せず、確定してから候補を探します。採用薬と最近使った薬を優先し、表示上区別できない同名薬は候補の上限を超えた分まで照合します。識別できない候補はそのまま選べません。

- **外部AIの振り分けとローカルAIの復旧**
  `provider=auto` のときは新しい処理を提供元に振り分け、提供元別の上限や一時的な障害に応じて切り替えます。費用の合計上限は共通です。Strataの選択記録と稼働モデルのずれを環境診断で確認でき、自動比較の中断後は開始時のモデルに戻せます。

#### 開発時の変更履歴（公開版の通常生成は GPT-6 Luna、品質修復は GPT-6.2 Sol）

- **OpenAIの患者コンテキスト・品質修復の既定モデルを GPT-6.2 Sol に変更**
  OpenAIで患者コンテキストを作る処理（medium）と品質確認で必要になった修復（high）の既定モデルを gpt-6.1-sol から gpt-6.2-sol に変えます。料金は同じ（入力 $2・出力 $10 / 100万トークン、272K超は入力2倍・出力1.5倍）で、公式の GPT-6.2 Sol ページで2026-12-14に確認しました。再抽出・意味解析の gpt-6-luna、Anthropicのモデルは変わりません。費用上限（合計・提供元別）も変えません。その後の変更で、患者コンテキストの通常生成の既定は gpt-6-luna（luna-medium）になり、gpt-6.2-sol は品質修復の既定として残ります。

### 不具合修正

- **セキュリティ：ケアボードと薬局の一覧で閲覧範囲を確認**
  読み取り処理ごとに、どの患者の情報を返すかを明示します。閲覧できる部屋を絞ったときは、範囲外の部屋から台帳の患者をたどれません。薬局の確認一覧や代行案件の一覧では、範囲外の患者の行を除きます。患者を指定した用法検索でも閲覧範囲を確認します。

- **セキュリティ：MCSの添付と管理者向け履歴の保護**
  添付ファイルを開くたびに、閲覧権限、保存先、サイズ、内容の一致を確認します。権限を失った部屋の添付や保存期限を過ぎた添付は開けません。閲覧範囲外の添付があるかどうかは、応答番号からも判別できません。設定の変更履歴とシステム通知の保留一覧は管理者だけが確認できます。

- **配達履歴が増えると通知カードの巡回が遅くなる問題**
  巡回や外部対応の記録は、カードに表示する投稿の分をまとめて取得します。本文や添付の配達を確かめるときは、対象のカードに絞って履歴を調べます。

- **個人端末でログインに戻ったときのパスキーエラー**
  本人確認の開始前に通信が切れた場合や、別のタブでログイン済みの場合に、サーバーで個人端末のログイン状態を確認し直します。期限切れ、ログアウト済み、共用PCのロック時には本人確認が必要です。

- **処方の複製と照合**
  同じ薬剤コードでも、別規格を選び直した場合は入力済みの用量を再確認します。薬品名の数字の区切りを保ち、比較表で規格の違いを見落としにくくしました。

- **測定日の取り違えと訂正前の値の表示**
  「受診日の前日」などの記述で、受診日を測定日にする誤りを修正しました。同じ文や直後の文で訂正された値を要約や比較から外します。測定表で血圧の上下や単位、出典の部屋を区別できます。

- **事業所内の連絡への返信とタスクの経過メモの二重送信・下書き消失**
  送信結果がわからない場合は、同じ内容で再送できるときだけ再送を案内します。確認が必要なときは、下書きを残して記録を読み直せます。

- **分割した要約を再開するときの取り違え**
  保存済みの回答と入力、処理の世代、精算記録を照合します。ローカル処理に切り替えたときは、置換対象のクラウド回答を要約に混ぜません。

### 動作・設定の変更

- **新規導入の標準画面はケアボード**
  外部通知は任意です。ケアボード内の通知は既定で有効、ブラウザのOS通知は既定で無効です。新規にSlackやDiscordを連携すると、既定で収集済みの全患者が対象です。既存の限定設定は維持します。

- **個人端末と共用PCでの職員ログイン**
  直接HTTPSを使う場合は、Tailscale専用のIPアドレスの8443番ポートを使い、証明書の公開記録に端末名・DNS名が載ることへの同意が必要です。個人端末では、ログイン保持を選ぶと最長14日間有効です。管理者が承認した共用PCでは職員ごとにパスキーで本人確認し、無操作5分でロックします。ログインは最長8時間です。

- **スタンプはボタンを押すとMCSに送信**
  書き込みが有効で、操作を許可された職員が対象投稿でスタンプの画像か名前を押すと、確認画面を挟まず共有のMCSアカウントから送信します。別のスタンプで切り替え、選択中のスタンプをもう一度押すと取り消します。「受理」は送信待ちです。結果不明のときは再送せず、「更新」で確かめてください。操作者と操作内容を記録します。

- **保存済み投稿の再抽出と意味解析の未処理分を費用上限の範囲で既定でクラウドへ送る**
  AnthropicまたはOpenAIの送信が有効な導入先では、期間予算か、全体と提供元別の日額・月額上限がある間、保存済み投稿の再抽出と意味解析の未処理分でも患者名を含む投稿本文を既定で外部APIへ送ります（従来は終了日時を設定した間だけ）。施設確認・対象患者・cloud-llm stop・費用上限の条件は従来どおりです。止めるには `mcs cloud-llm budget --reextract-backlog-until none --semantic-backlog-until none` か、`mcs cloud-llm stop --confirm-human --reason '<理由>'` を使います。

### 更新時の注意

- 更新後はケアボードを読み直してください。閲覧範囲を絞っていて薬局の確認一覧に患者が見当たらない場合は、患者と部屋の対応付け、閲覧を許可した部屋を確認してください。部屋との対応付けがない患者は、範囲を絞った一覧に表示されません。

- LINE WORKSのカードやボタンを使うとき、独立アダプターを再起動するのはHermes連携の場合です。単独運用ではホストが起動するため、別に常駐させないでください。文章のみの通知には常駐は不要です。

- 次の手順で両方の項目を `none` にすると、保存済み投稿の再処理に伴う送信だけが止まります。`resume` は全提供元の停止を解除するため、患者コンテキストなどの送信は再開する場合があります。外部AIを使わない場合は停止を続けてください。

- 共通の操作：反映には Hermes gateway と worker（standalone では常駐処理）とローカル画面（local chat）の常駐プロセスの再起動が要ります。LINE WORKS を使う場合は独立アダプターも再起動してください。standalone の既存環境では、`mcs update` の計画に表示される再導入を確認してから実行してください。homecare.db の移行は初回アクセス時に自動で実行されます。意味解析の候補指紋が変わるため、fact_source=canonical の環境では承認の更新が、shadow では新しい候補での再確認が要ります。以下は変更ごとの注意です。

- 閲覧専用を使うときは `mcs setup remote --my-devices` または `mcs setup remote --read-only` を使います。すでに個人用HTTPS（`--tailnet-https`）を設定している場合は、先に `mcs setup remote --off` で止めてから、Unixソケットへの転送に対応した環境で閲覧専用の転送方式を設定し直してください。

- 設定の変更なしで更新後から送ります。対象は reextract_backlog_until・semantic_backlog_until の項目がなく、期間予算を持つか、全体の日額・月額上限に加えて送信先の提供元別上限（provider_budgets）を持つ導入先（provider=auto では provider_order の全提供元、提供元を固定した場合はその提供元だけ）です。旧版の --reextract-backlog-until none は項目を削除するため、更新前に止めていた導入先も送ります。再抽出と意味解析は、それぞれの終了日時の項目で個別に判定します。意味解析は semantic.judge=local の間は送りません。送らない場合は、更新前に `mcs cloud-llm stop --confirm-human --reason '<理由>'` で止め、更新後の版で `mcs cloud-llm budget --reextract-backlog-until none --semantic-backlog-until none` を実行し、設定を確かめてから `mcs cloud-llm resume --confirm-human --reason '<理由>'` で再開してください。候補指紋が変わるため、fact_source=canonical の環境では承認を更新するまで意味解析が止まります。

- 投稿の抽出と意味解析の規則が変わるため、記録を再処理します。測定値の判定も変わるため、患者集計を再計算します。`shadow` では以前の結果や品質確認の合格記録を新しい版に引き継ぎません。患者情報の通常生成は Anthropic では Haiku 5.5、OpenAI では GPT-6 Luna が既定です。品質確認で必要な修復には、それぞれ Sonnet 5.5、GPT-6.2 Sol を使います。

- 単独運用でSlack・Discordのどちらか一方を使い、以前に `--plugin-project-ids` で対象を絞った場合は、`project_ids_auto` を確認してください。`true` のままなら、更新後に `mcs setup init --plugin-project-ids <従来のID一覧>` を実行し、設定し直してください。更新だけでは閲覧・操作の範囲は狭まりません。

- 緊急時の再通知を `urgency_escalation.mode=on` にしていると、ケアボードにも緊急の投稿と自事業所宛ての依頼を再通知します。

- v1.4.3に戻すときは、バックアップを取り、書き込みを行う常駐処理をすべて停止します。所有者の承認を得たうえで、v1.5.0の環境で `python3 mcs/ops/mcs_artifact_compress.py --decode --apply --confirm-human --reason '理由'` を実行します。続いて `--decode` だけで試行し、対象6種類の圧縮行がすべて0件になってから旧版を起動します。台帳と添付の復旧は[更新ガイド](https://github.com/yusuketakuma/hermes-mcs/blob/v1.5.0/docs/guides/UPGRADE_AGENT.md)を参照してください。

- 同梱の医薬品マスターは2026年12月14日版です。同梱だけで運用中の医薬品辞書を切り替えることはありません。辞書の変換、承認、有効化は別の操作です。

### 技術詳細

<details>
<summary>技術詳細・根拠を表示</summary>

#### 期限付きの患者集約と通知カードの走査を改善し、派生処理と通知の計時を追加

- 患者集約の詳細走査で未確認となった対象と、同時に別の接続が書き込んだ場合の再検査の扱いは維持します。
- 同じ失効済み集約が時間切れを繰り返しても後続の候補に順番が回るように、再構築順を詳細走査の再開位置から独立させます。旧形式の走査カーソルをそのまま読み、最初の再構築は従来の順を使います。
- 実行結果の stage_elapsed_s に derive_work_deadline、derive_rule_scope、derive_input_fingerprint、derive_medication_setup、derive_rollup_selection を記録します。
- data/health_watch_status.json の auto_repair.drain_elapsed_s は、自動修復の処理を開始した回にだけ記録します。自動修復の再開位置を管理するファイルの形式は変わりません。
- data/health.json の notify.incomplete_parts.observation.elapsed_s は集計が正常に終わった回にも記録します。
- 実行ログのコマンド処理結果には、カード見回りの書込みトランザクションが確定した回ごとに command_card_sweeps を記録します。保持時間に後続のファイル公開は含みません。
- 通知カードの見回りで表示対象の外部解析鍵の有無は1回だけ確認します。添付のない投稿では添付解析用の設定を読みません。
- 抽出結果や事実がまだ artifact として保存されていない投稿では、同じ読取り範囲内で抽出・事実 artifact の不在が確かめられた種類の再確認を省きます。抽出結果のない投稿だけの範囲では、薬剤注釈の状態確認を省きます。
- 根拠: mcs/patients/rollup_scan.py、mcs/medications/drug_map.py、mcs/ingest/run_derive.py、mcs/notify/notify_auto_repair.py、mcs/ingest/health_report.py、mcs/notify/notify_card_maintenance.py、mcs/notify/notify_cmds.py、mcs/ingest/run_command_modes.py、mcs/core/extraction_predicates.py、mcs/core/mcs_queries.py、mcs/notify/notify_card_renders.py、mcs/notify/notify_render_ocr.py、mcs/views/structured_view.py

#### 隔回で検出される患者集約の再構築順を保持

- 詳細走査の再開位置とは別に再構築候補の待ち順を保存します。その回に先頭となった候補は順番を譲り、次に検出された回では未処理の候補の後ろに入ります。
- 根拠: mcs/patients/rollup_scan.py

#### 運用通知の送り先を明示し、通知対象の意味チェックの停滞を区別

- 通常の運用通知（バックアップの控えを含む）と独立モードの復旧用コピーは、運用通知の送り先が未設定の場合は送信しません。送信が始まっていないことを確認できる通常の運用通知は、未設定を送信失敗として記録せず、再試行もしません。Hermesモードの復旧用コピーは引き続き local に出力します。
- 既存の semantic_backlog_stalled はそのまま残し、通知対象に限り6時間以上処理が止まっていると semantic_user_facing_backlog_stalled を表示します。
- 根拠: #847、mcs/notify/notify_sender.py、mcs/ingest/backlog_health.py

#### 文書だけのPRがmerge-gateで止まる問題を修正

- merge-gate の skip 判定は ci/ci_scope.py の is_doc_path と同じ文書集合（ルートの *.md と LICENSE*、docs/** の .md・.png・.svg・.jpg・.jpeg、changes/**、.github/ISSUE_TEMPLATE/**）を使う。文書の削除・改名は従来どおり full CI を要求する。
- 自動マージの条件は狭いまま変えず、文書だけのPRがその基準を外れるときは「要人間承認」として merge-ready を成功にしない。docs/specs・changes/・LICENSE・jpg 画像だけのPRは、skip が証拠として認められても Dots の承認だけではマージされず、人が確かめてマージする。コードと混ざったPRは従来どおりの経路。
- full-ci ラベルを付けたPRでは、以前の docs scope run の skip を証拠にしない従来の動作を維持する。
- 根拠: ci/agent_control.py、tests/meta/test_agent_control.py、docs/development/AUTOMATION.md

#### 患者コンテキスト走査枠の定義場所を整理

- cloud_backlog_codes.py は patient_context_schedule.py を import せず、core の patient_context_scan_limits.py から走査枠を読みます。LLM の観測コードが患者側の予定表へ逆依存しないようにしました。
- patient_context_refresh_selection.py も同じ共有定義を使うため、実際の走査枠とワーカーが記録する集計の上限が別々にずれません。
- 上限は CANDIDATE_LIMIT=64・ROLE_SKIP_LIMIT=64 のままです。患者を選ぶ順序、再試行の間隔、保存形式は変更していません。
- 候補指紋の計算では patient_context_scan_limits.py 自体を対象に入れ、上限値が変わると指紋が変わることをテストで固定しています。常駐ワーカーの起動時検証でも同じファイルを確認します。
- 根拠: mcs/core/patient_context_scan_limits.py、mcs/llm/cloud_backlog_codes.py、mcs/patients/patient_context_refresh_selection.py、mcs/patients/patient_context_schedule.py、mcs/extract/llm/extract_llm_source_contract.py、mcs/semantic/semantic_candidate.py、tests/semantic/test_split_source_contract.py

#### 意味解析の観測で使われていない内部関数を削除

- mcs/ops/semantic_observe.py の未使用の _finite_nonnegative を削除する。math は同じファイルのほかの検査で使うため残す。
- 根拠: mcs/ops/semantic_observe.py

#### 在宅記録で使われていない職員存在確認の内部関数を削除

- mcs/homecare/core/homecare_records.py の未使用の any_staff を削除する。
- 根拠: mcs/homecare/core/homecare_records.py

#### 不在期間と取り消す訪問予定を分けて確認できます

- 最終日を含む期間と、最終日が未定のときに対象となる範囲を表示します。取り消した履歴は不在期間ごとに確認できます。
- 確認の後に不在期間や処理対象が変わっていた場合は、一部だけを変更せずに処理を止めます。戻せない予定は日付と理由を示します。
- 取り消しの履歴を取得できない場合も、不在期間の記録と再読み込みの操作を表示します。
- 根拠: mcs/views/local_chat/absences.js、mcs/homecare/core/homecare_absences.py、mcs/homecare/core/homecare_visit_batches.py、tests/homecare/test_homecare_batches.py

#### 端末の追加時は設定を変えずに固定URLを確認できるようにする

- 固定URLが未設定の場合だけ、職員が台帳を編集できる常駐画面を起動するかどうかを尋ねます。この質問の既定を「いいえ」に変えました。初めて設定するときは「はい」を選んでください。設定済みのURLを確認する質問は、これまでどおりEnterで進めます。
- 職員IDの入力を誤ったときは、その場で通知します。職員がいない台帳でIDを指定したときは、最初の管理者の登録リンクを発行しません。端末名が違うときや固定URLが未設定のときは、接続先を表示せず確認方法を案内します。
- 閲覧・編集の権限、職員認証、登録リンクの有効期間と使用回数は変わりません。
- 根拠: mcs/ops/setup/account_setup.py、mcs/ops/mcs_setup.py、mcs/ops/setup/remote_access_setup.py、docs/guides/EASY_SETUP.md、docs/guides/LOCAL_CHAT.md、tests/ops/test_account_setup.py、tests/ops/test_remote_access_setup.py

#### クラウドLLMの回答拒否を通信形式の異常と区別する

- 拒否された応答を解析結果として採用せず、確認した使用量は従来どおり記録します。
- 根拠: mcs/llm/providers/anthropic_client.py

#### 途中で途切れた添付ファイルを取得済みにしない

- 応答が HTTP 206 の場合や、受信終了時に Content-Length の残りがある場合は、一時ファイルを削除します。
- 根拠: mcs/ingest/mcs_download.py

#### 途中で切れたバックアップのダウンロードを検出する

- ダウンロードに成功した後のハッシュ照合と復元検証は従来通り実行します。
- 根拠: mcs/ops/backup/cloud_s3.py

#### 暗号化外部バックアップの対話setupでクラウド併用を設定できるようにする

- クラウド保存は、ローカル媒体へ作った暗号化bundleを複写する第二の保存先です。クラウドだけの構成はこのsetupでは作れません。
- policyにはendpoint、bucket、region、region_jurisdiction、url_style、認証情報を入れる.env変数名、timeout_seconds、Object Lockの要否と最小残存秒数を保存します。認証情報の値は保存しません。
- write専用とread専用の4つの変数名はすべて別であることを確認します。endpointはpath・query・認証情報を含まないHTTPS URLだけを受け付けます。
- 復旧準備の確認項目は、世代の間引き方針と保持数を所有者が承認する文言に合わせました。
- 根拠: #808、#809、mcs/ops/setup/backup_setup.py、mcs/ops/mcs_setup.py、mcs/ops/backup/backup_evidence.py、tests/ops/test_backup_setup.py

#### 薬学的管理指導計画書を台帳から下書きし、印刷・保存できるようにする

- PDF のライブラリは足さず、ブラウザの印刷・保存を使います。
- 根拠: #795、mcs/homecare/pharmacy/pharmacy_plan_document.py、tests/homecare/test_pharmacy_plan_document.py

#### 計画の見直しに前の版との違いの並べ表示を足す

- 根拠: #795、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js

#### 薬学的管理指導計画を薬局の患者の詳細で作り、書面に出せるようにする

- 根拠: #795、#434、mcs/views/local_chat/pharmacy.js

#### サービス担当者会議の項目（開催の理由・主催・出欠・要点・ケアプランの日付）

- 根拠: #797、mcs/homecare/core/migrations/0034_care_team_meeting_fields.sql、mcs/homecare/core/homecare_meetings.py

#### 登録リンクを再発行せずに固定URLを確認できます

- 他の画面やFunnelが443番ポートを使っている場合、既存の設定を上書きしません。
- 個人用は同じTailscaleアカウントに登録を限定し、mcs setup remote-enroll --me でブラウザごとに1回限りのリンクを発行します。
- 閲覧専用の設定は再起動しても維持されます。従来の設定での既定動作、患者の取得条件や通知先、職員登録の期限は変わりません。
- 根拠: mcs/ops/setup/remote_access_setup.py、mcs/ops/mcs_local_chat.py、docs/guides/LOCAL_CHAT.md

#### 病名の変更とアレルギーの確認結果を見分けられます

- 確認の記録がない場合、登録がある場合、確認してなしの場合を種類別に表示します。登録を終了しても「確認してなし」にはなりません。
- 処方を入力中に同じ台帳でアレルギー・副作用歴を変更すると、処方の下書きを残したまま注意表示が更新されます。読み込めないときは読み直せます。
- 職員認証、取得対象、通知、既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/clinical.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy.js、mcs/homecare/core/homecare_conditions.py

#### 締め履歴と持越しを患者別に監査できるようにする

- 閲覧範囲で絞り込んだ応答だけを患者別監査の対象にします。
- 根拠: mcs/ops/local_chat/local_chat_closing.py

#### 「今日を締める」の権限は認証された職員全員で確定

- 根拠: #534

#### 日付が変わったときに確認前の利用枠でクラウドへ送信しない

- 設定済みの上限値は変更しません。送信後に日付が変わった場合は、これまで通り予約した日の利用として集計します。
- 根拠: mcs/llm/cloud_policy.py、mcs/llm/admission/cloud_send_admission.py

#### 保存済み投稿の再抽出と意味解析の未処理分を費用上限の範囲で既定でクラウドへ送る

- 送る条件は従来と同じで、mode=on、APIキー、外部AI送信の施設確認、project_ids・exclude_project_ids の範囲、cloud-llm stop をしていないこと、日・月・期間・提供元別の費用上限の範囲内であることです。新着から10分未満の投稿、添付ページ、旧抽出を保持する保留中の投稿は送りません。semantic.judge=local の間は意味解析の未処理分も要約の段も送りません。
- cloud-llm resume --confirm-human で記録する履歴の範囲は、記録が一度もない導入先では、保存済みの投稿とその後に保存・変更された内容を継続して対象にします。読めない記録・検証できない継続の記録は従来どおり何も対象にしません。
- 上限が足りない導入先は送らず、budget・plan・estimate の *_backlog_blockers に spending_caps_missing と表示します（設定エラーにはせず、患者コンテキストの送信は続けます）。旧版で固定した履歴の範囲（version 1）の記録がある導入先は、その範囲を維持します。
- reextract_backlog_until・semantic_backlog_until は、項目なしを期限なし（費用上限が条件）、null を停止、日時をその日時までとして区別します。正規化後の設定では項目なしを項目を持たない形で保ち、新しい設定項目は追加しません。
- cloud-llm budget --reextract-backlog-until none と mcs settings apply --set の null 指定は、項目を削除せずに明示的な null を保存します（意味解析と同じ）。
- cloud-llm budget は項目がない終了日時を default と表示します。mcs settings は、費用上限がある場合は「期限なし（費用上限あり）」、ない場合は「送信しない（費用上限なし）」、null は「停止中」と表示します。セットアップの確認画面は mode=on・APIキー・semantic.judge を反映して送信の有無を表示します。
- 既定で送信できる導入先が初めて --semantic-backlog-until none を実行すると、項目の追加として意味解析の契約の世代が1回変わり、承認の再照合が必要になる場合があります。
- cloud_policy.py・cloud_history_scope.py・semantic_transport.py は意味解析の候補指紋の対象です。shadow では保存済みの結果と品質確認の合格記録が現行として再利用されなくなります。
- cloud-llm stop・resume の --confirm-human と reason、DB 復元後の自動停止、投稿の本文1つにつきクラウド再抽出1回の上限は変わりません。
- semantic.judge=local の間は、意味解析の未処理分のために保存済み投稿用のクラウドworkerを起動せず（患者コンテキストのworkerの枠も減らしません）、cloud-llm plan・estimate は意味解析の送信対象を数えず、semantic_backlog_blockers に semantic_judge_local と表示します。意味解析の契約の世代は変えません。
- 根拠: mcs/llm/cloud_policy.py、mcs/llm/cloud_history_scope.py、mcs/ops/diagnostics/cloud_budget_cli.py、mcs/ops/cloud_cli.py、mcs/ops/settings_cli.py、mcs/ops/setup/setup_wizard.py、mcs/semantic/semantic_transport.py、mcs/ops/setup/config_edit.py、mcs/ops/settings_ops.py、mcs/llm/cloud_backlog_pool.py、mcs/llm/cloud_backlog.py

#### クラウド比較の食い違いが大きい順に人手確認の候補を並べる道具を追加

- cloud_compare_label_queue.py は cloud_cli の観測用リーダー（mode=ro・query_only、シンボリックリンクや通常ファイル以外の拒否、期限と読取り行数・バイト数の上限）で指定期間の cloud_compare_v1 だけを読み、cloud_cli の _safe_log と _comparison_report で項目の射影と検査（version 2、units 1、matched が両側の件数以下）を行う。片側だけにある事実の数（local_only + cloud_only）の大きい順に artifact_id・project_id・route と件数を並べる。保留中・片側が未計測・件数が矛盾する記録は件数だけを数える。版のない旧形式の記録と、1単位でない記録も件数だけを数える。--route を指定したときは、除外の件数もその route に絞る。期限切れや読取り行数の上限では一覧を出さず、未取得として返す。
- cloud_compare_v1 の記録には投稿IDがないため、出せる識別子は artifact_id・project_id・route まで。project_id は患者単位の識別子なので、出力は私有データとして扱う。
- 根拠: mcs/ops/cloud_compare_label_queue.py

#### クラウドからの復元訓練で取得先にある同名ファイルを保護

- 取得が完了した時点で、同じディレクトリ内の一時ファイルに保存先の名前をハードリンクで付けます。
- 根拠: mcs/ops/backup/cloud_s3.py

#### 患者コンテキストの既定モデルを両提供元とも安価なモデルに変更

- Anthropicの既定profile（DEFAULT_PROFILES）で patient_context を sonnet-high から haiku-medium へ変更した（backlog は haiku-medium、quality_repair は sonnet-high のまま）。
- OpenAIの既定profile（DEFAULT_PROFILES）で patient_context を sol62-medium から luna-medium へ変更した（backlog は luna-medium、quality_repair は sol62-high のまま）。
- 上位モデルのprofile定義（sonnet-high・sol62-medium・sol62-high・sol-medium・sol-high）と料金定義はそのまま残し、明示設定から引き続き選択できる。
- 根拠: mcs/llm/providers/anthropic_client.py、mcs/llm/providers/openai_client.py、docs/guides/CLOUD_LLM.md

#### provider が auto のとき、患者ごとに処理を Anthropic と OpenAI へ振り分け

- 再抽出の品質修復は元の送信先を引き継ぎます。患者資料の修復が完了していれば、保存した送信先の記録を使って結果を確定します。
- 振り分けは provider_order と患者・単位の識別子だけから決まる固定の計算で、キーの追加や停止では割り当てが変わらない（使えないときは次の提供元へ送るだけ）。
- 振り分け先が設定上の先頭と異なる処理は、その提供元の契約に固定（pin）され、キー・設定・予約・価格はその提供元のもので判定する。送信中の処理は振り分け直しも別APIへの移動もしない。
- 実際に答えた提供元はこれまでどおり記録の sent_provider に残り、患者コンテキストの公開・再利用の条件は変わらない。
- モデル・profile・提供元の設定を変更しても、入力と保存済みの来歴が再利用条件を満たす完成済み概要は再利用します。品質確認や公開条件の変更では再評価が必要になる場合があります。原文・補助要約・添付OCRなどの入力が変わった場合は、最新の設定で追加処理します。ローカルで生成した概要には従来どおりローカルモデルの照合を適用します。
- 根拠: mcs/llm/cloud_profile_contract.py、mcs/llm/cloud_inference.py、mcs/patients/patient_context_refresh_unit.py、mcs/extract/llm/extract_llm_prepare.py、docs/guides/CLOUD_LLM.md

#### 提供元別の予算上限に達したら、もう一方のAPIへ新しい処理を切り替え

- 送信前に上限が下がり、未送信と確認できる精算記録だけが残った場合は、再開時に別の提供元を選べます。送信結果が不明な予約は引き続き元の提供元で扱います。
- 支払いが発生しなかったと会計上確定できるアカウント拒否（残高不足など）の予約も、再開時に提供元を固定する根拠から外れます。送信状況が不明な予約や支払い済みの回答は引き続き固定の根拠です。
- 提供元別の上限（provider_daily_cap・provider_monthly_cap）を、認証・支払いの停止と同じ切替対象（FAILOVER_STOPS）にした。
- 切替先も、その提供元自身のキー・施設の確認・上限・契約で判定する。送信済みの要求の再送や、送信状況が不明な同一要求の別API送信はしない。
- 混雑や通信障害が続いた場合は、該当する提供元への送信だけを一時停止します。両社を利用できる場合は、患者コンテキストは患者ごとに、再抽出と意味解析は処理単位ごとに振り分けます。
- 根拠: mcs/llm/cloud_policy.py、mcs/llm/cloud_profile_contract.py、docs/guides/CLOUD_LLM.md

#### 一時的な障害で止まった提供元の新しい処理を、もう一方のAPIへ切り替え

- 送信結果の記録が、一時的な失敗を実際に送った提供元の回路だけに数えるようにした。料金を検証できない結果（pricing_unverified）は、この導入先の会計上の問題なので、これまでどおり全提供元共通の停止に記録する。
- これまでは一時停止が全提供元に共通で、止まっている間は新しい処理をどこへも送れなかった。停止の段階（5分・15分・1時間）と自動再開、cloud-llm resume による一括解除は変わらない。
- 認証・支払いの停止と範囲が不明な失敗の評価（account_suspected）はこれまでどおり提供元ごとで、変更していない。
- 停止の判定では、全提供元共通の回路（料金の問題と、この変更より前に書かれた停止の記録）を先に見て、次に送るモデルの提供元の回路を見る。
- 提供元だけの回路の停止を、認証・支払いの停止や提供元別の予算上限と同じ切替対象（FAILOVER_STOPS）にした。送信中の処理は切り替えず、その提供元の再開を待つ。
- Jev（意味解析の照合）の回路は別の種類で、この変更の対象外。
- 根拠: mcs/llm/admission/cloud_circuit.py、mcs/llm/cloud_usage_record.py、mcs/llm/cloud_policy.py、docs/guides/CLOUD_LLM.md

#### 巡回を確定する前に、対象の入居者と不在の記録を確認できます

- 職員の予定を削除する前にも、題・日時と職員を表示します。処理結果が分からないときは再送せず、画面を読み直して確認します。
- 入居者の追加には候補の選択が必要です。患者範囲を外れた入居者は候補に表示しません。
- 巡回と訪問の資格確認・権限、通知、既読化、取得範囲は変わりません。
- 根拠: mcs/views/local_chat/schedule.js、mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_api.py、tests/homecare/test_homecare_rounds.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 連絡順を変える前に、次の1番を確認できます

- 優先連絡先の設定、電話番号、並び順などが確認後に変わっていれば、保存を止めます。
- キーパーソンが優先連絡先のときは、電話番号を登録した人を1番にする条件を維持します。登録を終了しても記録は残ります。
- 表示中の連絡先を更新しても、追加欄に入力した下書きは残ります。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/record_forms.js、mcs/homecare/core/homecare_keypersons.py、mcs/homecare/core/homecare_api.py

#### 投稿の要約と患者の背景情報の解析状況を見分けられます

- 投稿の要約や情報の取得範囲、解析方法、通知の宛先や頻度は変わりません。
- 合成デモでは、要約がある投稿と原文をそのまま表示する投稿を試せます。
- 根拠: mcs/views/local_chat/app.js、mcs/notify/notify_views.py、tests/notify/test_patient_context_refresh_ui.py、tests/views/local_chat_dom_checks.js、scripts/development/local_chat_demo.py

#### 処方の写しの先頭に患者名が入る

- 根拠: #684、mcs/homecare/pharmacy/pharmacy_copy.py

#### 「回数の例外: あり」の印を期間つきで記録できるようにする

- 期間は終了日を入れて閉じます。閉じた期間は書き換えず、付け直しは新しい行になります。
- 1日のボードの読取りは1回の問合せでまとめて行います。
- 根拠: #789、mcs/homecare/pharmacy/migrations/0010_count_exceptions.sql、mcs/homecare/pharmacy/pharmacy_count_exceptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_count_exceptions.py

#### CSDCの定期報告に含まれる情報を登録前に確認できます

- 履歴から外れた記録数は、送れなかった定期報告の件数と区別して表示します。
- 登録を申請するときに送る項目、定期報告に含める項目、接続の確認や停止の手順をガイドで説明します。
- 根拠: mcs/ops/sdc/sdc_cli.py、docs/guides/SDC_SELF_MONITORING.md、tests/ops/test_setup_sdc_enrollment.py

#### ログイン後の画面で端末の追加手順を確認し、固定URLだけをコピーできるようにする

- 個人用の画面には配信元のMacで使うコマンドを、職員ごとに登録する画面には管理者への依頼方法を表示します。固定URLのコピーができない場合は、画面に表示したURLを選んでコピーできます。
- 台帳を編集できる常駐画面では、管理者が「事業所」の「職員」から対象の職員を開き、「端末」でその職員のIDに合う手順を確認できます。資格の情報がない場合は「資格未登録」と表示します。
- 案内を開くだけでは登録やサインアウトは行いません。接続範囲、職員認証、権限、登録コードの発行方法と有効期間は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat/staff.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/index.html、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js、tests/homecare/test_homecare.py、tests/views/test_local_chat_ops.py、docs/guides/LOCAL_CHAT.md

#### 動作診断で要修正の項目と調べた範囲を先に確認できるようにする

- 通知の復元後の保留、保存データの確認範囲、外部AIのキーの有無と実際の処理状況を区別します。常駐監視と復旧では引き続き必要な起動時刻を補います。
- mcs doctor pipelines では総合結果に続いて停滞・失敗が多い・未確定の順に案内し、理由コードに日本語の説明を添えます。観測が1回だけのときは増減を示しません。Jevの実行対象と再試行待ちを区別します。
- 通常の診断と共有用のJSON、各判定と終了コード、追加診断の指定、データや設定の変更条件、収集、通知、既読化、外部AIの送信条件は維持します。
- 根拠: mcs/ops/diagnostics/pipeline_doctor.py、mcs/ops/mcs_setup.py、mcs/ops/setup/setup_doctor.py、mcs/views/card_worker_status.py、tests/ops/test_cloud_doctor.py、tests/ops/test_mcs_setup_doctor.py、tests/ops/test_pipeline_doctor.py、tests/views/test_card_worker_status.py、docs/guides/COLLECTION_DIAGNOSTICS.md、docs/guides/INSTALLATION.md、docs/specs/lifecycle-spec.md

#### 対象のMCSの部屋がない範囲でも一覧を開けます

- 全体の閲覧権限と台帳の範囲が重ならない場合も該当する部屋は0件です。閲覧権限、職員の認証、既読状態、通知の条件は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、tests/views/test_local_chat.py

#### 別の端末を登録するときにリンクを貼り付け、通信が切れたら再送せずに登録状態を確かめられるようにする

- 固定URLそのものや別の接続先のリンクは送信せず、入力欄のそばに案内を表示します。通知から開いた場合は、登録後に閲覧範囲を確かめて対象の投稿を開きます。
- Tailscaleと職員の照合、登録コードの有効期間と使用回数、閲覧と操作の権限は変わりません。登録コードは端末やブラウザごとに必要です。
- 根拠: mcs/views/local_chat/enroll.html、mcs/ops/setup/remote_access_setup.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 通常の投稿にも「MCSの外で対応済み」を記録できる

- 根拠: #532、mcs/ops/commands/mcs_operations.py、mcs/views/followup_items.py

#### 他の事業所の訪問の予定を患者の詳細に出し、登録できるようにする

- 根拠: #643、mcs/views/local_chat/homecare.js

#### 医師の往診など他の事業所の訪問予定を患者に持ち、往診同行の予定を1操作で作る

- 根拠: #643、mcs/homecare/core/migrations/0031_external_visits.sql、mcs/homecare/core/homecare_external_visits.py、tests/homecare/test_homecare_external_visits.py、tests/homecare/test_pharmacy_accompany.py

#### 抽出ベンチの比較で品質の低下を終了コードで検出

- 閾値ファイルは資料の corpus_sha256 と採点範囲（scored_fields）に結び付きます。資料や採点範囲が違う報告、壊れた閾値ファイル、max_drop があるのに報告が1つだけの指定は終了コード2で止まります。
- 報告ファイルが読めない、JSON が壊れている、fields や tp・fp・fn が欠けているときは、閾値の有無にかかわらず終了コード2で止まります（従来は Python の例外で終わっていました）。
- overall は項目の件数を合算し、内訳、med_ で始まる属性、urgency・reply、allergies を含めません。min_support を指定すると、max_drop の比較で基準の分母が小さい項目を判定対象外として表示します。
- evaluation/extract_thresholds_gen11_safety_history.json は、記録済みの世代11基準値（ルール抽出の patient_context）を採点した値を下限にしたものです。誤断定の上限は基準値と同じ1件です。LLM 抽出の閾値は未測定のため持ちません。
- 根拠: mcs/extract/eval/extract_bench.py、mcs/extract/eval/extract_bench_gate.py、evaluation/extract_thresholds_gen11_safety_history.json

#### 施設の候補で全角の部屋番号が途中から表示される問題を修正

- 部屋番号の全角数字を半角数字と同じように判定し、元の表記を保ちます。「合成ホーム2-２３１」では施設名の「2」を残します。数字と記号の区切り方が複数ある場合は、入居者に共通する施設名を取り出せる範囲で最も長い部屋番号を優先し、「合成施設-1-01」では「1-01」を提案します。
- 根拠: mcs/homecare/core/homecare_facilities.py

#### 施設の種別を選択肢にし、特定施設の指定を記録できるようにする

- 選択肢にない種別、「その他」以外での内容の文字、有料老人ホームとサービス付き高齢者向け住宅以外での特定施設の指定は、登録・編集のときに入力の誤りとして断られます。
- 移行では種別の文字と選択肢の名前が完全一致した行だけ符号へ移し、推測で寄せていません。施設の件数と名前は移行の前後で変わりません。
- 施設の登録・編集の画面では、種別に応じて要らない欄（その他の内容・特定施設の指定）を隠し、隠れた欄の内容は消えます。
- 根拠: #788、mcs/homecare/core/migrations/0015_facility_kinds.sql、mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_facilities.py

#### 途中結果のあるクラウド再抽出と終了済み履歴で抽出レーンが足踏みする問題を修正

- cloud_lane_sql の通常バックログ分岐で、現在の本文ハッシュに対して closed（または読取り不能）の extract_cloud_attempt_v1 がある投稿を除外する。
- クラウド再抽出が応答不正または検証失敗で終了した際、正常に完了した先行チャンクの予約を巻き込まず、実際に失敗したチャンク要求の予約にだけ検証失敗記録を残す。
- ローカルレーンが _cloud_owned の途中チャンク付き投稿で cloud_send_blocked になった場合、クラウド試行が進行中なら失敗回数を加算せず短期 claim 保留を付けて後続投稿へ進み、通常バックログの試行が closed で終了済みなら reset_local でローカル抽出を完了させる。
- 根拠: mcs/extract/llm/extract_llm_qc.py、mcs/extract/llm/extract_llm_selection.py、mcs/extract/llm/extract_llm_errors.py、mcs/extract/llm/extract_llm_provider.py、mcs/extract/llm/extract_llm_engine.py、mcs/extract/llm/extract_llm_runner.py

#### 「その他」の操作位置と選択中の日付を見分けやすくする

- 検索条件、選んだ患者、訪問の集計、各操作の働きは変わりません。
- 根拠: mcs/views/local_chat/style.css

#### MCS外対応の記録を通知カードと照会案内へ反映する

- 通知カードの表示は external_handling_v1 の対象種別・signal_key・signal_artifact_idが一致した世代だけに付きます。対象が新しい世代へ変わった場合は表示せず、改めて対応待ちとして扱います。
- 表示するのは「電話で対応済みの記録あり（日時）」など手段と日時だけです。理由・メモ・操作者は通知カードへ再掲しません。
- 照会の返答未記録の案内は、電話やFAXなど記録外の返答を返答として扱わないことを変えず、その場合に人の対応記録を残せることを案内します。
- 根拠: #525、#526、mcs/notify/notify_render.py、mcs/notify/notify_signal_text.py、mcs/signals/signal_detectors.py、tests/notify/test_notify_render.py、tests/ops/test_signal_pharmacist_inquiry.py

#### 空きの検索: 職員ごとに、指定の分数が入る時間帯を出す読取り

- 期間は最大7日です。
- 終日の予定はその日の窓をすべて閉じます。
- 根拠: #694、mcs/homecare/core/homecare_schedule.py、tests/homecare/test_homecare_free_slots.py

#### 新着投稿の画面反映の目標は15分で確定

- 根拠: #600

#### 休みの前のまとめ: 休みの間に見込み日が来る患者と前倒しで要る処方・訪問

- 根拠: #685、mcs/homecare/pharmacy/pharmacy_holiday_prep.py、tests/homecare/test_pharmacy_holiday_prep.py

#### 在宅患者のMCS未参加と投稿の偏りを患者画面に出す

- MCS未参加は、利用中の台帳患者のうち人が確認した紐づけがない患者です。自動で紐づけたり、氏名だけで参加していないと断定したりしません。
- 投稿の偏りは、患者本人のルームに紐づいた患者だけを対象にし、直近30日の削除されていない投稿に記録された職種が1種類だけの場合に表示します。施設の共用グループでは投稿を入居者ごとに分けられないため判定しません。
- 本文・投稿者名・外部連絡先はこの一覧に出しません。招待を依頼するかどうかは職員が画面外で判断します。
- 根拠: #529、mcs/homecare/core/homecare_participation.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_participation.py、tests/views/test_local_chat_homecare_activity.py

#### システム設定の保存・監査・適用の土台

- 設定は core.*（共通）と pharmacy.*（薬局）の項目だけ。未知の項目や使われていないモジュールの項目は拒否し、無効になったモジュールの値は消えません。
- 変更には理由が必須で、前の値と後の値が記録に残ります。
- 安全に関わる設定は、常駐モードで職員のセッションがある管理者だけが変えられます。画面や本文の入力では本人になりすませません。
- 秘密値はこれまでどおり台帳には入れず、設定にも移しません。
- 根拠: #455、mcs/homecare/core/migrations/0021_homecare_settings.sql、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_settings.py

#### 患者の希望と他の事業所の予定を見比べ、往診同行の担当を選んで登録できます

- 希望の曜日と時間帯を再表示し、入力の不備を項目ごとに示します。事業所名を取得できなかった場合は、未登録と区別します。
- 入居開始日から退居日まで施設の予定を表示します。1回の予定や開始前の予定は取り下げられます。終了日や取り下げを変更しても、登録済みの同行や実施記録には影響しません。
- 薬局機能を使う場合は個別の往診から同行日と担当職員を選びます。職員の初期選択をなくし、同日の訪問件数や不在を確認できます。予定を確認した後に元の往診や同日の記録が変わった場合は追加を止めます。
- 実在しない日付、時刻の逆転、繰り返しの対象外の日への同行を拒否します。保存時には通常の訪問と同じ勤務状況や患者の希望に関する注意が出ます。通知、既読化、閲覧範囲、承認条件は変わりません。
- 根拠: mcs/views/local_chat/coordination.js、mcs/homecare/core/homecare_external_visits.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 通信制限時の不正な待ち時間を無視する

- 秒数の小数表記、60秒の上限、収集の終了期限は引き続き適用します。
- 根拠: mcs/ingest/mcs_adapter.py

#### 通知の保留理由を集計する時間枠の説明を訂正

- 根拠: mcs/ingest/health_report.py、#848

#### 文字を拡大したときも訪問時刻・患者名・電話番号を読めるようにする

- 7日間の一覧を横に並べられない場合は、1日ずつ縦に表示します。左右と上下の矢印キーで日を移動し、Enterキーで開けます。読み上げでは件数の未取得と0件を区別します。
- 患者の閲覧範囲や集計、訪問の変更手順、電話番号の発信先に変更はありません。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/schedule.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 台帳の患者とMCSの部屋、交代する職員を確定前に照合できます

- 同姓同名の職員や同名の事業所にIDを添えます。手入力の部屋IDには全角数字も使えます。ほかの台帳が使っている個人の部屋は追加しません。
- 確認後に部屋の名前・種類、患者の基本情報、対応履歴が変わった場合は、個別の対応付けを停止します。同じ部屋への結び直しがあった場合も、古い画面から解除できません。
- 基本情報を保存しても、対応付け済みのタイムラインタブを維持します。担当の交代や対応付けの変更では、台帳の別の項目に入力中の内容を保持します。閲覧範囲、通知、既読化、職員の資格と承認条件は変わりません。
- 根拠: mcs/views/local_chat/relationships.js、mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_api.py

#### 会議の予定から退院と初回訪問を確認できます

- 日付と時刻の誤りは入力欄で確認できます。初回訪問でも通常の訪問と同じく、職員の空き時間や患者の都合を確認します。
- 照会回答書は、表示した会議の版を確認して出力を記録します。作成後に同じ画面で内容を確かめて印刷できます。
- 確認画面では、理由の入力中も患者名とIDを見失いにくくしました。閲覧権限、通知、既読の条件は変わりません。
- 根拠: mcs/views/local_chat/meetings.js、mcs/views/local_chat/record_forms.js、mcs/homecare/core/homecare_meetings.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/ui_kit.js

#### 台帳のお知らせの件数を日次一覧に載せる（既定オフ）

- 件数は画面の「今日」のお知らせと同じ読取りで、確認済みのものは数えません。全部の規則が0件なら節ごと出ません。
- 台帳が読めないときは0件ではなく「取得できませんでした」の1行が出ます。収集の処理は止まりません。台帳へは何も書きません。
- 範囲を絞った一覧（station:/project:/home など、職員:ID を含む）では節を出しません。担当（mine）の一覧では、その職員の受け持ちの患者だけを数えます。
- 件数は積んだ時点の値です。設定の置き場所（daily_digest の下）と、モジュールの規則も数える対象に含めることは暫定の判断です。
- 取込の健全さのお知らせ（#689）は未実装のため、この節には載りません。
- 根拠: #686、mcs/homecare/core/homecare_notices.py、mcs/notify/notify_digest.py、mcs/core/mcs_config.py、tests/notify/test_notify_digest.py、tests/homecare/test_homecare_notices.py

#### 台帳から読み出す「お知らせ」を今日の画面に並べる

- お知らせは保存する記録ではなく、台帳の今の状態から開くたびに計算します。確かめた事実だけが記録に残ります。
- 確認には「いつまで隠すか」の日付か理由のどちらかが必要です。日付が過ぎると再び並びます。患者がいったん隠れたまま忘れ去られることはありません。
- 重さは2段で、次の訪問が決まっていない患者は「要対応」、予定日を過ぎた予定は「要確認」で出ます（線引きは暫定）。
- 患者が50人でも300人でも読み出しの回数は変わりません。
- 職種のモジュールはcoreを改めなくても自分の規則を足せます。
- 締めの母数には入れません（件数だけを出す案は所有者の確認待ち）。入院中・一時休止の患者の扱いは #641 が入るまでは活動中の患者だけが対象です。
- 根拠: #626、mcs/homecare/core/migrations/0019_notice_acks.sql、mcs/homecare/core/homecare_notices.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_notices.py

#### 患者の新規登録を直し、入力の誤りから該当欄に戻れるようにしました

- キーパーソンは必要な人数を連絡順に追加します。役割やメモだけを記入した人を黙って除外せず、氏名の入力を促します。
- 患者や職員、訪問などの登録中は再送を防ぎます。登録結果を確認できない場合と、保存後に画面を読み直せない場合を区別します。
- 新規患者が現在選んでいる患者の範囲に含まれないときは、登録後にその人の記録を自動で開きません。保存先・登録権限・通知先は変わりません。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_records.py、tests/views/local_chat_dom_checks.js

#### LINE WORKSの投稿日時と送信者、添付の注意を読みやすくしました

- 緊急度が高いカードの見出しは、ローカル画面と同じ濃い赤に白い文字で表示します。更新前の配色も送信前の検査で認識します。
- 短い原文が要約の下に表示され、収まらない原文は同じトークの続きに届く挙動に合わせて、操作ガイドと合成の画面例を直しました。配信先・範囲・更新条件は変わりません。
- 根拠: adapters/lineworks/cards.py、adapters/lineworks/client.py、docs/guides/LINEWORKS.md、docs/screenshots/lineworks-gallery/01-delivery.png

#### ローカルLLMの呼出しを用途ごとに数値だけで集計する道具を追加

- llm_call_report.py は指定したログファイルだけを読み、event=local_llm_call の行を route ごとに、件数・失敗と終了理由のコード・prompt_ms/predicted_ms/seconds の分位点・LLM時間に占める prompt_ms の比率・cache_hit_ratio に集計する。合計と cache_hit_ratio は既存の _llm_call_stats を使う。常駐抽出の pass 行からは lane ごとに初回・修復の呼出し数、修復率、修復理由の固定キーの件数を出す。固定名以外の route は other にまとめ、pass 行の pids などほかの項目は読まない。
- 合計が浮動小数の範囲を超えた比率は null とし、--json は常に厳密な JSON を出す。ログは1行あたり最大4 MiBずつ読み、改行のない巨大なファイルでもメモリを使い切らない。
- 根拠: mcs/ops/llm_call_report.py

#### 途中で途切れたLLM応答を解析結果として採用しない

- 応答サイズの上限を超えた場合や、プロバイダーが拒否した場合の判定は維持します。再試行には既存の回数と費用の上限を適用します。
- 根拠: mcs/core/bounded_http.py

#### 抽出や意味解析で重複した項目の上書きを防ぐ

- 回答の前後に説明がある場合の読み取りと、意味解析の原文引用に含まれるタブの扱いは維持します。
- 根拠: mcs/core/mcs_util.py

#### ローカルLLMの実行枠の状態記録が壊れても処理を続ける

- 実行枠の選択時と失敗時に同じ手順で状態記録を読み取ります。
- 根拠: mcs/llm/admission/llm_slot_schedule.py

#### 投稿の抽出に添える合成の例を候補に合うものだけに絞る設定を追加（既定オフ）

- 例の選択は投稿全体のルール抽出の候補から決め、抽出の参考情報（extract_llm_context_v1）に任意項目 example_ids として固定します。分割した各チャンクも同じ例を使います。
- プロンプトは固定の指示、選んだ例（元の順と元の番号）、本文の順に並べます。固定の指示はどの投稿でも共通の先頭として再利用できますが、例の部分は同じ選び方が続くときだけ再利用されます。
- 外部AIの事前キャッシュの指定は従来の全文の先頭にだけ付けます。例を絞った要求は前方一致しないため指定を付けずに送ります。
- 複数投稿をまとめて送る経路と修正の再依頼は、もともと例を含まないため変わりません。
- evaluation/ の合成ケース370件（409チャンク）で、指示と例の部分は平均13,714字から8,128字に減りました（LLMは呼ばずに文字数だけを計測）。抽出の質への影響は未評価です。
- 根拠: mcs/extract/llm/extract_llm_prompts.py、mcs/extract/llm/extraction_context.py、mcs/extract/llm/extract_llm_prepare.py、mcs/extract/llm/extract_llm_engine.py、mcs/extract/llm/extract_llm_runner.py、mcs/extract/llm/extract_llm_proofs.py、mcs/core/mcs_config.py

#### 患者の背景と投稿の根拠を手元で確認

- 背景を閉じると選んだ項目へ戻ります。連携サマリーの最新取得失敗、解析未完了、反映時点不明も項目のそばに表示します。
- 依頼を解析中でまだ見つけていないときは「依頼 判定中」と表示し、確認できた0件と区別します。
- 以前の投稿を追加したときは続きから読み進め、「最新の投稿へ」で戻れます。投稿や背景を取得できなかったときはその場で読み直せます。
- 緊急度や依頼の判定、収集・通知範囲、既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 登録項目を選んで移動し、服薬期間と測定値を読みやすく表示

- 服薬の開始・終了を同じ列にまとめ、薬剤名を1剤ずつ並べます。取得状態、過去の記録、値がない欄と0を区別します。
- 患者別の各表示で、見出し、引用、投稿を開く操作と、取得や解析の注記を区別します。
- MCSの登録データ、患者台帳、薬局で表の列見出しと値がない欄の扱いをそろえました。読み取る項目と件数は変わりません。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### 患者名とID、検索、画面切り替えを見つけやすく

- 一覧の並び替えと絞り込みは、適用した条件の数を表示してまとめて解除できます。
- キーボードでタブを選び、Enterかスペースで表示を切り替えられます。小さな画面で一覧や詳細を開いている間は、背後の操作にフォーカスが移りません。
- 訪問の件数は、本日の予定と実施を合わせた数です。中止は含みません。
- 閲覧範囲、通知、既読化、承認の条件は変わりません。
- 根拠: mcs/views/local_chat/index.html、mcs/views/local_chat/style.css、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/homecare.js

#### 患者の台帳から主治医・訪問看護・ケアマネジャーなどの関係機関を確認・登録できる

- 機関名とふりがなで絞り込み、同名の機関は事業所IDと所在地で区別できます。機関や担当者を連絡先に登録する操作と患者に紐付ける操作を分けました。
- 担当者の候補を開くときに、同じ機関に紐付く別の患者情報を取得しません。施設台帳の参照先は既存の施設に限り、登録済みの参照先は候補から外れます。
- 同じ関係の期間は終了日を含めて重ねられません。保存の応答が途切れたときは、台帳と照合してから入力を閉じます。既存の職員認証・編集権限・監査の条件は変わりません。
- 根拠: mcs/views/local_chat/organizations.js、mcs/homecare/core/homecare_organizations.py、mcs/homecare/core/homecare_api.py、docs/guides/LOCAL_CHAT.md、tests/homecare/test_homecare_organizations.py

#### 印刷のフッターに一時URLの秘密部分や開いた患者の番号が入るのを防ぐ

- 接続先を紙に残さない場合は、ブラウザでヘッダーとフッターをオフにしてください。一時URLで印刷画面を開いたまま再読み込みした場合は、元のリンクから開き直してください。
- アドレスを隠せないときは印刷を中止します。発行・出力の記録は取り消しません。閲覧権限、取得・出力範囲、認証方法は変わりません。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 患者や投稿へのリンクで別の患者を開かないように修正

- 指定したIDの照合は選択した範囲内で行い、一覧の続きを表示する位置とは分けて管理します。
- 患者や画面を切り替えた後に、前の投稿の詳細が開くのを防ぎます。既読化・通知・取得範囲・承認条件に変更はありません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/boot.js

#### 返信と添付を取り違えずに確認できるよう修正

- 添付と薬剤は操作した投稿や返信の下に表示します。古い返信へのリンクは、最新の返信一覧に含まれていなくても選んだ内容を表示します。
- 添付や返信の取得に失敗しても元の投稿と取得できた記録を残し、失敗した箇所だけを読み直せます。
- 閲覧範囲や取得元、通知、既読化、承認の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、tests/views/local_chat_dom_checks.js

#### 検索した範囲と一致した箇所を表示

- 質問を検索語に変換した場合は、実際に使った語を表示します。資料内では元の表記のまま最初の一致を強調します。
- 検索条件を直す例と、取得に失敗したときの再読込を該当箇所に表示します。画面の向きを変えても入力位置を保ちます。
- 検索範囲やアクセス権、チャットへ送る内容は変わりません。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat_view.py、mcs/notify/notify_task_views.py

#### タイムラインでは要約を先に読み、原文を必要なときに開ける

- 根拠のある要約項目を押すと、その投稿の原文を開いて該当箇所を強調します。投稿の詳細、検索から開いた投稿、投稿者名の検索結果では原文を開きます。
- 今日の一覧と件数、並び順、絞り込みの表示を「確認項目」に統一しました。緊急・シグナルなどの対象、担当や確認の操作、APIのキー、通知文は変わりません。
- 通知と同じ要約と原文の本文を使います。添付の文字起こしは詳細で取得し、タイムラインに追加しません。取得範囲や推論方法、既読の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat_view.py、mcs/notify/notify_render_ocr.py、tests/views/local_chat_dom_checks.js、tests/meta/test_followup_vocabulary.py

#### ローカルとリモートの定期統合の手順とスクリプトを追加

- スクリプトは既定で dry run で、削除は内容が origin/main にすべて入っているものだけに限ります。未コミットの変更・open PR のブランチ・release/・group/・セッション管理の worktree は対象外です。
- ローカルの main が純粋に遅れているときだけ fast-forward し、未 push の commit があるときは報告にとどめます。
- 根拠: scripts/development/consolidate_local.py、docs/development/GITHUB_WORKFLOW.md

#### 患者一覧と直近7日の表で、選択した範囲だけを読み込みます

- 複数の入居者が同じMCSの部屋を使う場合、直近7日の表の訪問予定と次回訪問は、範囲に入る台帳の患者だけを対象にします。
- 選んだ範囲に対象がいない場合は空の結果を返します。起動時の閲覧範囲、ログイン条件、閲覧記録やMCSからの収集範囲は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/patient_board.py、mcs/views/patient_directory.py、mcs/homecare/core/homecare_api.py、tests/views/test_patient_board.py

#### 施設の入居変更と退去を分け、巡回先を保存前に確認

- 患者の表示範囲に合わせて、入居者と人数を表示します。施設やユニットの新規登録と編集は「全体」で行います。同じ住所の患者は全員を未選択で表示し、選んだ方だけを確認して登録します。
- 巡回の登録や追加では、対象者と不在の記録を確認します。表示後に入居者やユニットなどが変わった場合は保存を止めます。通信が途切れて保存結果が分からない場合には、再送を止め、最新の記録を読み直せます。
- 患者の取得権限、既読化、通知先、承認条件、保存形式は変わりません。
- 根拠: mcs/views/local_chat/facilities.js、mcs/views/local_chat/facility_residents.js、mcs/views/local_chat/round_planner.js、mcs/homecare/core/homecare_rounds.py、docs/guides/LOCAL_CHAT.md

#### ローカルLLMの矛盾した応答や保存できない本文を除外

- 応答と形式確認に共通のJSON検査を使い、キャッシュは有効期間内の記録だけを読み取ります。
- 根拠: mcs/llm/transport/local_llm.py

#### このMacとiPhoneの職員登録で、コードのコピーが不要になりました

- どちらの方法でも登録コードをターミナルに表示しません。QRコードの生成に外部サービスを使いません。
- 有効期限は30分で、利用は1回限りです。職員の権限や患者の閲覧範囲、通常の登録手順に変更はありません。
- 根拠: mcs/ops/setup/remote_registration.py、mcs/ops/setup/remote_access_setup.py、docs/guides/LOCAL_CHAT.md

#### MCSとの対応付けを確定する前に、氏名と両方のIDを確認できます

- 対応付け前のMCSの部屋は所属が分からないため、施設や担当で絞った状態では「全体」への切り替えを案内します。
- 送信中は選択と再送を止めます。結果が不明なときも候補を読み直すまで再送しません。成功と失敗は患者ごとに表示します。
- 候補の照合方法、操作者の権限、一度に確定できる上限200件、理由と履歴の保存方法に変更はありません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 事業所で開いた画面を再読み込み後も維持

- 利用条件が足りないときや読込みに失敗したときも、事業所のほかの画面へ移れます。遅れて届いた結果で移動先を上書きしません。
- 職員名簿やシステムの状態など、事業所の画面に共通の患者一覧を表示しなくなりました。患者は「患者」から開けます。データの取得権限、通知、既読化、承認条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 一覧で氏名とIDを見比べて患者を選べるようにしました

- 連携状態で絞り込めます。スマートフォンでは選択欄を使い、患者名とIDを読む場所を確保しました。
- 台帳と統合一覧はひらがな、カタカナ、半角カナの違いを吸収します。MCSでも全角数字でIDを指定できます。IDは完全一致で探し、閲覧範囲外のMCS IDは統合一覧の検索に使いません。
- 読み込み中と取得失敗を分け、失敗した検索をその場でやり直せます。検索の順序が前後しても古い一覧を表示しません。
- 対応付けの候補条件や閲覧権限、通知先、既読化の条件に変更はありません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/patient_directory.py、mcs/views/local_chat_view.py、mcs/homecare/core/homecare_records.py、tests/views/local_chat_dom_checks.js

#### 選んだ範囲と、表示する患者・訪問件数・台帳のお知らせをそろえました

- 患者一覧、台帳の個別画面、対応待ち、確認済みを含む台帳のお知らせ、本日と7日間の訪問件数に反映します。
- 範囲外に取得未完了の患者がいるときは、緊急の件数が確定していないことを示します。
- 巡回の一部だけが該当するときは個別の訪問を表示し、巡回全体を一括で変更する操作を出しません。
- 記録の取得・通知先・既読化・承認の条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_api.py

#### 訪問薬剤管理の画面と起動案内を整理しました

- 患者の範囲、取得状況、接続先や権限に関する案内は引き続き表示します。
- 設定の既定値、閲覧できる範囲、操作権限や公開条件は変わりません。
- 根拠: mcs/views/local_chat/index.html、mcs/ops/mcs_local_chat.py、mcs/ops/setup/remote_access_setup.py、docs/guides/LOCAL_CHAT.md、tests/views/test_local_chat.py、tests/ops/test_remote_access_setup.py

#### 統合マージで失われた閲覧監査・参加確認カード・個人用HTTPSの案内などを戻す

- local_chat_closing の持越しと版ごとの履歴で、返した患者IDを100件ずつアクセスログに渡す（14日分の集計は件数だけなので対象外）。
- 患者一覧の上部に参加確認カードを置く。カードの読込に失敗しても一覧は表示する。一覧を開くたびに hc/participation の閲覧記録が残る。
- 参加確認カードの「投稿が偏っている」は、1件の投稿に複数の職種が書かれていれば各職種を数え、職種の分からない投稿がある部屋は偏りと判定せず「職種不明」に数える。11件目以降はカード内で展開して確かめられる。
- account_setup と remote_access_setup の案内で、個人用HTTPS（--tailnet-https）を閲覧専用と表示しない。
- 利用案内（USER_GUIDE・LOCAL_CHAT）に、保存済み投稿のクラウド送信が既定でオンであること、v1.5.0 のまとめ配信・見出し・Loop候補の採用の説明を戻した。
- agent 系ワークフローの claude-code-action を v1.0.296 に戻し、更新経路の記録の参照先を存在する受入票に直した。
- 根拠: mcs/ops/local_chat/local_chat_closing.py、mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_participation.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/setup/account_setup.py、mcs/ops/setup/remote_access_setup.py

#### 統合時のマージで失われた在宅協力・通知取り下げ・個人用HTTPSの処理と、初期設定・薬剤照会の不具合を修正

- pharmacy_api.read が mcs_patients を受け取り、協力の13の読取り経路と9の書込み操作を戻した。
- local_chat_homecare に mcs_activity（投稿本文は読まず件数と職種だけ）と、参加状況・未リンク協力投稿の閲覧記録を戻した。
- mcs_local_chat の通知の取り下げ経路と operations.js の読込み、個人用HTTPSの常駐引数を戻した。remote_access_setup で閲覧専用指定の拒否などを戻した。
- 画面の取得状態の表示語を共通の語彙（acquisitionLabel）に揃え、コア画面の職種名の直書きをモジュールの表示名に置き換えた（表示される文字は同じ）。
- 未登録だったエラーコード10件を登録した。
- 在宅APIの閲覧・操作の監査記録で、スラッシュやハイフンを含む経路（pharmacy/cooperation/events/unlinked・mcs-context・link-candidates）の種別を「.」「_」に置き換えて記録する。これまでは種別が invalid になり、何を閲覧したか判別できなかった。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/mcs_local_chat.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/setup_wizard.py、mcs/ops/mcs_drug.py、mcs/core/mcs_config.py、mcs/core/error_codes.py

#### サービス担当者会議の照会への回答の書類を出せる

- 根拠: #797、mcs/homecare/core/homecare_meetings.py

#### 患者の詳細に「会議」と「患者の都合」の節を出す

- 根拠: #796、#797、#640、mcs/views/local_chat/homecare.js

#### 月の訪問の実績を確かめる読取り（予定と実施の突合・台帳の区分・集計・確かめの印）

- 実施の訪問は台帳の決まりで担当が必須なので、担当のいない実施は存在しません。
- 根拠: #661、mcs/homecare/core/migrations/0028_monthly_review_marks.sql、mcs/homecare/core/homecare_monthly.py、tests/homecare/test_homecare_monthly.py

#### 同じ職員でiPhoneや別のMacを追加するときの案内

- 個人用の閲覧画面では、配信元のMacと同じTailscaleアカウントで接続します。最初の登録を終えてから、端末・ブラウザごとにコードを発行してください。
- 職員の認証方法と閲覧範囲、コードの有効期限（30分・1回限り）、サーバー側のセッションの有効期限（最長14日）は変わりません。
- 根拠: docs/guides/LOCAL_CHAT.md、mcs/ops/setup/remote_access_setup.py、mcs/views/local_chat/enroll.html

#### 通知から固定URLを開いたときに、登録後も対象の投稿を表示

- 従来のTailscale Serveの接続先は変わりません。通知にリンクを付ける既定の設定、通知先、閲覧範囲、職員の登録条件も変わりません。
- 通知の識別子が不正な場合はリンクを作りません。登録後に引き継ぐのは、形式が正しい確認項目の識別子だけです。
- 根拠: mcs/notify/notify_local_link.py、mcs/views/local_chat/enroll.html、tests/notify/test_alert_view.py、tests/notify/test_notify_card_footer.py、tests/views/local_chat_dom_checks.js

#### 通知の取り消しで不正なIDを指定したときに理由を返す

- 台帳を検索する前に、IDが正の整数でSQLiteの範囲に収まることを確認します。
- 根拠: mcs/ops/notification_cancel.py

#### 通知からのタスク入力で担当者と期限を確認しやすくしました

- Slack・Discord・LINE WORKSで、担当者を一覧で選んだ後に手入力した場合の優先順位と、理由を省略したときの記録を案内します。確認画面では担当者と期限が未指定なら、それぞれ「指定なし」と表示します。
- Discordの入力欄では説明を入力中も残します。Slackでは確認と担当のボタンを読み上げると、操作を取り消す条件も分かります。以前から開いていた入力欄も送信できます。
- LINE WORKSで選択肢に全角数字でも回答できます。共有ルームからの入力は受け付けません。確認内容、本人による確定、権限の再確認、通知の宛先と取得範囲は変わりません。
- 根拠: adapters/common/forms.py、adapters/slack/actions.py、adapters/discord/actions.py、adapters/lineworks/actions.py、docs/guides/LINEWORKS.md、docs/screenshots/slack-gallery/README.md

#### 受け渡し済みの操作をもう一度送るよう案内しないようにしました

- Slack、Discord、LINE WORKSで、保存の最終確認に失敗した場合も最初の要求に対する結果を追跡します。続けて押さずに返信や最新のカードで確認できるよう案内します。
- 処理が中断した場合や結果が分からないときも、成功または失敗と断定しません。操作の権限、確定と承認の条件、スタンプの送信条件は変わりません。
- 根拠: adapters/common/envelopes.py、adapters/common/confirm.py、adapters/common/text.py、tests/adapters/common/test_confirm_publish.py、docs/guides/USER_GUIDE.md

#### 集計条件の後ろにある患者指定と、よく似た施設名を区別します

- 本人向けのコマンドは絞り込み条件が200文字、名前が120文字、名前を含む入力全体が300文字までです。JSONのscope上限は従来どおり200文字です。在宅台帳は「施設ID」「ユニットID」でも指定できます。
- 表示する患者を制限しているときは、人数に「閲覧範囲内」と添えます。保存データが6時間以上前なら、集計結果の先頭で経過時間を知らせます。
- Slackで表示できる区画の上限を超える集計は、本文を分割して本人に表示します。本人向けテキストが4通分を超える場合は省略と絞り込み方法を案内します。設定した取得範囲や権限、送信先は変わりません。
- 根拠: adapters/common/summary.py、adapters/common/text.py、adapters/slack/actions.py、mcs/notify/notify_digest.py、docs/guides/USER_GUIDE.md

#### 空白が続く通知本文を送信できるのに保留する問題を修正

- 空白だけの投稿を避けられない場合は、これまでどおり原文を保って送信を保留します。
- 根拠: mcs/notify/notify_part_chunks.py

#### SlackでMCSの外での対応を記録でき、結果を却下と区別できます

- 同じ候補を対象にした操作でも、対応記録と却下を保存結果で区別します。候補の判定、配信先、承認手順は変わりません。
- 根拠: adapters/slack/actions.py、adapters/common/text.py、tests/adapters/slack/test_mcs_slack_actions.py、tests/adapters/common/test_applied_receipt_text.py

#### 過去の通知IDに不正な文字があっても台帳を開けるようにする

- SQLiteの標準接続でも過去の通知を正しく識別し、再登録を防ぎます。
- 更新通知のIDがUTF-8に変換できない場合や、再通知元のIDが正の整数でない場合、JSONの項目が重複している場合は、その行の重複防止キーを作成しません。
- 根拠: mcs/core/notify_outbox_contract.py

#### 締めの日付と版を選び、処理やバックアップの状態を確認できます

- 同じ日の締め直しが多いときも別の日の記録を表示します。締め時点の投稿数と、現在の閲覧範囲で数えた未集計の部屋数を区別します。
- 台帳の写しとファイル一覧を分けて表示します。締めの承認・記録、閲覧権限、バックアップの作成・保存期間は変わりません。
- 根拠: mcs/views/local_chat/office_status.js、mcs/views/closing_view.py、mcs/ops/local_chat/local_chat_closing.py、mcs/core/local_backup.py、tests/views/test_local_chat_ops.py

#### 職員を検索し、管理権限・外部ID・当番・端末を確認してから変更

- 外部IDはサービスごとに入力を分け、候補の取得に失敗したときは再度読み込めます。当番は終了が翌日なら確認画面にも翌日と表示します。
- 職員の変更で端末がサインアウトされる場合は保存前にお知らせします。常駐画面では管理者が対象の職員を確認してから全端末をサインアウトできます。
- 画面で確認したあとに職員情報が変わった場合は、外部IDや当番の登録・終了と全端末のサインアウトを止めます。管理者の権限、当番の通知条件、職員の認証方法は変わりません。
- 根拠: mcs/views/local_chat/staff.js、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py

#### 台帳・MCSの統計と期間比較を、画面の先頭から選べます

- 台帳は実施・予定・中止を期間別に並べます。下書きは全期間、確認記録のあるお知らせは現在の値と示します。メモを取得できない場合は未取得と表示します。
- 月報では同名の患者や施設をIDで区別し、対象を選んでから集計します。職種や組織の候補が変わった場合は、選び直せます。集計CSVと印刷に個人名を含めません。
- 表示する分類に直接移動できます。スマートフォンでは長い数字を項目ごとに並べます。米ドルの差は元の集計に合わせて小数点以下6桁まで表示します。お知らせ、既読、権限、費用上限は変わりません。
- 根拠: mcs/views/local_chat/statistics.js、mcs/homecare/core/homecare_stats.py、tests/views/local_chat_dom_checks.js

#### 急な訪問の空きを探し、対象と順番を確認して登録

- 今日の空きは今の時刻から探します。必要時間の初期値は60分です。訪問案は1件60分で計算し、担当者と種類は自分で選びます。
- 出発地を指定しない画面では、追加順と直線距離で見積もった移動時間を使います。会議や職員の予定も避け、候補にできない理由を患者ごとに表示します。
- 条件を変えると古い案は無効になります。登録直前に対象の患者、担当者、空き時間と希望を再確認し、重複や変更があればまとめて中止します。通知の宛先や既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/urgent.js、mcs/homecare/core/homecare_proposals.py、mcs/homecare/core/homecare_schedule.py

#### OpenAIの患者コンテキスト・品質修復の既定モデルを GPT-6.2 Sol に変更

- openai_client に gpt-6.2-sol と profile sol62-medium・sol62-high、料金定義 openai-gpt-6.2-sol-2026-12-14（確認日2026-12-14、期限2027-01-13）を追加した。
- gpt-6.1-sol の料金定義と profile は、保存済みの記録と明示設定のために残した。
- この時点のOpenAIの既定の用途別 profile は、患者コンテキストが sol62-medium、品質修復が sol62-high、バックログが luna-medium。患者コンテキストは後の変更で luna-medium になる。
- 根拠: mcs/llm/providers/openai_client.py、docs/guides/CLOUD_LLM.md

#### 運用通知から稼働中のMacで確認手順を開けます

- 候補の版を確認できたときはMacでの更新計画とチャットでの適用前の確認を案内します。どちらも自動で更新しません。
- 設定と遠隔接続のエラーから確認用のコマンドを案内し、外部バックアップの照合用控えを日本語で説明します。
- 根拠: mcs/ingest/health_alert_text.py、mcs/notify/notify_system_text.py、mcs/ops/cloud_cli.py、mcs/ops/mcs_setup.py

#### Anthropic に sonnet-medium を追加し、運用診断の欠損・クラッシュを修正

- Anthropic の PROFILE_DEFINITIONS に sonnet-medium（claude-sonnet-5-5、推論 medium、タイムアウト 600 秒）を追加。
- semantic_observe.py のテキスト表示で jev_effect や queue_ages_s 等が unavailable のときにクラッシュせず未確認表示と終了コード 2 を返すよう修正。
- chat_destination.configured_channels で設定上の Slack チャンネル集合を共通化し、flags/notify.json 経由で gateway が notify_system_target や periodic_summary.target の種別も channel_kinds.json へ記録するよう改善（カード配信ルートは広げない）。
- cloud_provider_cli.py の利用先対話案内文を、現行の provider=auto による複数 API 振り分け・引き継ぎ仕様へ更新。
- 根拠: mcs/llm/providers/anthropic_client.py、mcs/ops/semantic_observe.py、mcs/core/chat_destination.py、mcs/ops/setup/setup_check_warnings.py、mcs/notify/notify_spool.py、hermes_plugin/card_workers.py、adapters/slack/channel_kind.py、adapters/slack/delivery.py、mcs/ops/diagnostics/cloud_provider_cli.py、docs/guides/CLOUD_LLM.md

#### 出力・実績を事業所の画面に出す（月の実績・相手ごとの予定表・渡した記録）

- 根拠: #660、#707、#661、mcs/views/local_chat/homecare.js

#### 投稿集中と投稿の途絶えの基準を患者ごとの60日中央値へ見直す

- 投稿集中は固定の下限を残しつつ、直前60日間を現在と同じ時間幅の重ならない窓へ分けた件数の中央値の3倍と比較します。平常の投稿が少ない患者では従来の固定下限が効き、多い患者では患者ごとの基準が効きます。
- 直前60日の記録になかった職種が2種類以上現れた場合は、同じシグナルの別理由として示します。平常の職種構成が分からない部屋では、この理由だけでは開きません。
- 投稿の途絶えは直前60日間に6件以上の投稿がある患者だけを対象にし、投稿日の間隔の中央値を平常として、少なくとも7日間かつ平常の3倍以上、投稿がない場合に出します。
- 取得できていない状態と観測済みの0件を区別し、未取得・一部未取得・取得失敗に加え、未完了の取得job、本文未取得、返信未取得の記録がある部屋も対象外にします。意味解析などの処理jobや、進行中の定期再確認だけでは対象外にしません。
- 通知と一覧では内部の識別子を出さず、種別を「投稿の途絶え」と表示します。
- 根拠: #527、#528、mcs/signals/signal_detectors.py、mcs/signals/signal_policy.py、mcs/signals/mcs_signals.py、mcs/notify/notify_signal_text.py、tests/signals/test_mcs_signals.py

#### 病名・既往歴とアレルギー・副作用歴を出どころつきで台帳に登録する

- 病名は患者ごとに同じ名前を重複登録できません。終了はその日を含む最後の日で、行は消えず既往歴に移ります。
- 主な病名の付け替えは1つの操作で行われ、患者に同時に2つ以上付くことはありません。
- アレルギー・副作用歴の登録がある種類は「確認してなし」にできません。逆に、登録を追加するとその種類の「確認してなし」は同じ操作の中で取り消されます。
- 病名・既往歴・アレルギー・副作用歴はクラウドの推論へ渡してよい項目に加わりました（出どころの印を伴い、登録された病名を診断と断定させない扱いです）。
- 根拠: #793、mcs/homecare/core/migrations/0017_patient_conditions.sql、mcs/homecare/core/homecare_conditions.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy.js、tests/homecare/test_homecare_conditions.py、docs/specs/homecare-local-inference.md

#### 患者別の情報を再利用するときに原文との一致を厳密に確認

- 原文の取得範囲と、保存された引用を原文の該当箇所に照合する条件は維持します。
- 根拠: mcs/patients/patient_context_plan.py

#### 別の端末で保存された基本情報を入力中の内容と比較

- 保存の結果が分からないときも、同じ患者の記録を読み直して確認できます。比較中に記録を更新することはありません。
- 比較には患者名と台帳IDを表示します。入力欄に反映したあとも、「保存」を押すまで送信しません。さらに更新があれば再度比較できます。閲覧と編集の権限は変わりません。
- キーパーソンの保存で患者の記録が読み直されても、基本情報の比較は表示した時点の内容と版を基準にするため、別の端末で変えた優先連絡先を古い値で上書きしない。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 患者シートで写真と書類の登録先を確認できます

- 新しい画面は、題名や撮影日をURLに含めずに送信します。更新前の画面からの送信も引き続き受け付けます。
- 写真は「写真を見る」を押したときに読み込み、保存した向きに合わせて表示します。PDFは別タブで開きます。
- 登録と取り下げの結果を確認できなかったときは、再送する前に一覧を読み直せます。閲覧専用の固定URLで開ける範囲、通知、既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/patient_files.js、mcs/ops/local_chat/local_chat_files.py、tests/views/test_local_chat_files.py

#### 患者ファイルの写し・復元・保存期間

- 写しは台帳→実体の順。hardlink は使わず、写したあとで内容を確かめます。
- 写しの場所にあるがどの写しの台帳にも載っていない実体は消します。リンクはたどらずリンクだけを消すので、リンク先は消えません。
- 復元は足りない実体があっても止まらず、件数を files_missing で報告します。
- 取り下げ後の保存期間は暫定30日、空き容量の下限は暫定500MB（いずれも所有者判断待ち）。
- 根拠: #704、mcs/core/local_backup.py、mcs/ops/mcs_local_backup.py、mcs/ops/local_chat/local_chat_system.py、mcs/homecare/core/homecare_files.py、mcs/ingest/run_check_housekeeping.py、tests/core/test_local_backup_homecare.py、tests/homecare/test_homecare_files.py

#### 患者の写真・書類を台帳の横に保存し、訪問票で見られるようにする

- 受ける形式は JPEG・PNG・PDF で、先頭のバイトで確かめます（拡張子は信じません）。1件10MBまで、1人20件までの暫定の上限です。
- JPEGは位置情報・サムネイル・コメントの区画と末尾の余りを落とし、PNGは文字・時刻の区画を落とします。写真の向きは落とす前に読んで台帳に残し、画面で正しい向きに出ます。
- PDFは標準ライブラリでは埋め込みの情報を落とせないため、区分「書類」だけで受けます。落としていないことを画面に書いています。
- 取り下げは画面から外す印で、記録は残ります。実体をいつ消すかは #704 の決まりに従います。
- 家の外観の写真に写り込む他人の情報（顔・車のナンバーなど）の扱いは、運用の注意として利用の前に確認してください。
- 1人あたりの枚数・大きさの上限は暫定で、所有者の確認待ちです。
- 根拠: #649、mcs/homecare/core/migrations/0020_patient_files.sql、mcs/homecare/core/homecare_files.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_files.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_files.py、tests/views/test_local_chat_files.py

#### 訪問やお知らせで同姓同名の患者を選ぶ前にIDを確認できるようにする

- 訪問の変更ボタンの読み上げには患者名、台帳ID、時刻を含めます。台帳のお知らせの確認と取り消しでは、対象の台帳IDも確認画面と処理結果に表示します。
- 前日の締めで未確認のまま残った投稿のリンクはMCS IDと投稿IDで区別します。取得範囲、閲覧権限、確認の条件、通知の配信内容は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/schedule.js、mcs/views/local_chat/today.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 患者の保険の別（医療・介護）を期間で登録できるようにする

- 期間は同じ患者で重ならず、続いている（終了日のない）期間は1つだけです。重なる登録や2つ目の「続いている」期間は拒まれます。
- 薬局の事務の職員も登録できます（所有者決定 #623 に従う暫定）。
- 認定の有効期間が近いお知らせは、お知らせの規則（#626）が入ってから乗ります。
- 続いている保険の行は台帳の仕組みで患者に1つだけに保たれ、訪問時の情報（訪問票）にはその日の保険、登録がなければ「未登録」と出ます。
- 根拠: #789、mcs/homecare/pharmacy/migrations/0008_patient_coverages.sql、mcs/homecare/pharmacy/pharmacy_coverages.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_coverages.py

#### キーパーソンを複数人、連絡の順と役割つきで登録できるようにする

- 優先連絡先がキーパーソンの患者は、有効なキーパーソンが1人以上いて連絡の順が1番の人に電話番号がある状態を保ちます。その状態を崩す登録終了・電話の削除・並べ替え・優先連絡先の変更は断られます。
- キーパーソンは1人の患者につき10人までです。登録終了にしても行は残り、あとから確かめられます。
- 連絡先の帳票の「キーパーソン」の列はこれまでどおり1番の人だけで、全員を出す帳票はありません。
- キーパーソンの電話番号と連絡のメモは、連絡先を推論する用途以外ではクラウドの推論へ渡さない項目に加わりました。
- 根拠: #792、mcs/homecare/core/migrations/0016_patient_keypersons.sql、mcs/homecare/core/homecare_keypersons.py、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_outputs.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_keypersons.py、docs/specs/homecare-local-inference.md

#### 台帳の目次から入力中のまま必要な項目に移れます

- 選んだ項目の見出しにキーボードの操作位置も移ります。項目を移っても入力途中の内容を保ちます。
- 台帳を最初に開いたときに、患者の記録と訪問の記録を重複して読み込まないようにしました。保存後は改めて最新の記録を読み込みます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/pharmacy.js

#### 患者に結ぶ会議（退院前カンファレンス）を予定と記録に持ち、決まったことを台帳へ移す

- 根拠: #796、mcs/homecare/core/migrations/0033_patient_meetings.sql、mcs/homecare/core/homecare_meetings.py、tests/homecare/test_homecare_meetings.py

#### 患者の都合（曜日・時間帯の希望）の登録と、希望に合わない予定への警告

- 根拠: #640、mcs/homecare/core/migrations/0030_patient_preferences.sql、mcs/homecare/core/homecare_preferences.py、tests/homecare/test_homecare_preferences.py

#### 患者シートで訪問メモを最後まで読み、関係機関や処方歴を直接開けます

- 基本情報・担当職員・関係機関・処方歴を選ぶと、台帳の該当欄に移ります。入力中の内容を破棄する前には確認します。
- 従来どおり取消しを除く直近3件が対象です。そのうち最新の処方日と同じ日の明細をすべて開き、それ以前の明細は日付を選んで開けます。処方がない場合は保険の登録状況と分けて示します。
- 閲覧権限、登録と確認の条件、通知、既読の扱いは変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/patient_files.js、tests/views/local_chat_dom_checks.js

#### 患者の訪問を日付で絞り、予定や実績の変更を保存前に確認できます

- 予定を入れる日が不在期間に当たるときや、同じ日に別の訪問があるときは、登録前に内容を表示します。個別の変更で施設の巡回から外れる場合も知らせます。
- 申し送りだけの修正には確認画面を追加しません。実施の記録に必要な資格や保存の権限は変わりません。
- どちらの画面から登録しても患者一覧の次の訪問を更新します。320px幅で患者の基本タブ4つが収まるようにしました。
- 根拠: mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/schedule.js、mcs/homecare/core/homecare_api.py、tests/homecare/test_homecare_availability.py

#### まとめ配信で要約待ちを繰り越し、内容がない配信を止める

- 抽出結果をまだ読めない投稿はIDだけをまとめの記録に保持し、後の投稿は通常どおりその回のまとめに入れます。
- 15分の猶予を過ぎても抽出結果がない投稿は、抽出結果ができるまで後のまとめでも「要約待ち」として繰り返し出します。
- 内容のない時刻はチャットへの送信を行いません。朝以外ではまとめの記録だけを更新するため次回の対象範囲は重複しません。投稿も朝の案内の内容もない朝のまとめは記録自体を作らず、次回のまとめが同じ範囲を見直します。
- 根拠: mcs/notify/notify_periodic_summary.py

#### 個人用HTTPSの固定URLは閲覧専用ではなくなり、自分の端末で訪問台帳を編集できます

- 書込みには、接続ごとの本人のTailscaleアカウントの照合、設定時に固定したログインとの一致、このブラウザの職員セッション、Originの一致、CSRFトークンをすべて求めます（登録コードによる登録を除く）。
- 常駐画面の起動引数に、台帳とコマンドの書込み経路（cmd_int・cmd・ledger.db の参照）と自分の端末への制限を両方付けます。
- 職員がいない台帳に `mcs setup remote-enroll --me` で登録した本人は最初の管理者です。更新後は職員や設定の管理など、管理者の操作もできます。
- 個人用HTTPSの設定中に `--read-only` か、`--tailnet-https` を付けない `--my-devices` を指定すると、設定を変えずに止めます。個人用HTTPS以外で `--my-devices` を書込み可能な画面として起動しようとした場合も、起動を止めます。
- 訪問ルートの設定は、閲覧専用の画面と同じく個人用の画面でも使えません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/account_setup.py、mcs/core/mcs_config.py

#### 薬学的管理指導の計画・医師指示・同意・初回説明の記録と見直しの期限

- 確定した計画を変えるときは改訂として下書きに戻り、再確定で新しい版が履歴に残ります。
- 初回訪問の前だけでなく既存の利用中の記録も止めません。指示・同意のない患者の初回訪問への警告は続きの作業です。
- 根拠: #434、mcs/homecare/pharmacy/migrations/0011_care_plans.sql、mcs/homecare/pharmacy/pharmacy_care_plans.py、tests/homecare/test_pharmacy_care_plans.py

#### 処方の写しに入る患者名と対象を事前に確認

- 履歴は処方日と処方IDで区別し、内容・編集・写す・下書き・取消しを分けました。理由は自分で選びます。患者の取り違えを直すときは、元の患者と写す先を確認し、別の患者に元のメモを写しません。
- 処方元をまとめるときは事業所全体への影響を示します。まとめた表記を分けて戻せるようにしました。まとめ先を別の処方元にまとめる操作を防ぎ、前回との比較では同じ処方元にまとめた記録を優先します。
- 保険と回数の例外は台帳の独立した項目に移しました。処方の画面は単独で読み直せます。
- 出力の記録を残してから文を返す条件は変わりません。職員の認証、MCSの取得・通知・既読化の設定も変わりません。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/homecare/pharmacy/pharmacy_copy.py、docs/guides/LOCAL_CHAT.md

#### 保険と回数の例外の適用日、同じ建物の候補を確認

- 保険と例外を別々に読み直せます。登録、修正、終了の前に対象患者と期間を確認できます。
- 算定の確認で集計月、実施済みの種類別の回数と対象の合計、月初の例外を区別できます。届出の記録なしや距離の未取得を明記します。回数の数え方は変わりません。
- 同じ建物の候補を確認するときは2人の氏名・台帳ID・住所を示します。職員が選んだ回答を記録し、後から訂正できます。どちらかの患者や回答が確認後に更新されたら保存を止めます。
- 認証・取得範囲・通知・既読化の設定は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_insurance.js、mcs/views/local_chat/pharmacy_requirements.js、mcs/homecare/pharmacy/pharmacy_requirements.py、docs/guides/LOCAL_CHAT.md

#### 処方の保存前に、患者と薬剤ごとの用法・服用期間を確認

- 職員が手で直した内訳や終了日を自動入力で上書きしません。応答が遅れた場合も新しい入力を優先します。
- 用法と用量の読み取りでは、入力した文をURLに含めず、この画面から送ったことを確かめます。既存の読み取り規則と従来のAPIは維持します。
- 編集中の処方と保存済みの処方を区別し、服用期間を確定する操作は薬剤師だけに表示します。確定には従来どおり薬剤師の資格と保存した版の一致が必要です。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_editor.js、mcs/homecare/pharmacy/pharmacy_api.py

#### 計画書に選んだ計画と版が出るように修正

- 確認後に台帳や処方が変わり書面が一致しなくなった場合は発行を止めます。発行記録には患者と計画の番号、版を残し、本文は含めません。
- 病名は終了分を区別し、処方は取消しを除く直近5件までと明記します。書面に使う病名・保険・処方・担当者は従来どおり発行時の台帳から取得します。
- 別ウィンドウを使わず画面内で印刷・保存できます。下書きは見出しと透かしで区別します。
- 根拠: mcs/homecare/pharmacy/pharmacy_plan_document.py、mcs/views/local_chat/pharmacy_documents.js、tests/homecare/test_pharmacy_plan_document.py

#### 訪問前に処方と訪問記録の根拠を確認

- 訪問記録の日付表示を修正しました。以前の訪問は日付検索と「以前の訪問を表示」で選べます。同じ訪問の二重登録を防いで、記入中に日時や担当が変わった場合は保存を止めます。
- 項目ごとの文字数と残薬の入力を確認できます。下書きの保存・薬剤師による確定・理由付きの訂正を分け、訂正履歴を閲覧できます。作成済みの報告の本文は自動で変わりません。
- MCSの取得・通知・既読化と職員の権限は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy_records.js、mcs/homecare/pharmacy/pharmacy_records_reports.py、docs/guides/LOCAL_CHAT.md

#### 訪問の種類を点数表の区分すべてに広げる

- 月の回数・週の回数の数え方にどの種類が入るかは薬局モジュールが宣言で持ち、予定チェックの機能が同じ宣言を使います。
- 訪問の回数を種類ごとに数える読取りを足しました（算定の可否は決めません）。緊急の訪問は定期の訪問の回数に数えられません。
- 月・週の回数の集計に緊急の訪問は入りません。回数の決まりは定期の訪問にだけ掛かるためで、緊急の訪問は種類ごとの件数では数えられます。
- 根拠: #790、mcs/homecare/pharmacy/pharmacy_module.py、mcs/homecare/core/homecare_modules.py、tests/homecare/test_homecare.py、mcs/homecare/pharmacy/pharmacy_counting.py

#### 患者の計画を見直すときに、確定した版と今の記載を比べられます

- 台帳の病名と計画の病名を区別し、計画書に使う4項目を示します。処方の違いには比較した処方の番号と日付を添えます。計画の更新後に新たに入力した訪問記録を別に表示します。
- 下書きの作成と編集は有効な職員、確定は薬剤師が行います。確定済みの計画だけを見直しで下書きに戻せます。選択中の患者・計画・版に合わない履歴の取得や同じ計画の二重確定を防ぎます。日付は年月日の順にハイフンで区切った実在日を受け付けます。
- 計画と確定時点の内容を保存する形式、見直し期限の計算、通知・既読化・承認の条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_plans.js、mcs/homecare/pharmacy/pharmacy_care_plans.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_care_plans.py

#### 処方の内容を文字で写せるようにし、どの処方からでも下書きを作れるようにする

- 写す操作は処方の記録を変えません。取り消し済みの処方は文字の先頭に「取消し済み」と理由が入ります。
- 前回との違いは、同じ処方元（なければ同じ患者）の1つ前の有効な処方と薬ごとに比べ、「追加」「今回の処方に記載なし」「変更（前 → 後）」で出ます。
- 別の患者への下書きを開けるのは、取消しの理由が「患者の取り違え」の処方だけです。処方を患者の間で動かす操作はありません。
- 写す文字の先頭には、後の変更で「患者名」の行が入ります（全体・前回との違い・1行のすべて）。
- 根拠: #684、mcs/homecare/pharmacy/migrations/0007_copied_from.sql、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/core/homecare_outputs.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_copy.py

#### 服用開始日をまとめて入れ、服用終了日を自動計算し、薬剤師が服用期間を確定する

- 服用終了日の計算は「服用開始日＋日数−1日」（1日目は服用開始日）で、計算はサーバーの1か所にあります。人が直した日はそのまま残ります。
- 服用開始日のない行は見込み日を出せません。服用開始日が空の処方を返す読取りを用意しました（患者の一覧やお知らせへの表示はそれらの機能と一緒に入ります）。
- 根拠: #791、mcs/homecare/pharmacy/migrations/0006_period_confirmations.sql、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_periods.py

#### 次回処方の見込み日と、見込みと実際の差からの「幅」

- 差は2組以上あるときだけ出します。幅の調整は参考で、処方日の確定ではありません。
- 根拠: #624、#714、mcs/homecare/pharmacy/pharmacy_expected.py、tests/homecare/test_pharmacy_expected.py

#### 処方の薬の行に区分・服用の時点・1日の量を持たせ、用法から規則で読んで埋める

- 規則で読めるのは決まった書き方だけで、推論は使いません。読めない型は空で返り、誤って読むことを避けます。
- 規則の読みを人が直して保存すると「人が入れた」印（manual）になり、規則の読みをそのまま保存すると rule の印が残ります。
- 用量が適切かどうかの判断や飲み合わせの警告は行いません。
- 根拠: #683、mcs/homecare/pharmacy/migrations/0005_line_kinds.sql、mcs/homecare/pharmacy/pharmacy_usage.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_usage.py

#### 処方元（医療機関・診療科）を1つの記録にまとめる

- 処方医は処方元の鍵に入れません。医師が交代しても同じ処方元です。診療科が違えば別の処方元です（#621 の決定が出るまでの暫定）。
- まとめる操作は処方の行を書き換えず、まとめの印だけを動かします。戻せば元の数え方に戻ります。まとめの権限は登録済みの活動中の職員です（権限の表ができるまでの暫定。管理者だけにする案を所有者確認中）。
- いままでの処方でまだ結ばれていないものは、管理者の操作（source.backfill）でまとめて結べ、結んだ件数が監査に残ります。
- 法人の種類などを除いて同じになる組や一方が他方を含む組が候補に出ますが、候補に出ただけでは何もまとまりません。
- 根拠: #682、mcs/homecare/pharmacy/migrations/0004_rx_sources.sql、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_sources.py

#### 誤って入れた処方・不要になった処方を取り消せるようにする

- 取消しの理由は、患者の取り違え・入力の誤り・出し直しで不要・二重の登録・その他の5つです（所有者確認前の暫定の区分）。「その他」では理由のメモが必須です。
- 出し直しで不要のときは、後の処方を関連付けられます。関連付けられるのは同じ患者の、取り消されていない処方だけです。
- 取り消した処方は直せません。直したいときは先に取消しを戻してください。処方を患者の間で動かす操作はありません。
- 取消しを実行できるのは、処方を入力できる職員と同じく登録済みの活動中の職員です（権限の表ができるまでの暫定）。
- 根拠: #681、mcs/homecare/pharmacy/migrations/0003_prescription_voids.sql、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_voids.py

#### 更新前バックアップを直近3件にローテーション

- preupdate-* バックアップの削除はこれまで24時間の猶予だけで決まっていましたが、同日の更新が重なると猶予内のコピーが件数制限なく残っていました。
- backup_path が state に記録されるまでの競合（最大20分）を避ける1時間の窓を過ぎた参照なしコピーは、新しい順に3件を残して削除します。
- 24時間を過ぎた参照なしコピーはこれまで通り件数に関係なく削除します。
- 整理は run.lock を保持する日次の保守処理（housekeeping）でも実行し、日次コピーが容量不足で見送られた状態でも回復できるようにしました。
- 根拠: mcs/core/local_backup.py、mcs/ops/update/update_apply.py、mcs/ingest/run_check_housekeeping.py

#### 訪問前の1枚を患者の詳細に出す

- 根拠: #654、mcs/views/local_chat/pharmacy.js

#### 訪問前の1枚（決まった並べ方）: 処方の違い・見込み日・前回の持ち越し

- 根拠: #654、mcs/homecare/pharmacy/pharmacy_previsit.py、tests/homecare/test_pharmacy_previsit.py

#### iPhoneや別のMacを最初の閲覧端末として登録できます

- このMacでブラウザを開く場合だけ、固定URLへ実際に接続してから登録リンクを発行します。
- 接続元と職員の認証、閲覧範囲、読み取り専用の制約は変わりません。
- 根拠: mcs/ops/setup/remote_access_setup.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/mcs_local_chat.py

#### 抽出チェックで重要な項目を優先して確かめる

- 優先する項目: meds の action が stop・decrease・increase・change・start、negated が真の項目、symptoms の severity が severe。緊急度は従来どおり別の設問で必ず確かめる。
- 選んだ項目は各セクションの中で元の順序のまま設問にするため、枠に収まるセクションの設問IDと項目の対応は変わらない。
- 依頼の設問（最大4件）はこの優先の対象外。
- 根拠: mcs/semantic/semantic_qc.py

#### 抽出チェックで依頼の裏付けも確かめる

- 依頼の設問は他の項目と同じ文と判定の閾値を使い、設問IDは r0〜r3。緊急度の設問の後に置くため、既存の設問のIDと順序は変わらない。
- 抽出チェックの被覆（coverage）の requests の検査数を数え、依頼が4件を超えると capped を真にする。
- 処理経路の表示と保留中のスキップの照合は、保存された結果が依頼に回答しているかで設問の組を決める。
- 根拠: mcs/semantic/semantic_qc.py、mcs/notify/processing_route.py

#### 質問の形で原資料を検索したとき、「記録」や「投稿」で終わる語を途中で切らない

- 「について」「に関する」「の変化」などの区切りがない質問（例:「最後の残薬はいつ？」）は、これまでどおり末尾の言い回しを取り除いて検索します。
- 根拠: mcs/notify/notify_task_views.py

#### 過去の投稿やまとめを読んでいる間は自動更新を待ちます

- 1分ごとと画面に戻ったときの公開スナップショットの確認、MCSの取得範囲、既読状態、解析と通知の条件は変わりません。
- 「更新あり」は、選んだ患者以外の記録や集計に変更があった場合も表示されます。入力を保存してから操作してください。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/summary.js

#### 予定表を発行する前に、相手と掲載内容を確認できます

- 患者・家族、施設、関係する事業所の予定表を選べます。患者を絞り込んだときは、その範囲の患者だけを候補にします。事業所向けには、まだ始まっていない関係や開始前の訪問を含めず、同じ訪問の重複を除きます。
- 「掲示」での記録を修正しました。発行・受け渡し・月の確認で、確認後に内容が変わった場合は最新の記録を読み直すよう案内します。発行は印刷前に記録し、自動送信しません。
- 月の実績では中止した予定を重複の候補から除き、患者別に日付・時刻・担当・状態を表示します。請求や算定の可否は判定しません。
- 根拠: mcs/views/local_chat/monthly_outputs.js、mcs/views/local_chat/recipient_output.js、mcs/homecare/core/homecare_recipient_schedules.py、mcs/homecare/core/homecare_monthly.py、tests/homecare/test_recipient_schedules.py

#### 渡す相手ごとの予定表（患者・家族向け、施設向け、関係する事業所向け）と「前に出した予定表と違う」の一覧

- 出すのは印刷用の面までで、メール・FAX・MCS への送信は行いません。
- 時間帯は午前・午後・夕方以降で、時刻の決まっていない予定は「時間未定」です。
- 根拠: #660、mcs/homecare/core/migrations/0026_schedule_output_summaries.sql、mcs/homecare/core/homecare_recipient_schedules.py、tests/homecare/test_recipient_schedules.py

#### 患者や施設の切り替え時に、入力中の欄へ戻れるようにしました

- 別の行に下書きがある場合は一覧の再表示を保留し、読み直す操作を案内します。
- 途中で閉じた追加欄は開き直せます。編集を続けるときは変更した欄へ戻ります。
- 入力の比較には表示中のフォームだけを使います。端末の保存領域への下書きの保管や自動送信はしません。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/meetings.js

#### 復旧後の動作確認に失敗したときも監視の警報が届くようにしました

- 既存の動作確認の結果を、全体の状態と通知文の両方に反映します。失敗した処理の詳細や個人情報は通知文に含めません。
- mcs update status で、更新を実行せずに現在の版と更新履歴を確認できます。
- 根拠: mcs/ingest/health_report.py、mcs/ingest/health_alert_text.py、mcs/ops/mcs_cli.py

#### 関係する事業所（医療機関・訪問看護・居宅介護支援など）と担当者の連絡先の台帳、患者との関係

- 担当者の氏名は空でも登録できます（職種と時間帯だけの窓口）。
- 根拠: #642、mcs/homecare/core/migrations/0029_organizations.sql、mcs/homecare/core/homecare_organizations.py、tests/homecare/test_homecare_organizations.py

#### 医師・ケアマネジャーへの報告を薬局の患者の詳細で作れるようにする

- 根拠: #794、mcs/views/local_chat/pharmacy.js

#### 依頼の対象と変更点を確認し、応答が途切れても処理結果を照合できます

- 作成・変更の前に患者名、MCS ID、起点の投稿、件名、担当、期限、変更する状態や理由を表示します。確認を取り消した場合は入力内容を保持します。
- 送信後の応答が不明なときに、同じ操作番号で処理結果だけを照合できます。既存の承認・理由・記録照合と、同じ内容だけ再送できる条件を維持します。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### 訪問薬剤管理の算定要件の確認を補助する読取り

- 根拠: #442、mcs/homecare/pharmacy/migrations/0013_building_confirmations.sql、mcs/homecare/pharmacy/pharmacy_requirements.py、tests/homecare/test_pharmacy_requirements.py

#### 算定の確認を薬局の患者の詳細に出す

- 根拠: #442、mcs/views/local_chat/pharmacy.js

#### 複数の端末から固定URLを同時に開きやすく

- 常駐画面のスクリプトとスタイルをそれぞれ1ファイルにまとめ、対応するブラウザには静的な画面ファイルを圧縮して送ります。患者情報や登録内容は含めません。
- Tailscale専用IPへの直接接続では、処理枠がふさがったときは最長1秒だけ空きを待ちます。接続元と職員の認証、同時処理の上限、職員ごとの閲覧範囲は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_assets.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/mcs_local_chat.py、tests/views/test_local_chat.py、tests/homecare/test_homecare.py、tests/ops/test_tailnet_https.py

#### 別端末での登録と認証が切れたときの再登録

- 表示中は1分ごと、タブに戻ったとき、閲覧や保存を求めたときにサーバーの応答を確認します。認証が失効したときは未保存の入力も閉じます。通信断や個別の権限による拒否だけでは入力を閉じません。
- 同じブラウザの別タブにはサインアウトを知らせ、各タブがサーバーで認証の状態を確かめます。ほかの端末のログインは維持します。
- 常駐画面で本人を確認する条件、登録コードやセッションの期限、閲覧・保存の権限に変更はありません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat/enroll.html、mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/staff.js、docs/guides/LOCAL_CHAT.md、tests/homecare/test_homecare.py、tests/views/local_chat_dom_checks.js

#### 統合マージで消えた在宅協力薬局の画面とLoop候補の採用操作をローカル画面へ戻す

- 在宅協力薬局の画面では、v1.5.0の制度利用・患者情報・代行案件・直接連絡・事故等の記録・月次精算・実績報告の表示と入力を戻します。入力フォームは現在の台帳の共通フォームを使うため、未保存の入力の保護と、項目ごとの誤りの表示が他の台帳と同じ動作になります。
- Loop候補の依頼の作成画面には、候補の引用、元の投稿を展開して読む欄、同じ依頼であることを確認するチェックが付き、送信前の確認画面に採用する候補の番号を表示します。
- 台帳・施設画面の目的別タブ、施設画面の折りたたみ、訪問日の印刷出力の別カード化は戻しません（選択肢でのEnterによる送信の防止は戻します）。これらはv1.5.0の変更記録に書かれていますが、現在の画面では台帳の目次などに置き換わっています。
- 入力欄に保存済みの値0を表示するとき、空欄ではなく0と表示します（v1.5.0の動作）。交通費0円などの金額が空欄に見えないようにするためです。
- 在宅協力の一覧で患者名を押すと、他の患者リンクと同じ画面遷移で患者台帳の「在宅協力薬局」の節を開きます。アドレスも患者台帳になり、「更新」で在宅協力の一覧へ戻りません。
- 在宅協力の一覧は事業所全体の記録を表示します。選んだ患者の範囲の外の行は「（選んだ範囲の外）」と示し、「全体に切り替えて開く」から開けます。閲覧権限の検査は変わりません。
- 文面をクリップボードへ入れられなかったとき（Safariなど）は、取得した文面を選択できる読み取り専用の枠に表示します。成功したときだけ「写しました」と表示します。
- 「空欄の患者登録に反映」の後は患者台帳全体を読み直し、基本情報フォームが反映後の値と版になります。未保存の入力があるときは、読み直す前に確認します。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/today.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/index.html、mcs/ops/local_chat/local_chat_assets.py、tests/views/local_chat_dom_checks.js、mcs/views/local_chat/homecare.js

#### 締め履歴の閲覧記録と範囲の絞り込み、空き検索・提案確定・報告書面の画面の不具合を直した

- 閲覧記録を残せない状態では締め履歴・持越しの応答を止める（従来は記録なしで返っていた）。
- 空き検索は応答の入れ子の職員ごとの表を読む（従来は数値を時間帯として扱い止まっていた）。
- 提案の確定は確認の問い合わせが画面のボタンと衝突して送信されなかった不具合を修正。
- 報告の書面は HTML の本文を開く（従来はオブジェクトが表示されていた）。
- 訪問の提案は職員のすでに入っている訪問の時間帯を置かない（従来は重複した予定が警告なしに残り得た）。
- 空きの検索の窓は終業の時刻で閉じる（従来は終業後の予定の手前まで窓が伸び、終業をまたぐ移動を選べた）。
- 提案で見送った患者への移動時間は次の患者の開始を遅らせない。
- 担当未定の訪問の移動フォームが先頭の職員を自動選択し、日付だけを変えるとその職員が担当になっていた不具合を直しました。担当なしの選択肢を明示し、選ばない限り担当は変わりません。
- 退職・非稼働の職員が担当の訪問は、移動フォームに現在の担当が表示されず日付だけの移動で担当が消えていた不具合を直しました（非稼働の担当は選択肢に残ります）。また、移動前の警告の確認で「担当なし」を選んでも元の担当で判定していた不具合を直しました。
- 根拠: #893、mcs/ops/local_chat/local_chat_closing.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy.js

#### 確認画面で文字を拡大しても保存と戻るのボタンを押せるようにする

- 端末の向きや文字の大きさを変えたときも、入力中の欄に移動し、スクロールが必要な確認内容にキーボードで移れます。氏名が長く表示しきれない場合も、省略せずスクロールして読めます。
- 各操作の権限、保存前の確認、理由の入力条件、保存先は変わりません。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js

#### 巡回中の確認・やり直し操作がブラウザで使えるようになりました

- 前後の投稿へ移動するボタンを設けました。送信中はほかの操作を止め、同じ記録の二重送信を防ぎます。
- 操作できる利用者と確認・取り消しの条件は変わりません。閲覧専用の画面では記録操作はできません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.css

#### 巡回の人数を職員の1日の目安に重複して数えないようにしました

- 1日の目安を超えるときの注意表示と予定の点検が対象です。保存の可否、訪問の実施記録、算定、通知、既読化、取得範囲に変更はありません。
- 根拠: mcs/homecare/core/homecare_availability.py、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_api.py、tests/homecare/test_homecare_rounds.py、docs/guides/LOCAL_CHAT.md

#### 巡回で古い返信と最後の記録まで確認できます

- 以前の返信を追加で読み込み、返信の取得に失敗したときはその場で再試行できます。
- 巡回の最後に、今回の患者・投稿番号・記録内容の一覧を表示します。やり直せる操作の横に対象を表示します。MCSの外での対応記録は従来どおり取り消せません。
- 患者ごとの閲覧範囲、記録の承認条件、通知、既読化は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/today.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 個別の訪問ルートで台帳IDを確認でき、拡大しても番号と時刻を読み取れるようにする

- 文字を拡大してもルートの番号と時刻は途中で折り返さず、幅が足りなければ訪問先を下に表示します。巡回で除外された人やほかの訪問がある人の案内にも台帳IDを添えます。
- 台帳IDはこのMacでルートの結果に付けます。地図サービスを使うには引き続き設定と送信操作が必要です。外部へ送る項目、印刷とCSVの列、出力の記録、取得範囲と操作権限は変わりません。
- 根拠: mcs/homecare/core/homecare_route.py、mcs/views/local_chat/schedule.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js、tests/homecare/test_homecare.py、tests/homecare/test_homecare_rounds.py、docs/guides/LOCAL_CHAT.md

#### 在宅ケアのAPIの経路を宣言的な registry へ移した

- #933。core・薬局の両方のAPIで同じ registry 契約を使い、経路の追加は registry 1項目と domain handler の追加で済む。関数内 import は循環回避が必要なものだけに絞った。payload の形と異常系の応答は contract test が固定する。
- 根拠: #933、mcs/homecare/core/homecare_registry.py、tests/homecare/test_homecare_route_registry.py

#### 患者別の解析を再開するための要約を、不正な完了記録から保護する

- 完了記録の真偽値と参照元の一致を確認します。分割した結果が全範囲を覆う場合は従来どおり保護を解除します。
- 根拠: mcs/core/patient_context_scan_snapshot.py

#### 期間を選んで予定をまとめて確かめる「予定チェック」（重なり・入れ忘れ・担当なし）

- 施設の訪問の子は親と同じ時刻なので、同じ束（巡回）の中では重なりにしません。
- 判定は作成・変更のときの警告（#441）と同じ読取りを使い、2か所で判定しません。
- 根拠: #646、mcs/homecare/core/migrations/0025_check_dismissals.sql、mcs/homecare/core/homecare_checks.py、tests/homecare/test_homecare_checks.py

#### 予定表を渡した事実の記録と「渡した後に予定が変わった相手」の一覧

- FAX・郵送は「送った」までの記録で、「届いた」「読んだ」とは書きません。
- 期間の過ぎた版は比べません。
- 根拠: #707、mcs/homecare/core/migrations/0027_schedule_handovers.sql、mcs/homecare/core/homecare_handovers.py、tests/homecare/test_homecare_handovers.py

#### 日の面に時間の軸と予定の移動の操作を足す

- 根拠: #694、mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_api.py

#### CSDC共有契約の固定コピーを正本へ再同期

- provision schema/vectors・diagnostics schema・restart-registration vectors・telemetry schema/READMEを中央正本と同じbytesに更新しました。
- diagnostic_contractのPlatformFault component受理enumを正本schemaへ追従させ、web/mcs-auto/mcs-auto-publicationを受理できるようにしました(製品が送信する内容は変わりません)。
- artifact-manifest.schema.jsonは製品側の実行・試験コードが参照しないため収録しません。source_sha256の出典hashはOpenAPIと同じく非収録の出典記録として扱います。
- telemetry/README.mdをsources.jsonの台帳へ追加し、記録漏れを埋めました。
- mcs-auto/v3の契約treeは既に全件byte一致であることを確認しました。
- 根拠: adapters/sdc/contracts/sources.json、adapters/sdc/contracts/provision/、adapters/sdc/contracts/telemetry/

#### SDCの通信が途中で切れたときに成功と誤認しない

- HTTPの例外を既存の通信エラーに変換します。送信先、送信内容、承認条件は変わりません。
- 根拠: adapters/sdc/transport.py

#### 状態監視テレメトリにホスト資源・ローカルLLM・抽出世代カバレッジの3項目を追加

- host は cpu_count・load1/5/15・mem_total_bytes・mem_free_pct・swap_used_mb・swap_total_mb の数値だけです。
- llm は loopback の llama-server を2秒以内の読取りでprobeし、health(固定code)・slots_total・slots_busy を点数します。失敗・不正な応答は unknown として項目ごと省略し、健全とは表示しません。停止からの経過秒数は LLM lane 自身の回路記録(llm_health.json)から計算します。
- extraction は health.json の extract_v2_coverage から current・eligible・poison_gated の件数だけを写します。
- probe の結果はテレメトリの収集だけに注入し、心拍・棚卸など他の経路へは載せません。
- 同意は項目ごとの既存の仕組みのままで、新項目だけを選んで有効化することもできます。
- 根拠: adapters/sdc/telemetry.py、mcs/llm/transport/local_llm.py、mcs/ops/sdc/sdc_cli.py、mcs/ops/sdc/sdc_telemetry_cli.py

#### 意味解析と抽出監査の失敗を人の操作なしで上限付きに再処理する

- 元の投稿の変更やジョブ形式の版の更新で入力が変わったときは、人の追加試行・再試行の指示IDに加えて、自動再試行の回数（auto_retry）と最後に再試行したときの実行世代も消します。再処理の巡回が新しい実行世代でジョブを入れ直しただけのときは、試行回数は新しくなりますが自動再試行の回数は残します。同じ入力の再投入では回数を残し、上限に達したジョブは失敗のままです。
- 上限に達した意味解析のジョブは、最後の自動再試行のときと実行世代（execution_generation）が違う場合に限り、1回だけ再試行します。実行世代を記録していない既存の上限到達ジョブは、更新後に1回だけ対象になります（1回の実行の上限を超える分は次回以降に回ります）。抽出監査のジョブには、この実行世代による再試行はありません。
- 取込み保留で隔離した不正な形式のジョブと、人が退役させたジョブは、これまでどおり自動再試行しません。
- 抽出の回で選んだ投稿・保存・失敗がどれもなく（選んだ件数を報告した回に限る）、新着に絞った回（意味解析を優先する期間の新着だけの回と、その中で承認済みの投稿を加える回）でもなく、患者コンテキストも完了しなかった回だけ（意味解析を優先する期間中も、古い投稿から選ぶ回は対象）、意味解析を最大8件・新しいジョブを始めるのは600秒以内（実行の停止時刻まで）でまとめて処理します。それ以外の回は従来どおり1件です。バックログ用の枠で動き、新着用の予約・患者コンテキストの走査の上限（直近1時間の70%）・レーン2の抽出の下限（50%）は変えません。設定項目は増えません。
- 常駐レーンの停滞判定（80分）の目安は約69分になり、判定の基準は変わりません。
- 根拠: mcs/core/ledger/ledger_semantic_sources.py、mcs/semantic/semantic_drain.py、mcs/extract/llm/extract_llm_resident.py

#### 常駐画面の利用範囲と設定変更の影響を保存前に確認できるようにする

- mcs settings edit は現在値と手順だけを表示します。設定の診断と稼働状態の確認、変更案と承認後の保存を分け、ヘルプを用途別に整理しました。
- 通知のプレビューで残る情報と朝の配信項目を初期設定と同じ言葉で説明します。端末上では日本語で折り返し、出力をファイルに保存するときは朝の設定名を維持します。
- --set の値がJSONとして読めないときは入力値をエラーに載せず、何個目の引数を直すかを案内します。JSONの出力形式、設定値と既定値、通知の動作、常駐画面の権限、人の承認条件は変更しません。
- 根拠: mcs/ops/commands/cli_args.py、mcs/ops/settings_cli.py、mcs/ops/setup/setup_wizard.py、tests/ops/test_settings_cli.py、docs/guides/SETTINGS.md

#### 初期設定で通知先と外部送信の条件を確認しやすくしました

- 登録済みのMCSログインIDは設定時に再表示しません。辞書の承認者は引き続き承認時に明示します。
- 通知プレビューで氏名を伏せても本文中の氏名は残ること、Slackの投稿はスレッドの設定にかかわらずスレッドを使うこと、アーカイブ時間は保存のみであることを明示しました。
- 追加処理の設定がオンでもキーがなければ送信できないことと、サービス別の日・月の費用上限を確認できます。
- 登録、承認、保存の操作と初期値、通知内容、送信項目、送信条件は変わりません。
- 根拠: mcs/ops/setup/setup_wizard.py、mcs/ops/commands/cli_args.py、mcs/ops/sdc/sdc_cli.py

#### slack-sdk 3.49 への更新で通知が送れなくなる問題を防ぐ

- 根拠: adapters/slack/standalone.py

#### スマホで文字を大きくしても患者名とMCS IDを確認しながら投稿を検索できるようにする

- 最新の投稿や検索結果の先頭が、画面上部に固定したボタンの下に隠れないようにしました。
- 画面を回転したときは、入力中の文字や選択範囲を保ち、操作中の欄まで移動します。横向きのスマホでは下のメニューの余白を抑えます。
- 検索の対象と結果、取得範囲、患者を閲覧できる条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 保存済みの記録を読むコマンドと通知の起動方法を日本語で確認できます

- 取得状況や検索を一覧の先頭に置き、投稿検索の時刻指定と統計の期間指定の違いを示します。
- 引数、JSONの出力形式、終了コード、通知先、取得範囲、承認条件は変わりません。
- 根拠: mcs/views/mcs_view_args.py、mcs_standalone/__main__.py、adapters/lineworks/__main__.py

#### 原資料を読んだ後に元の検索範囲へ戻れます

- 検索の続きでは、その範囲の件数だと分かるように表示します。検索対象、表示件数の上限、原文や添付の取得範囲は変わりません。
- 根拠: mcs/notify/notify_action_views.py、mcs/notify/notify_task_views.py

#### 職員の稼働（曜日・時間帯・1日の目安件数）の登録と、稼働外の予定への警告・週40回の確認集計

- 週40回の集計は定期の訪問の系を含み、緊急の訪問は別です（#790 の数え方に合わせています）。
- この集計は一次情報の正本どおり薬剤師ごとの実績の把握のためで、40回を超えても書込みは止まりません。
- 根拠: #441、mcs/homecare/core/migrations/0024_staff_availability.sql、mcs/homecare/core/homecare_availability.py、mcs/homecare/pharmacy/pharmacy_counting.py、tests/homecare/test_homecare_availability.py

#### スタンプ操作者の設定に誤りがあると設定検査が中断する問題を修正

- 操作者の形式を確認してから重複を調べます。
- 根拠: mcs/stamps/stamp_contract.py

#### Slackで投稿ごとのスタンプ取得状態を一度だけ表示します

- 薬剤ボタンを読み上げるときは、カード内の何件目の投稿か、結果は自分にだけ表示されることを伝えます。
- 根拠: mcs/notify/notify_render.py、mcs/notify/notify_card_renders.py、adapters/slack/presentation.py

#### スタンプの送信先と結果を同じ投稿の各表示で確認できます

- スタンプを取得できていない投稿では、その状態を示します。理由の入力、送信できる職員、共有アカウント、承認条件、送信先と記録の照合方法は従来どおりです。
- 台帳のタイムラインからも対応するMCSの投稿と返信を開けます。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js

#### Slack 接続のSDKを slack-sdk 3.50.0・slack-bolt 1.31.1 へ更新

- slack-sdk は 3.49.0 から 3.50.0、slack-bolt は 1.31.0 から 1.31.1 へ更新します。
- 上流の変更は API メソッドの追加と不具合の修正だけで、RTM の非推奨化はこの接続で使っていない経路です。
- 根拠: deployment/requirements-standalone.txt、deployment/requirements-standalone.lock

#### 独立接続のSDKとCIのアクションを更新

- deployment/requirements-standalone.txt の3つの pin を更新し、deployment/requirements-standalone.lock の sha256 を uv pip compile の生成結果で記録しました。ほかの10個の依存の版とハッシュは変えていません。
- slack-sdk 3.49.0 は応答ごとに HTTP エラーの確認（raise_for_status）を呼ぶようになったため、独立接続の Slack 通信の応答にこの確認を渡すようにしました。これが無いと 3.49.0 では Slack への通信がすべて失敗します。通信先の制限・proxy 不使用・リダイレクト拒否・再試行なしの条件は変えていません。
- GitHub Actions の astral-sh/setup-uv を v10.4.2、anthropics/claude-code-action を v1.0.295 のコミットへ固定し直しました。どちらも公開タグが指すコミットと一致することを確認しています。
- Dependabot の PR #908〜#912 を1つにまとめたものです。
- 根拠: deployment/requirements-standalone.txt、deployment/requirements-standalone.lock、tests/meta/test_standalone_sdk_hashes.py、tests/meta/test_stab_ci_workflows.py、adapters/slack/standalone.py、integration/test_standalone_slack_sdk.py

#### 統計の面を追加 — 台帳の数字を1面に集めて表示

- 数字はすべて事実の集計で、請求や算定の判断は人が行います。週40回の確認は目安であることを画面に明記しています。
- 読取りだけで、台帳は一切書きません。
- あわせて画面の部品（el）が4番目以降の子を落としていた不具合を直し、急な訪問・出力などの面で入力欄やボタンが出ていなかった問題を解消しました。
- 週の集計は月をまたぐ週も正しく数え、職員の週の件数は週の残りに入っている予定も数えます（負荷の確認は週の途中でこそ意味があるため）。
- 根拠: mcs/homecare/core/homecare_stats.py、tests/homecare/test_homecare_stats.py、mcs/views/local_chat/homecare.js

#### 候補の一覧を事業所の画面に出し、採用・不採用を画面から決められるようにする

- 根拠: #631、#706、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_post_suggestions.py

#### 候補（確認待ちの提案）の器と、採用・不採用の経路

- 根拠: #631、mcs/homecare/core/migrations/0032_suggestions.sql、mcs/homecare/core/homecare_suggestions.py、tests/homecare/test_homecare_suggestions.py

#### まとめ配信で朝の確認事項と要約の元投稿を開けます

- 閲覧範囲に含まれる患者に名前とMCS IDを表示し、携帯画面でも区分名で絞り込めます。読み込みに失敗したときは、それまでの表示を残して読み直せます。
- 朝のまとめでは訪問予定のある患者にも自分宛の返信記録が見つからない場合を併記します。通知と画面で確認理由をそろえ、時刻・配信先・取得範囲・通知設定・既読化・承認条件は変えていません。
- 根拠: mcs/views/local_chat/summary.js、mcs/views/periodic_summary_view.py、mcs/notify/notify_periodic_summary.py

#### まとめ配信の設定ミスで送信待ちの通知が失われる問題を修正

- 朝のまとめの記録と送信待ち・受付済みの通知を照合するときは、整数の記録IDだけを使います。
- 根拠: mcs/core/summary_schedule.py、mcs/notify/notify_periodic_summary.py

#### Macのログイン時に閲覧専用画面を起動できない問題を修正しました

- アカウントを確認できない場合は、これまでどおり個人用画面を開きません。接続範囲や職員認証の条件は変わりません。
- 根拠: mcs/ops/setup/remote_access_setup.py

#### macOSで専用IPの待ち受けを正しく確認できるようになりました

- IPv4とIPv6の各接続で、待ち受け状態、アドレス、ポート、Tailscaleの通信経路を確認します。
- アカウント、端末、証明書と職員の照合は従来どおりです。
- 根拠: mcs/ops/local_chat/tailnet_https.py、tests/ops/test_tailnet_https.py

#### 自分のiPhoneとMacで使える個人用の固定URL

- 選択した場合だけ、Tailscale専用のアドレスの8443番でHTTPS接続を受け付けます。登録時の端末とアカウントを照合し、一般公開はしません。書込みの扱いは「個人用HTTPSの固定URLは閲覧専用ではなくなり、自分の端末で訪問台帳を編集できます」を参照してください。
- mcs setup remote --url で接続を確認し、登録コードを含まないURLを再表示できます。初めて使うブラウザは30分以内に1回だけ使える登録コードで登録します。
- 証明書の発行に伴い、端末名とtailnetのDNS名が公開の証明書台帳に載ります。収集、通知、既読化、人による承認条件は変わりません。
- 根拠: mcs/ops/local_chat/tailnet_https.py、mcs/ops/local_chat/tailnet_client.py、mcs/ops/setup/remote_access_setup.py、docs/guides/LOCAL_CHAT.md

#### Tailscaleと職員認証で、MCSの保存済み情報を閲覧専用で開けます

- このMacと同じTailscaleアカウントの端末だけに絞ることもできます。閲覧記録、職員セッションと登録リンクの有効期限は引き続き適用されます。
- 画面の初回読み込み時に接続が集中してもファイルを受け取れるよう、待ち受ける接続数を増やしました。
- 職員の登録画面でスマートフォンの幅に合わせて入力欄を表示します。従来の登録リンクも引き続き使えます。
- 手動起動の閲覧範囲、通常の常駐モードの承認条件、MCSの取得や通知の設定は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/setup/remote_access_setup.py、mcs/views/local_chat/enroll.html、tests/homecare/test_homecare.py

#### 設定の入口から固定URLの確認と端末追加を探せます

- コマンドの説明を日本語の表示幅に合わせて折り返します。引数エラーは入力内容を繰り返さず、操作や項目の確認方法を案内します。
- CSDCの接続操作ごとに使える指定を案内し、端末に保存された状態の表示、中央への照会、受領の送信を区別します。
- 導入用の scripts/mcs でも、導入済みの実行環境を使い cloud-llm を呼び出せます。費用上限やAIの利用条件に変更はありません。
- 根拠: mcs/ops/commands/cli_args.py、mcs/ops/mcs_cli.py、mcs/ops/mcs_setup.py、mcs/ops/sdc/sdc_cli.py、scripts/mcs

#### 抽出結果が薄いかを本文の手掛かりの種類ごとにも判定する設定を追加

- 問い直しの回数の上限・文面・理由コード（thin）は変わらない。夜間の品質再抽出の対象選びは従来の基準のままで、新しい判定は使わない。
- 手掛かりは既存のルール抽出（rules_message のバイタル・薬剤トークン・次回予定日）、完全性確認の依頼手掛かり、clinical_labs の検査項目名を再利用し、患者本人の範囲だけを数える。
- 問い直しの途中で設定を切り替えると、再開時に保存済みの問い直しの照合（同じ文面の再構成）が一致しないことがあり、その問い直しの結果は証跡として認められない。
- 根拠: mcs/extract/llm/extract_quality.py、mcs/core/mcs_config.py、mcs/semantic/semantic_candidate.py

#### 最新投稿の先頭と、いま読んでいる位置を保ちます

- 見出しが増えた後も、過去の投稿や選んだ背景情報を読んでいる位置を保ちます。詳細の「返信へ」「閉じる」を患者名と重ならない位置に配置しました。
- 左右の矢印で、隠れたタブを選択せずに表示できます。タブの表示幅が足りないときは一覧から直接選べます。拡大表示ではメニュー名を折り返します。
- 投稿の要約と原文の内容、未取得の表示、取得範囲、通知、既読の扱い、認証や承認の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/index.html、mcs/views/local_chat/mcs.css、mcs/views/local_chat/panels.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js

#### 巡回や締めの結果を、操作を繰り返さずに確かめられます

- 同じ患者の「宛先の確認」をまとめるときは、全件の本文を読めて、確認欄にチェックがある場合だけ記録できます。
- 外部対応を記録する前に手段と理由を見直せます。確認画面から戻っても入力は残り、MCSには送信しません。
- 締めは職員の閲覧範囲で実行します。対象日、操作番号、集計対象が一致する締めの履歴で反映を確認し、「今日」から各版の件数を見られます。
- 職員認証、閲覧範囲、記録の承認条件、通知、既読化の設定は変わりません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/ops.js、docs/guides/LOCAL_CHAT.md、tests/views/local_chat_dom_checks.js

#### 今日の対応と台帳のお知らせを同じ画面で確認

- 確認済みのお知らせを開閉し、期限と理由を確かめて確認を取り消せます。通信結果が不明なときは一覧を読み直せます。
- 巡回は追加で読み込んだ分を含めて数え、再開する前の古い確認を使いません。取得できない記録はその旨を表示します。
- 通知、既読化、収集範囲、承認条件は変わりません。
- 根拠: mcs/views/local_chat/today.js、mcs/homecare/core/homecare_notices.py

#### 在宅台帳の書込みの内側（_tx）がトランザクション外の呼出しをすべて拒む

- #691。外側は従来どおりの名前でトランザクションを開き、内側の_txは接続を受け取りトランザクションを開かない契約に統一。訪問・職員の予定の入力検査も内側へ移した。transaction()が既存トランザクションへjoinする仕様は直接試験で固定済み。
- 根拠: #691、docs/specs/homecare-module-contract.md、tests/homecare/test_homecare_transaction_join.py

#### 動作を変えずに未使用の内部定義を整理

- 設定の CSDC 案内と、意味解析の候補指紋に含まれる定数は変更していません。
- 根拠: adapters/common/paths.py、mcs/homecare/core/homecare_records.py、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/medications/drug_info.py、mcs/notify/presentation/present_lineworks.py、mcs/ops/semantic_observe.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/update/release_quarantine.py、mcs/semantic/eval/semantic_facts_prompt_eval.py、mcs/views/local_chat_vocabulary.py

#### 更新時のモデル用空き容量の見積もりを修正

- モデル一覧の応答は1MiBまで読み取り、通信に失敗した場合も接続を閉じます。
- 根拠: mcs/ops/update/update_preflight.py

#### 更新通知をHermes再起動前に引き継ぐように修正

- 更新通知の送信には既存の通知outbox・分割送信 receipt・1回だけの送信マーカーを使い、結果不明になった送信は重複を避けるため自動再送しません。
- 送信子プロセスを起動できなかった場合や、起動後でも未配信と確認できる再試行可能な失敗は、既存の上限と backoff に従って再試行します。送信前の延期では試行回数を消費しません。
- DB schemaが更新前後で変わる場合は、更新前のコードでDBを開かず、再起動後の定期処理へ引き継ぎます。
- LINE WORKS・standaloneの直接送信は今回のHermes gateway再起動の引き継ぎ対象外です。
- 根拠: mcs/ops/update/update_services.py、mcs/notify/notify_flush.py、tests/ops/test_update_notice_handoff.py

#### 急な訪問に出られる職員の提案を事業所の画面に出す

- 根拠: #665、mcs/views/local_chat/homecare.js

#### 緊急の訪問に入れる職員の提案

- 根拠: #665、mcs/homecare/core/homecare_urgent.py、tests/homecare/test_homecare_urgent.py

#### 意味解析の中間生成物に保持期間を設けて台帳の肥大化を抑える

- 削除の条件は、(1) 無効化済みまたは現行でない推論世代であること、(2) 同じ種類・同じ対象・同じ論理単位（チャンク）に新しい生成物が存在すること、(3) 作成から30日経過していること、の3つすべてです。
- 再処理の backlog が残っている間は、未処理メッセージの抽出結果は削除されないため、再開時の状態は失われません。
- 比較用の履歴として30日分は残るため、直近の世代間比較はこれまでどおり可能です。
- 根拠: mcs/core/history_retention.py

#### 日次バックアップの古い世代を圧縮して保存する

- 圧縮は、もとのコピーがSQLite検証を通過し検証マーカーが有効な場合にだけ行われます。
- 圧縮したファイルは、伸長したバイト列のSHA-256と長さが圧縮前の入力と一致することを確かめ、元のコピーが圧縮開始時から変わっていないことを再確認してから、元のファイルを削除します。検証済みのバイト列が失われることはありません。
- 中断後に平文と圧縮ファイルが両方残っている場合は、圧縮ファイルの検証に加えて平文のSHA-256が証明と一致することを確かめた場合だけ平文を削除します。証明ファイルが欠けたり壊れたりしている場合は削除せず、検証マーカーも無効になります。
- 圧縮済みコピーの再検証は、伸長とSHA-256の照合で行います。復元せずに完全性を確認できます。
- 復元では、伸長しながら証明済みの長さを超える書き込みを止め、最終的な長さとSHA-256、証明の不変を確認してから公開します。伸長後の実サイズの2つ分とディスク下限を満たさない復元先では始めません。
- ディスクの空きが足りないときは日次バックアップも圧縮も行いません。期限に収まらない場合は圧縮を翌日以降に回し、バックアップ本体はこれまでどおり作成されます。
- ローテーションで世代が外れるときは、圧縮ファイル・検証マーカー・ハッシュと、患者ファイル参照の補助ファイルをまとめて削除します。圧縮済みの在宅台帳コピーでも患者ファイル参照は保たれ、バックアップ世代数の集計では平文と圧縮ファイルが同日に残っていても1世代として数えます。
- 根拠: mcs/core/local_backup.py、mcs/ops/mcs_local_backup.py、mcs/core/records/backup_names.py

#### 解析状態の要確認を処理待ちと抽出漏れの可能性に分けて表示する

- 「抽出漏れの可能性」は抽出漏れが確定した意味ではありません。抽出結果を臨床判断に使うときは、従来どおり元の投稿も確認してください。
- 患者の記録まとめでは処理待ちと抽出漏れの可能性を要確認とは別に件数表示します。
- `💬`の百分率は処理の完了度で、医療上の正確率ではありません。
- カード表示の内部形式を更新したため、新旧の通知workerやアダプターが混在する間は新しいカードを配信できず保留になることがあります。
- 根拠: mcs/extract/llm/extract_llm_progress.py、mcs/views/extraction_progress.py、mcs/notify/notify_render.py、adapters/common/spec.py、tests/notify/test_extraction_progress.py、tests/notify/test_notify_progress_render.py

#### 在宅協力薬局制度の患者情報・MCS取込・精算と実績報告を追加

- 患者との契約、患者・家族説明、関係職種説明、初回交付文書に加え、管理番号、保険区分、主治医、時間外連絡、訪問頻度、服薬管理、アレルギー・副作用歴、医療用麻薬、PCA、訪問時注意を患者プロフィールとして管理します。MCSの患者登録テンプレートから取り込めます。
- 共有プロフィールでcoreの患者台帳を自動上書きしません。住所と訪問時注意が台帳で空欄のときだけ、画面で確認して反映できます。
- テンプレートの「あり／なし」や保険区分が未選択のままなら不明のまま保持し、推測しません。
- 代行依頼・可否回答・訪問報告はMCSの定型文から状態を更新します。対応付け前に取り込まれた投稿は未リンクのまま保存し、後から部屋を対応付けた時に投稿順で再適用します。確認待ちが残る部屋があっても、別の患者の部屋の再適用は進めます。施設共用部屋や未対応の部屋では氏名から推測しません。未リンク投稿の確認一覧にもMCSの閲覧範囲を適用し、その利用者に開かれていない部屋の投稿は表示しません。
- 直接連絡の受付報告を構造化して保存し、連携終了のお知らせは終了日・理由を登録して以後の代行依頼を止めます。連携終了は、在宅台帳で確認済みの現職スタッフのMCS送信者識別がある投稿だけを反映し、確認できない投稿は自動反映せず確認待ちに残します。
- 案件に定期・緊急1/2・算定できない対応、時間帯、主治医の求めを持たせ、点数表の10割相当額を提案します。緊急1/2では主治医の求めを必須にし、時間帯加算は緊急1だけに付けます。月次精算では10割相当額×精算率＋交通費を表示し、未確認案件の一括確認、請求済・支払済への更新、管理番号だけの照合文コピーができます。150%は事業案の未確定値として変更できる既定値です。円未満の端数は切り捨てで表示します。
- 登録数、応需・不応需、直接連絡、時間帯、区分別件数、交通費、当日共有率、事故・ヒヤリハット・苦情・個人情報事案を3か月などの期間で集計し、患者を特定しない実績報告の下書きをコピーできます。事故・苦情は個別報告文も作成できます。
- MCSの投稿内容は取込イベントとして原本を保持し、患者・案件への内部対応だけを後から更新できます。
- 選択肢のEnter操作でフォームが誤送信されないようにしました。在宅台帳・施設画面の目的別タブと折りたたみ、訪問日の印刷出力の別カードは、統合後の現在の画面では台帳の目次などに置き換わっています。
- 取り込めない投稿が1件あっても、その投稿だけを未対応付けのまま人の確認待ちに残し、以降の投稿の取込みは続けます。取り込む文字列は各項目の上限で切り詰めます。本文未取得の投稿はメッセージ番号と部屋番号だけを台帳に保持し、完全な本文が取得できた時点で判定します。同じ部屋で古い本文が未完成の間は、新しい依頼・回答・報告の適用を待たせ、順序が逆転しないようにします。導入後は投稿番号ではなく台帳へ取り込まれた順で走査するため、後から遡って取得された過去投稿も確認します。遡及取得で回答・訪問報告が依頼より先に見つかったときは、その依頼が取り込まれるまで適用を待ち、同じ訪問を別案件に分けません。同じ患者に未完了の案件が複数あるときは、依頼投稿または再投稿された同一依頼のスレッドで返された回答・報告だけをその案件へ対応付け、急変連絡のスレッドやどの案件か判別できない投稿は自動反映せず確認待ちに残します。MCS上で通常投稿を後から依頼文へ編集した場合、その依頼本文自体は再取込せず、そのスレッドへの回答・報告も別案件へ自動反映せず確認待ちにします。
- 根拠: mcs/homecare/pharmacy/migrations/0003_cooperation.sql、mcs/homecare/pharmacy/migrations/0004_cooperation_profiles.sql、mcs/homecare/pharmacy/migrations/0005_cooperation_pending_messages.sql、mcs/homecare/pharmacy/migrations/0006_cooperation_message_identity.sql、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/pharmacy/pharmacy_cooperation_import.py、mcs/homecare/pharmacy/pharmacy_cooperation_templates.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ingest/run_derive.py、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/ui_kit.js、mcs/core/ledger_table_ddl.py、mcs/core/ledger_migrations.py、tests/homecare/test_pharmacy_cooperation.py

#### Loop候補の採用をローカル画面の操作で行えるようにする

- 採用画面ではLoop候補の世代をサーバー側で再検証し、ブラウザから送られたactor・ハッシュ・版は信用しません。
- 確認チェックの前に候補の引用を表示し、元の投稿は依頼フォームの中で展開して読めます。
- MCSの外で対応した場合は、既存の「MCSの外で対応済み」の操作を同じ候補のカードから使えます。
- 根拠: mcs/views/followup_items.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/ops.js、tests/views/test_followup_items.py

#### 意味解析の候補指紋を意味契約ベースに分離し、意味を変えない修正で再処理が起きないようにする

- 意味を変える修正では MEANING_CONTRACT_VERSION を上げる運用に変わります。上げ忘れを防ぐ CI ゲートを追加しています。
- モジュールの宣言的な定数（ルール・閾値・パターン）は引き続き指紋に含まれるため、それらを変えれば自動で無効化されます。
- 抽出側は EXTRACT_VERSION・PLAN_VERSION・PATIENT_CONTEXT_VERSION が意味バージョンとして使われます。
- ローカルLLMの応答形式を覚える実行時キャッシュは解釈の入力ではないため、指紋の対象から外します。
- 根拠: mcs/semantic/semantic_candidate.py、tests/semantic/test_candidate_scope_exclusion.py

#### 古い未確認カードの30分おき再読を止めてメタデータ取得の滞留を解消する

- 7日以内のスレッドはこれまでどおり最速30分で再読されます。
- 7日を超えたスレッドはティア間隔（6〜24時間）に従います。30日を超えた投稿でも、未確認カードや未解決の薬剤師要求が指している間は24時間ごとに再読されます（それ以外の30日超の投稿はこれまでどおり再読されません）。
- 根拠: mcs/core/ledger/message_observations.py

#### 送信結果不明の運用通知をローカル画面で確認して取り下げられるように追加

- 対象は、システム向け本文通知のうち送信結果不明または復元後未確認で失敗保留になっている運用通知です。
- 取り下げはプレビューで固定した状態と一致する場合だけ実行され、同じ操作番号の再送は同じ結果へ冪等に収束します。
- 実行には操作者確認・理由・監査記録が必要で、通知を自動再送したり配送済みと断定したりはしません。
- 根拠: mcs/ops/local_chat/local_chat_notifications.py、mcs/views/local_chat/operations.js、tests/views/test_local_chat_ops.py

#### 通知登録の再実行で重複通知が増えないように修正

- 通知outboxの冪等キーを1か所の共有契約で管理し、新着投稿通知・更新通知の再実行では既存の通知intentを再利用します。
- 冪等キーと通知intentは同じデータベーストランザクションで登録され、処理が途中で失敗した場合は両方とも取り消されます。
- 既存通知の補完は初回だけ全件を確認し、2回目以降の起動では前回以降に増えた通知だけを確認します。
- 根拠: mcs/core/notify_outbox_contract.py、mcs/core/ledger/ledger_outbox.py、mcs/core/ledger/ledger_capture.py、mcs/core/ledger_migrations.py、mcs/notify/notify_flush.py、mcs/ops/update/update_lifecycle_context.py

#### 患者コンテキストの完成度が不明になりやすい問題を修正

- 百分率は処理の完了度で、医療上の正確率ではありません。
- 読取りの時間と証跡量には上限があり、上限を超える場合や根拠を確認できない場合は従来どおり`👤 —`と表示します。
- 読取りが完了するまでカードの表示更新を待つため、資料が多い患者では1件の更新に数秒かかることがあります。
- 根拠: mcs/patients/patient_context_progress.py、mcs/patients/patient_readiness_witness.py、tests/patients/test_patient_context_progress.py

#### まとめ配信の発行を遅れにくくし、未配送分の繰り越しと内容の絞り込みに対応する

- 一部でも送信できた可能性があるまとめ、再送待ちのまとめ、送信記録を判別できないまとめは重複を避けるため繰り越しません。ローカルのまとめ配信画面では引き続き読めます。
- 終端未配送のまとめに要約待ちから初めて載った投稿は、元の取得時刻が繰り越し期間より前でもIDで次回へ引き継ぎます。件数だけの区分も同じです。
- `sections` には med_change・adherence・pharmacy・own・admission・discharge・eol・unsummarized・other・attachment_only・unfetched から1つ以上を指定します。
- 発行は患者情報を含む記録と送信待ちを1回の台帳トランザクションで確定し、その後の同じ時刻の確認は冪等です。
- 根拠: mcs/notify/notify_periodic_summary.py、mcs/core/summary_schedule.py、mcs/ingest/run_check.py、tests/notify/test_notify_periodic_summary.py

#### 意味解析の再処理と添付推論の停滞を緩和

- 意味解析の再処理走査は1回に最大128件を確認し、従来どおり短い時間枠で中断・再開します。
- 添付ページのローカル推論は、ジョブの残り時間が300秒を切った終盤では始めず、次の実行へ送ります。
- 根拠: mcs/semantic/semantic_drain.py、mcs/semantic/semantic_policy.py、mcs/ops/mcs_ocr.py

#### 未完了のcloud走査が参照する抽出結果を保持する

- 対象は、患者コンテキストのcloud走査の入力スナップショットに含まれる抽出結果です。走査の完了または同等の保存済み結果が確認できると、保持は終わります。
- 無効化された抽出結果は現在の読み取りには使われず、スナップショット復元の証跡としてだけ残ります。
- 根拠: mcs/core/history_retention.py、mcs/extract/rules/extract.py、mcs/extract/llm/extract_llm_selection.py

#### Slackが明示的に拒否した本文のみの通知を保留しすぎないように修正

- Hermesのtext-only Slack送信は1件のchat.postMessageだけを行うため、Slackが拒否を明示する対象・認証・権限・レート制限エラーはその送信が成立しなかった否定応答として扱います。
- internal_error・fatal_error・service_unavailableなどのサーバー側一時障害、添付を伴う送信、タイムアウトや子process停止など応答を確認できなかった送信は、二重投稿を避けるため従来どおり outcome unknown として保留します。
- 根拠: mcs/notify/notify_sender.py、mcs/notify/notify_flush_errors.py、tests/notify/test_notify_sender_boundary.py

#### 通知outboxへの登録をトランザクション内に限定

- 通知outboxへのINSERTを1か所の共有契約に集約し、トランザクション外の登録を実行時に拒否します。既存の登録経路は、状態更新と通知intentを同じcommitまたはrollbackに含める設計を維持します。
- 単独の運用通知を登録する`outbox_add`は、その通知だけを1件のトランザクションで登録し、呼出し元の未確定な書込みを誤ってcommitしません。
- 根拠: mcs/core/notify_outbox_contract.py、mcs/core/ledger/ledger_outbox.py、mcs/core/ledger/attachment_followups.py

#### 再確認カードと「今日」の行の項目順を統一

- 場所が台帳や患者情報にないときは「場所未登録」、経過を計算できないときは「経過未取得」と表示し、空欄にはしません。
- Slack 画面例の緊急再確認カードを新しい項目順へ更新しました。
- 根拠: mcs/views/followup_items.py、mcs/views/local_chat/homecare.js、mcs/notify/alert_view.py、mcs/notify/notify_urgent.py、docs/screenshots/slack-gallery/08-urgent-notice.svg、tests/views/local_chat_dom_checks.js、tests/notify/test_alert_view.py

#### Cloud患者コンテキストの支払い済み回答を設定変更後も引き継ぐ

- scanのcloud利用予約には、開始時に使った補助要約のartifact参照とdigestを記録します。要約本文は利用予約へ複写せず、参照先artifactから復元します。
- 参照先の抽出artifactが置き換わっても、対応するscanが完了するまでは物理削除せずinvalidatedな履歴として保持します。scan完了後は通常どおり置換履歴を削除できます。
- provider・profile・modelの優先順位や既定値の変更だけでは、進行中の患者コンテキストscanの契約を取り消しません。支払い済み回答の回収はその契約を再現し、新しい送信は現在のguardが許可する場合だけ行います。
- 抽出入力または元記録のoccurrenceが変わった場合は開始時snapshotの対象外なので、古い支払い済み回答を新しい入力へ使い回しません。
- 根拠: mcs/core/patient_context_scan_snapshot.py、mcs/patients/patient_context_refresh_unit.py、mcs/core/patient_context_artifacts.py、mcs/core/mcs_queries.py、mcs/llm/cloud_profile_contract.py、mcs/llm/cloud_inference.py、mcs/extract/llm/extract_llm_store.py、mcs/extract/rules/extract.py

#### 常駐画面の患者一覧・下のタブ・画面リンクを整理

- 連携済みの患者は1行にまとめ、台帳だけ・MCSだけの患者も一覧に残ります。対応付けのない患者同士を推測で結びません。
- 連携済み患者のページではタイムライン・患者シート・訪問・業務・台帳を同じページのタブで開けます。
- 職種モジュールは、訪問・業務の節だけでなく、患者ページに自分のタブを追加できます。
- 下のタブの「今日」には未確認件数、「訪問」には当日の訪問件数を色と文字で示します。0件のときは表示しません。
- 薬局まとめ配信などの追加画面は下のタブを増やさず、「その他」から開きます。
- 通知カードと緊急・依頼の再確認通知の「画面で開く」は投稿番号ではなく対応待ちの識別子を使い、開いている1件が一意に分かるときだけ表示します。対応が閉じた項目へのリンクは付けません。
- 巡回の全画面は、進み具合・戻る・キーボード操作を持つ1件ずつの共通枠で描き、確認した件は残りから外れます。
- 事業所のシステムの状態は、患者名を出さず、取得できていない患者の件数・要約や通知の待ち件数・運用記録を示します。同じ運用のお知らせは1件にまとめます。
- 根拠: mcs/views/patient_directory.py、mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_system.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、mcs/notify/notify_local_link.py、mcs/notify/notify_card_footer.py、mcs/notify/alert_view.py、mcs/notify/notify_render.py、mcs/notify/presentation/present_lineworks.py、mcs/views/confirmation_view.py、mcs/views/local_chat_view.py、mcs/core/mcs_config.py、adapters/slack/presentation.py、docs/guides/LOCAL_CHAT.md、docs/guides/INSTALLATION.md、tests/views/test_patient_directory.py、tests/views/test_local_chat.py、tests/notify/test_notify_card_footer.py、tests/notify/test_alert_view.py、tests/views/local_chat_dom_checks.js、tests/views/test_local_chat_mcs_coverage.py、tests/notify/test_lineworks_urgency_room.py、tests/homecare/test_homecare.py

#### 事業所の統計で期間の比較・推移・絞り込みと月報の印刷

- 期間は0〜365日のカレンダー日付で、不正な期間・比較・絞り込みは400で拒否します。
- 利用中の患者・施設の入居など現在の値は、スナップショットの公開時刻ではなく薬局の端末の日付を基準にします。
- MCSに関係する節は公開スナップショットを使い、元の記録を削除した投稿は集計から外れます。
- CSVの書出しと月報の印刷はブラウザで行い、件数と割合だけを含みます。患者を特定する値は出ません。
- 台帳のない節や集計できなかった節は0にはせず「集計できない」旨を示します。
- 根拠: mcs/views/office_report.py、mcs/views/office_report_homecare.py、mcs/views/local_chat/homecare.js、mcs/homecare/core/migrations/0035_report_favorites.sql、mcs/homecare/core/homecare_report_favorites.py

#### 事業所の統計にチャットの集計を追加

- MCSに関係する節は公開スナップショットを使います。
- 根拠: mcs/views/mcs_stats.py、mcs/views/local_chat/homecare.js

#### 統計に患者の穴の数・在宅協力薬局の件数とチャットの処理時間を追加

- スタンプは本人の投稿への他者の反応と、本人が付けた反応を区別します。通知処理の時刻は配送完了の時刻ではありません。
- 根拠: mcs/views/inflow_stats.py、mcs/homecare/core/homecare_statistics.py、mcs/homecare/core/homecare_stats.py

#### 入居中の患者の訪問先と本人の住所を分けて表示

- 患者・訪問・訪問時の情報のAPIは、その日に有効な入居を current_residency として返します。
- 日の訪問一覧の「施設・部屋」は、入居の登録がある患者では入居先を使い、入居の登録がない患者では従来の自由入力を使います。
- 根拠: mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_outputs.py、mcs/views/local_chat/homecare.js、docs/guides/LOCAL_CHAT.md

#### 巡回・1日の締め・全患者ボードを追加

- 巡回の操作は preview・confirm と receipt の経路を通り、カードのある担当は通知カードの担当記録へ、カードのない担当は巡回の記録へ残ります。
- 緊急・依頼・シグナルは一括確認できません。やり直しは記録を消さず取消時刻を残します。
- 一括確認の対象は、緊急・依頼・シグナルの証拠が付いていない情報共有の投稿だけです。
- 締めは同じ日の再締めを新しい版として残し、未確認の投稿は翌日の対象に引き継ぎます。締め操作は登録済みの職員セッションを持つ職員なら実行できます。
- 全患者ボードは投稿本文を読まず、取り込み時に作った patient_day_marks・開いている対応待ちの集計・台帳の訪問予定から印と患者ごとの1行状態を作ります。過去の日は検証済みの履歴範囲だけを確実な日として区切り、取得の完了時刻だけでは確かめられない日を「未」、取得不全を「?」と区別します。
- 前日の締めで残った未確認は、翌日の「今日」の先頭に投稿 ID へのリンクとして出ます。
- 巡回で記録した確認は、受領後に原本DBの受領記録だけを読み、次のスナップショットを待たずに画面へ重ねて出します。
- 巡回・依頼などの人の操作は、通常の収集でもネットワーク取得の前に取り込むため、受領が収集完了まで遅れません。
- 受領前の巡回操作は「送信待ち」と表示し、確認済みとして数えません。
- mcs_stats の operational preset と daily_closing stat が、最新版の締めだけを母数に未確認ゼロの日の割合を出します。
- C1 引渡しの集計レコードにも daily_closing を登録し、締めの日数・版・分類別の件数と未確認ゼロの日の割合だけを数値として渡します。注記や理由の文は機械レコードに残りません。
- 巡回確認は対話コマンド入口 cmd_int に置き、commands-only の短い経路で受領します。cmd_int がない構成だけ、従来の cmd 入口へ退避します。
- 「MCSの外で対応済み」にするときは、巡回確認の記録とは別に v1.4.3 の外部対応の記録（電話・FAX・対面などの手段と理由）を入力します。確認・担当・まとめへ回す操作はこれまで通り巡回確認の記録だけで完結します。
- 根拠: mcs/views/confirmation_view.py、mcs/views/closing_view.py、mcs/views/patient_board.py、mcs/views/patient_day_marks.py、mcs/ops/local_chat/local_chat_rounds.py、mcs/ops/local_chat/local_chat_closing.py、mcs/ops/commands/mcs_operations.py、mcs/ops/commands/operation_contract.py、mcs/views/local_chat/homecare.js、docs/guides/LOCAL_CHAT.md、mcs/views/local_chat/app.js、mcs/views/local_chat_view.py、mcs/notify/notify_card_footer.py、mcs/views/mcs_stats.py、mcs/export/export_schema.py、tests/views/test_mcs_stats.py、mcs/ingest/run_check.py、tests/ingest/test_run_check_lifecycle.py、tests/views/test_local_chat_ops.py、mcs/notify/notify_cmds.py、scripts/development/measure_command_ingest_latency.py、tests/notify/test_notify_command_dependencies.py、docs/development/SNAPSHOT_FRESHNESS_V160.md

#### 自事業所宛ての依頼の再通知と確認状態の共有を追加

- 依頼は抽出結果の requests のうち、自事業所の職種・施設語または設定した宛先語に向けられたものです。自分の予定は対象外です。
- カード確認・カード担当・MCS の返信やスタンプ・巡回確認・外部対応のいずれかがあれば再通知しません。
- 緊急度高の再確認も、確認の記録（カード確認・カード担当、自分の MCS 返信・スタンプ、巡回での確認・まとめへ回す・担当・外部対応）があれば止まるようになります。依頼だけの投稿は request_after_min を使います。
- 依頼の再通知は初回配送から48時間を過ぎた投稿には送らず、更新直後や停止明けに古い依頼が日次上限を使い切らないよう新しい投稿から判定します。
- 再通知は確認の記録を書き換えないため、「今日を締める」の未確認件数と二重には数えません。
- 夜間だけ待たせる時刻帯は設けず、昼夜とも request_after_min で判定します。
- 根拠: mcs/notify/notify_urgent.py、mcs/notify/alert_view.py、mcs/notify/notify_card_footer.py、mcs/views/local_chat_view.py、mcs/views/local_chat/app.js、tests/notify/test_notify_urgent.py、tests/notify/test_notify_card_footer.py、docs/guides/INSTALLATION.md

#### スナップショット鮮度の合成計測手順と判断材料を追加

- v1.6.0 では巡回確認を即時重ねる方式を採り、公開間隔の短縮と小さな読取り用DBは実機計測と鮮度目標が決まるまで実装しません。
- 根拠: scripts/development/measure_snapshot_scaling.py、docs/development/SNAPSHOT_FRESHNESS_V160.md

#### 職員ごとの勤務開始ダイジェストを追加

- 📊 サマリー画面の基準時刻は巡回確認・日次締め・通知カード確認・担当割当のうち、その職員に結び付けられる最新の記録で、さかのぼるのは最大7日です。記録がなければ直近24時間です。
- 確認の記録を読み取れなかったときも直近24時間を表示し、前回の確認時刻を読み取れなかったことを画面に示します。
- 職員範囲では「台帳のお知らせ」は事業所全体の件数になるため表示しません。
- 受け持ちの範囲は在宅ケアのケアチームと MCS 患者の対応付けから決めます。
- 根拠: mcs/notify/notify_digest.py、tests/notify/test_notify_digest.py

#### 保存結果が不明なときの二重登録を防止

- 登録を受け付けたか確認できない場合は、同じ画面からもう一度登録できないようにしました。登録先で記録の有無を確認してください。
- 編集では元の記録の番号と版を保持します。最新の記録と版が違う場合、サーバーが上書きを拒否する条件は変わりません。
- 在宅協力薬局の5種類のフォーム（参加・患者情報・代行案件・直接連絡・事故等）でも、保存結果をそれぞれの記録ID（enrollment_id・profile_id・case_id・contact_id・incident_id）で照合する。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/coordination.js、mcs/views/local_chat/organizations.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### スマートフォンで選択欄や施設の入力欄を押しやすくしました

- ブラウザ標準の選択操作、キーボードでの操作方法、記録の内容は変わりません。
- 根拠: mcs/views/local_chat/style.css、mcs/views/local_chat/mcs.css、mcs/views/local_chat/homecare.css

#### 届いた処方から、次の訪問・配達の予定の候補を規則で出す

- 根拠: #690、mcs/homecare/pharmacy/pharmacy_visit_candidates.py、tests/homecare/test_pharmacy_visit_candidates.py

#### 予定の変更の履歴を画面で読めるようにする

- 備考は「変わった」ことだけを出し、内容は開いたときに見えます。
- 画面が名前を知らない項目は落とさず、列の名前のまま出ます。
- 実行者が人でない記録は「仕組み」と出ます。
- 根拠: #696、mcs/homecare/core/migrations/0022_audit_index.sql、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_history.py

#### 期間を選んで予定の重なりを確認し、確認済みの項目を戻せる

- 既定は来月で、期間は最大93日です。会議と重なる訪問や、時刻未定でも同じ日に同じ種類の予定がある場合を表示します。訪問の所要時間は従来どおり60分を目安にします。
- 同じ日の別の時間帯、異なる期間の予定なし、薬局の項目を区別します。以前の記録で確認した期間や不在などの条件が特定できない項目は、再び確認待ちになる場合があります。
- 患者の選択範囲をまたぐ重なりは、範囲外の患者名を表示しません。全体を確認できない状態や、確認中に予定が変わった場合は確認済みにできません。確認の記録・取り消しで訪問は変更しません。
- 根拠: mcs/views/local_chat/schedule_checks.js、mcs/homecare/core/homecare_checks.py、mcs/homecare/core/homecare_check_results.py

#### 訪問日時や担当を変更する前に、患者と変更前後の予定を確認できます

- 空き時間の候補には担当と開始・終了時刻を表示します。所要時間は従来どおり1件60分と見積もり、移動時間を含みません。
- 別の日や担当に移す場合は、移動後の件数で1日の目安を超えるかを表示します。
- 予定の変更には、従来の職員・資格・版の確認が適用されます。記録方法、通知、既読化は変わりません。
- 根拠: mcs/views/local_chat/schedule.js、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_availability.py、tests/views/local_chat_dom_checks.js、tests/homecare/test_homecare_availability.py、docs/guides/LOCAL_CHAT.md

#### 保存中の追記と、別の訪問の下書きが消えないようにしました

- 患者、タブ、表示範囲を切り替えるときに未保存のメモがあれば、編集に戻れます。下書きを端末の保存領域には書き込みません。
- 保存済みのメモには記入者と時刻を添え、前の版も同じ訪問で読めるようにしました。
- メモを保存する際に、画面で確認した訪問の版と直前のメモを照合します。新しい項目を送らない既存の呼び出しも引き続き使えます。メモの保存形式、監査記録、閲覧範囲は変わりません。
- 根拠: mcs/views/local_chat/visit_memos.js、mcs/homecare/core/homecare_memos.py、tests/homecare/test_homecare_memos.py、tests/views/local_chat_dom_checks.js

#### 訪問に自由に書けるメモの欄と保存を足す

- メモは1件4,000字まで。端末の保存（localStorage 等）は使わず、台帳だけに残ります。保存せずに画面を離れようとすると止めます。
- 予定・済みのどちらの訪問にも書けますが、取消しになった訪問には書けません。
- 監査の記録には本文を写さず、ハッシュと長さだけを残します。メモは原本DB・患者コンテキスト・推論へ渡りません。
- メモの保存期間と最終的な上限の字数は所有者の確認待ちで、今は残す方針・4,000字の暫定です。
- 根拠: #703、mcs/homecare/core/migrations/0018_visit_memos.sql、mcs/homecare/core/homecare_memos.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_memos.py

#### 訪問の印刷・CSV・ルート作成に患者の範囲を反映しました

- 印刷用の訪問一覧と月報は、閉じると操作したボタンに戻ります。連絡先付きの一覧は、対応ブラウザでは横向きで印刷します。
- 担当職員や画面を切り替えたあとに届いた出力は自動で開きません。出力の記録には絞り込んだ患者の範囲を残します。
- 該当する予定がなければ、地図サービスへ問い合わせません。ルート作成の設定、送信先、送信項目と記録の条件は変わりません。
- 全体を選んだ場合の出力項目、CSVの形式、操作に必要な条件は従来どおりです。
- 根拠: mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_route.py

#### 訪問の並びの提案と往診同行の操作を画面に出す

- 根拠: #658、#643、mcs/views/local_chat/homecare.js

#### 訪問の予定の提案（1日・1人の職員の順と時刻の案）

- 根拠: #658、mcs/homecare/core/homecare_proposals.py、tests/homecare/test_homecare_proposals.py

#### 構造化薬歴と、医師・ケアマネジャーへの訪問結果の報告

- MCS への書き戻しはしません。
- 根拠: #439、#794、mcs/homecare/pharmacy/migrations/0012_visit_records_reports.sql、mcs/homecare/pharmacy/pharmacy_records_reports.py、tests/homecare/test_pharmacy_records_reports.py

#### 構造化した訪問の記録を薬局の患者の詳細で書けるようにする

- 根拠: #794、#439、mcs/views/local_chat/pharmacy.js

#### 「訪問記録」で患者ごとの記録と報告を開き、予定の変更をさかのぼれます

- 台帳と訪問記録は同じ内容です。編集途中に患者や画面を切り替えるときは未保存の入力を確認します。
- 予定の履歴には訪問日時・訪問番号・操作した職員と日時・変更した項目を表示します。備考の本文は含めません。
- 一括操作はその変更で書き込んだ版にだけ表示します。別の端末で予定が変わっても、続きを開くときは最初に表示した時点の履歴を使います。
- 根拠: mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_history.py、docs/guides/LOCAL_CHAT.md

#### 訪問報告の宛先と本文を確かめ、実際に提供した方法と日付を記録できます

- 報告の本文は選んだ報告を開くときに取得します。患者・記録・版を照合し、元の記録が変わったら再確認を促します。「残薬なし」に補足があれば書面にも併記します。
- 確定した報告は提供を記録する前に同じ画面で印刷できます。宛先の区分、提供方法、提供日は未選択から始めます。提供の記録は確定済みの報告1件につき1回、当日までの実在する日付に限ります。
- 報告を送信する機能はありません。通知・既読化・人承認・患者の閲覧範囲は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_reports.js、mcs/homecare/pharmacy/pharmacy_records_reports.py、tests/homecare/test_pharmacy_records_reports.py

#### スマホでも訪問日と最初の予定を一緒に確認できます

- 時間表に早朝・夜間も実際の時間帯で表示します。終日と時刻未定を分け、各訪問の状態、会議などの開始と終了、職員名を確認できます。
- 担当を切り替えても追加中の会議などの下書きを保持します。訪問・職員予定の取得に失敗すると出力操作は表示せず、読み直せます。
- 訪問先と注意事項は折り返して全文を表示します。取得範囲、出力対象、通知、既読化、承認条件は変わりません。
- 根拠: mcs/views/local_chat/schedule.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 繰り返しの訪問日を追加・中止の前に確認できます

- 毎月の訪問は開始日と同じ日を基準にし、その日がない月は月末に調整します。除外日は日付ごとに追加・削除できます。
- 確認後に対象の予定や不在の記録が変わった場合は保存を止めます。すでに中止した予定は再作成しません。
- 患者の登録範囲や予定を作る日数、実施済みの記録は変わりません。
- 根拠: mcs/views/local_chat/series.js、mcs/homecare/core/homecare_series.py、tests/homecare/test_homecare_series.py

#### 繰り返しの訪問（毎週・隔週・月1）を系列で登録し、先の予定をまとめて生成する

- 月末の月1は、短い月ではその月の最後の日に置かれ、翌月にずれ込みません。
- 同じ日がすでに生成されていれば二重には書きません。
- 職員の稼働・休暇との重なりの警告と週40回の補助表示は、この続きの作業です。
- 根拠: #441、mcs/homecare/core/migrations/0023_visit_series.sql、mcs/homecare/core/homecare_series.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、tests/homecare/test_homecare_series.py

#### 投稿から作った訪問候補を根拠と照合してから記録できる

- 候補の作成と表示に患者の選択範囲を使います。対象は昨日までの予定と、訪問日・翌日に個人部屋に保存された返信以外の投稿です。日付は日本時間で判定します。共有部屋、部屋なし、未取得の件数を分けます。
- 過去90日間の確認待ちを100件ずつ読み込めます。読み込み済みの候補を患者名、台帳ID、候補の種類で絞り込めます。
- 個人部屋との対応や訪問が変わった候補は採用できません。職員の資格や訪問の版を従来どおり検査します。候補を作っただけでは記録も既読状態も変わりません。
- 根拠: mcs/views/local_chat/suggestions.js、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py

#### MCS の部屋の投稿から、過ぎた予定の訪問を実施・取消にする候補を出す

- 根拠: #706、mcs/homecare/core/homecare_post_suggestions.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_post_suggestions.py

#### 直近7日の変化から、日付と患者を確かめて投稿を開けます

- スマートフォンでは患者ごとに日付と印を並べます。パソコンでは日付を横に比較できます。
- 印がある患者と、取得の確認が必要な患者に絞り込めます。訪問予定を押すと該当日の予定を開きます。
- 表示期間、投稿の集計、取得と通知の条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/patient_board.py、tests/views/local_chat_dom_checks.js

#### 途中で途切れた取得結果を正常なJSONとして扱わない

- 応答サイズの上限は維持し、スタンプ送信時のHTTPステータスの扱いも変えていません。
- 根拠: mcs/ingest/mcs_worker.py

#### クラウド料金表を2026-12-16の公式確認へ更新

- 2026-12-16に公式の料金ページとモデルページで、claude-haiku-5-5、claude-sonnet-5-5、gpt-6-luna、gpt-6.1-sol の入力・出力・長文・キャッシュの単価と長文の閾値（Haiku 100,000、OpenAI 272,000入力トークン）が従来表と同じことを確認した。
- 変更は確認日（2026-12-16）と再確認期限（2027-01-15）だけで、2026-12-05確認版は保存済みの予約を照合するため旧版として残す。12月15日以前の日付の新規送信は従来どおり2026-12-05確認版を使う。
- gpt-6.2-sol は2026-12-14確認版（期限2027-01-13）のまま変えない。
- 根拠: mcs/llm/providers/anthropic_client.py、mcs/llm/providers/openai_client.py、tests/llm/test_price_recheck_notice.py、tests/llm/test_provider_pricing_history.py、tests/release/test_cloud_price_runway.py

#### 検索結果の抜粋で、切り詰めの省略記号が一致箇所として扱われる問題を修正

- 抜粋の分割は、切り詰め済みの表示文字列をもう一度検索するのではなく、抜粋を作るときに確定した本文中の一致位置を使います。
- 検索の対象範囲・一致の判定・並び順・表示の体裁に変更はありません。
- 根拠: mcs/notify/notify_task_views.py、tests/views/test_patient_search_pages.py

#### 訪問の一括変更を取り消す前に、元の担当者や種類に戻せない予定を表示

- 確定時も対象を照合し、確認後に対象が変わった場合は再確認を求めます。一部だけ戻した一括変更は確定済みのまま残ります。
- 根拠: mcs/homecare/core/homecare_visit_batches.py、mcs/homecare/core/homecare_visits.py、mcs/views/local_chat/absences.js

#### ケアボードで同じ緊急投稿が二重に通知される問題を修正

- 部屋、投稿、受信する職員の組み合わせで通知履歴を照合します。新着と緊急の取得範囲、通知先の設定、同期の順序は変わりません。
- 根拠: mcs/homecare/core/homecare_notifications.py

#### 同じ患者への訪問をまとめたルートでも台帳IDを表示

- 台帳IDは画面の表示にだけ使います。地図サービスへは送りません。
- 根拠: mcs/views/local_chat/schedule.js、tests/views/local_chat_dom_checks.js

#### 入居者の住所が別の地点を示すときに、全員を先頭の訪問先へ案内する問題を修正

- 本人の住所で場所を特定できなければ、行き先が食い違う停車をすべて外します。行き先が決まらなかった停車や、同じ住所の保存位置や検索結果が食い違う場合には、ほかの入居者の位置を転記しません。本人の住所検索で特定した位置は停車を外した場合も保存します。
- 同じ住所の入居者をまとめて訪問するときは、停車ごとに保存位置を照合します。位置が1か所に決まれば、その位置を保存済みの人に別の時刻の訪問があっても住所を再検索しません。まだ位置が分からない人を別の停車でも訪問するときは、ほかの入居者の位置を本人のものとして保存しません。
- 患者の住所を訂正または削除すると、以前の位置は訪問の予定案に使いません。現在の住所に対応する位置がない患者を含む案は確定できません。統計と薬局からの距離の確認でも、位置を未取得として扱います。
- ルート作成を実行したとき、施設の住所がなく、保存済みの位置もない場合は、2人目以降の住所も必要に応じて国土地理院で検索します。氏名や台帳IDは送りません。
- 施設住所がある場合の検索、巡回の停車、訪問の絞り込み、予約の時間枠は変わりません。
- 根拠: mcs/homecare/core/homecare_route.py、mcs/homecare/core/homecare_locations.py、mcs/homecare/core/homecare_proposals.py、mcs/views/local_chat/schedule.js、docs/guides/LOCAL_CHAT.md

#### 使われていない処方差分の入口関数を削除

- 実際の経路は comparison() と内部の関数だけを使っており、動作は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 末尾に「…」を入力した連絡もケアボードの通知から確認できるように修正

- 通知の上限は、患者名などを含む件名が160文字、送信者名を含む本文が400文字です。上限ちょうどで末尾が「…」のときは、元の連絡と照合して省略の有無を判定します。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_messages.py

#### 連結画像を含む JPEG の2枚目以降に埋め込み情報が残る問題を修正

- 最初の画像の終わり（EOI）で保存内容を打ち切り、それより後ろの連結画像と末尾のごみは保存しません。圧縮データの中の詰め物バイト（FF00）・リスタートマーカー（FFD0-FFD7）・マーカーの前の充填バイト（FF の連なり）は終端と区別するため、通常の JPEG やプログレッシブ JPEG の画像内容は変わりません。
- 先頭の画像に含まれる Exif の向き情報はこれまでどおり読み取って表示に使い、本体は除去します。
- 根拠: mcs/homecare/core/homecare_files.py

#### 患者ファイルの削除掃除が登録処理と競合して実体を消し得る問題を修正

- 読み取り専用の接続では書込みロックを取れないため、掃除はロックと読み直しのためにだけ書込み可能な接続を開き、台帳には何も書き込みません。スキーマの移行も行いません。
- 根拠: mcs/homecare/core/homecare_files.py、mcs/homecare/core/homecare_store.py

#### 更新適用の未使用の状態変数を削除

- この変数は main では一度も使われていません。使われていたのは main に入らなかった旧設計の系統だけで、現行は能力証を一回だけ消費し目撃状態を照合する方式で同じ懸念を覆っています。
- 根拠: mcs/ops/release_apply_owner.py

#### 取り違えで取り消した処方を別の患者へ写して入れ直す操作をなくす

- 同じ患者の処方から下書きを作る操作（前回の処方から作る・履歴の処方から作る）は変わりません。写し元の版の照合も変わりません。
- 取消しの理由「患者の取り違え」は残ります。別の患者の処方を写し元として記録した既存の処方（copied_from）は書き換えません。
- 処方の画面から、写す先の患者を選ぶ欄と「患者を選び直す」をなくしました。取り違えで取り消した処方には「この処方から作る」を出しません。
- 根拠: #1084、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_editor.js

#### 処方の薬の候補を採用薬・最近使った薬の順に並べ、採用薬の画面を追加

- 採用薬の画面では、薬を探して採用する、外す、外した薬をもう一度採用する、ができます。外しても記録は消えず、「外した薬も表示」で確認できます。医薬品マスターから消えた薬には「マスターから消えた」と出し、外したあとは「辞書にないため採用できません」と出して、もう一度採用するボタンを出しません。画面の下に医薬品マスターの版と状態、検索用ファイルの作り直しの要否を出します（作成・承認・有効化は CLI のまま）。
- 採用薬を変えられるのは、管理者と、資格が薬剤師か事務の職員です。資格が「その他」だけの職員や資格のない職員の変更はサーバーが拒み（not_qualified）、画面はその理由を表示します。追加・再採用は監査の kind `pharmacy.adopted-drug.add`、外すは `pharmacy.adopted-drug.remove` で残ります。
- CSV の取込み: 1行1品目（コードか薬剤名）、500行・64KB まで、UTF-8 か Shift_JIS（どちらでも読めない文字があれば取り込みません）。UTF-8 にして送信の上限を超える一覧は送らず、分けるよう案内します。行に決まるのは、公式コードか品名（全角・半角や空白の違いはそろえる）が完全に一致したときだけです。名前の一部だけが当たる行は、当たる薬が1つでも候補として見せるだけで保存しません。保存前の確認画面には、採用する行ごとに「N行目「書いた内容」→ 品名（コード）」を並べ、入れない行（規格が複数・名前が完全には一致しない・見つからない）を行番号つきで出します。行番号は空行も数えたファイルの行です。確認の後にマスターか内容が変わったときは保存しません（version_conflict）。取込みは1回の書込みで、品目ごとに監査を残します。
- 最近使った薬は、取り消していない処方のうち処方日が今日を含む直近90日（今日と前の89日）のものを数えます（同じ処方の中の重複は1回）。集計は最大5分持つので、処方を登録してから並びに反映されるまで最大5分かかります。採用薬の変更は次の検索から反映されます。
- 候補は新しい読取り `api/hc/pharmacy/drug-search` から読みます。閲覧モードにも開いている `api/drugs` は台帳を読まず、並び（名前の順）と返す項目は変わりません。語の組み合わせと規格の数字の扱いは `api/drugs` にも効きます。
- 検索専用ファイルがあると、薬価基準コードや長いカナでも探せ、後発品の印も分かります。`mcs drug status` はこのファイルの状態（無い・読めない・辞書と版が違うので作り直しを推奨・使用中）も表示します。
- `mcs drug formulary-add` の説明を「採用薬」から「添付文書の監視対象」に改めました。処方の入力で使う採用薬とは別のものです。
- 語は全角・半角・ひらがな・カタカナの違いをそろえてから比べます。文字の語は品名・一般名・別名・カナの途中一致、英数字の語はさらに公式コード・薬価基準コード・一般名コードの先頭一致でも当たります。
- 後発品の印は公式の医薬品マスター仕様（R08rec1 の項番17「後発品」：0=後発医薬品以外、1=後発医薬品）に従います。それ以外の値や検索専用ファイルが無いときは印を付けません。
- 検索の索引は、辞書の SHA と検索専用ファイルが変わったときだけ作り直します。
- バックアップの在宅の目録（件数を照合する表）に採用薬の表を加えました。この表が入る前に保存した目録は、この表を省いたまま照合でき、その場合はバックアップにもこの表が無いことを求めます（#1123 と同じ扱い）。
- 根拠: mcs/medications/drug_catalog.py、mcs/ops/drug_search_file.py、mcs/ops/import_drug_master.py、mcs/ops/mcs_drug.py、mcs/core/safe_io.py、mcs/homecare/pharmacy/migrations/0021_adopted_drugs.sql、mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/homecare/pharmacy/pharmacy_staff.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_drugs.js、mcs/views/local_chat/pharmacy_lines.js、mcs/ops/backup/backup_evidence.py

#### 処方を剤（Rp）ごとに保存し、頓用の回数・総量・注射の経路・一包化などの組みを記録できるようにする

- 総量は頓用・外用・注射・その他の行に記録できます。混合は同じ剤の中の薬だけで組めます。経路は仮の一覧（皮下・静脈・筋肉・持続皮下・中心静脈・その他）で、薬剤師の確認を受けて直す予定です。
- 薬剤師が新しく登録するときは、登録と服用期間の確定を1回の承認で行えます。薬剤師でないとき、または開始日が欠けているときは、登録ごと受け付けません。事務が登録し薬剤師が後で確定する流れはそのまま使えます。
- 以前に登録した処方（剤の番号がない処方）は、隣り合う行で用法・区分・時点・回数・間隔・日数・開始日・終了日などがすべて同じものを1つの剤として読みます。用法と日数がまったく同じ2つの剤は1つに見えますが、行は失われません。
- 以前の頓用の行は、次にその処方を保存したときに回数の欄へ移して保存し直します。保存しない処方の行は書き換えません。区分が未入力の行は読み替えません。
- 剤の番号がない以前の頓用の行を、現在の入力画面で開いてそのまま保存すると、回数が欠けます（現在の画面は回数の欄を知らないため、日数の欄が空に見えます）。この版は画面の届く後続の版と一緒に本番へ適用するため、この状態は利用者には届きません。
- 服用期間の確定が外れるのは、これまでどおり開始日・終了日・日数が変わったときだけです。回数・総量・グループ・混合・一包化しない理由・経路の変更では外れません。
- 一包化・混合の印だけが付いた以前の行は、自動ではグループや混合の組みになりません。印はそのまま残ります。
- 剤の形で登録された処方を、剤の番号を送らない古い画面から直そうとすると、「画面が古い版」として受け付けません。画面を再読み込みしてから直してください。
- 写す文字は、剤の形の処方では剤ごとに「薬と量／用法 日数」の1行にまとめ、その後にグループ・一包化しない薬・混合を1行ずつ出します。以前の処方は、頓用の「N回分」を除いて今までどおりの文字です。前回との違いには回数・総量・経路・投与方法・一包化しない理由の変化も出ます。
- 薬局の確認に使う「服用期間の確定待ち」の読取りと、入力中の処方を保存せずに見込み日と前回との違いを計算する読取りを追加しました（画面は後続の版で使います）。
- 変更履歴では処方の操作を「処方の登録」「処方の取消し」「服用期間の確定」のように表示します。
- 根拠: mcs/homecare/pharmacy/migrations/0020_rx_rp.sql、mcs/homecare/pharmacy/pharmacy_rp.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_tables.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_api.py、mcs/core/error_codes.py、mcs/ops/mcs_local_chat.py、tests/homecare/test_pharmacy_rp.py、tests/homecare/test_pharmacy_prep.py

#### 用法の候補（番号つきの一覧）を追加し、患者の前回・よく使う用法の順に候補を返す

- 照合: 数字だけなら番号の完全一致（全角の数字も可）、かなだけなら読みの先頭一致（ひらがなとカタカナは区別しない）、それ以外は用法の文字の一部（空白と全角・半角の違いはそろえる）で探します。空のときも同じ順（前回・よく使う用法・番号の順）に最大20件を返し、21件目からの件数を more で返します。外した用法は番号つきの候補に出しません（患者の前回の処方で使っていた用法は、前回として番号なしの文字で出ます）。
- 前回: 同じ薬のコードが最後に出た処方のその薬の行の用法、次に最後の処方の同じ位置の剤（1から数える）の用法を先頭に出します。登録済みの処方を直しているときは、その処方自身を前回として出しません（exclude_id）。処方日が今日より後の処方も前回にしません。一覧に無い用法も文字のまま出し（番号なし）、一覧にある文字ならその行として出します。内訳が記録されていない用法は、用法の読み取り規則（推測しない）で読んだ値を返します。
- よく使う順: 取り消していない処方のうち処方日が今日を含む直近90日（今日と前の89日）の行の用法（処方日が今日より後の処方は数えません）を、空白と全角・半角の違いをそろえて数えます（同じ処方の中は1回）。集計は最大5分持つため、処方の登録から並びへの反映まで最大5分かかります。管理画面の「使った回数」も同じ数です。
- 番号は1〜999で、外した用法の番号も使えません（invalid_fields）。修正・外す・戻すは表示した版と照合し（version_conflict）、並べ替えは表示した一覧の digest と照合します。資格が「その他」だけの職員と資格のない職員の変更はサーバーが拒みます（not_qualified）。監査の kind は pharmacy.usage-preset.create・update・remove・reorder で、戻すは update として残ります。外しても行は消えず、戻すと並びの最後に入ります。外したときの画面の文は、番号つきの候補に出なくなることと、患者の前回の処方で使った用法は前回として番号なしで出ることを示します。
- CSV の取込み: 1行「番号,用法,読み」（読みは省略可）、500行・1行100字まで。ファイルと、確認・取込みの送信本文はそれぞれ64 KiBまでです。取込みの本文は行番号と項目名を含むため確認より大きくなり、500行・100字以内でも上限を超えることがあります。そのときは取込みのボタンを押せず、ファイルを分けるよう示します。見出しの行（先頭が「番号」）と空行は飛ばし、行番号は空行も数えます。確認では行ごとの誤り（列の数（閉じていない引用符を含む）・番号・用法・読み・ファイル内の番号の重複）と、既にある番号（上書きになる）を示します。取込みは1回の書込みで、新しい番号は用法の文字から読んだ内訳で追加し、既にある番号は上書きして版を上げ（文字が変わったときは内訳を読み直す）、同じ内容の行はそのままにして、変えた行ごとに監査を残します。確認の後に一覧が変わったときは取り込みません（version_conflict）。外した用法の番号を上書きしても外したままです。
- 区分「毎日使う薬」の表示名を「内服」にしました。保存する値（regular）と検査は変わりません。
- バックアップの在宅の目録（件数を照合する表）に用法の候補の表を加えました。この表が入る前に保存した目録は、この表を省いたまま照合でき、その場合はバックアップにもこの表が無いことを求めます（#1123 と同じ扱い）。
- 根拠: #1084、mcs/homecare/pharmacy/migrations/0025_usage_presets.sql、mcs/homecare/pharmacy/pharmacy_usage_presets.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_tables.py、mcs/homecare/pharmacy/pharmacy_usage.py、mcs/ops/backup/backup_evidence.py

#### 処方を剤の表とキーボードで受け付ける作業面にし、用法の候補を管理する画面を足す

- 「＋ 処方を受け付ける」で開くと受付日時が入り、Enter で薬名から1回量、次の薬名へと進み、薬名を空のまま Enter を押すとその剤を閉じて用法・日数へ進み、Ctrl+Enter（Mac は ⌘+Enter）で確認へ進みます。
- 登録と同時の確定は、確認の画面で初めから選んであり、外せます。事務の職員の登録と、登録済みの処方の変更では、これまでどおり登録と確定を分けます。
- 同じ患者の処方から作る「この処方から作る」→「下書きを作る」は、受付日時をその時刻にし、処方日と服用期間を空けて作ります。
- 用法の候補の画面では、候補の追加・変更・外す・並べ替え・CSV の取込みができます。
- 表の行の操作（挿入・外す・前の剤とまとめる・新しい剤に分ける・別の剤へ移す・詳細）は Alt+Enter・メニューキー・Shift+F10 か行の右端のボタンで開きます。外した薬は「元に戻す」で戻せます。戻した薬には、外す前に用法の読み取りで入った1日の量を戻さず、保存のときに今の用法で読み直します（読み直した1日の量が入るのは、剤の薬が1つのときだけです）。「前の剤とまとめる」を剤の用法の欄から行うと、まとめた先の剤の用法の欄へ移ります。
- 1つの処方に入れられる薬は60件までです。超えると登録できず、表の下に件数を示します。
- 頓用の剤で「回数×1回量」から入れた総量は、薬を別の剤へ移す・前の剤とまとめると移った先の回数で計算し直し、頓用以外の剤へ移ると消えます。手で入れた総量と保存してあった総量はそのままです。総量の欄の数を最後まで入れていないときは、空欄として保存せず、直すよう示します。用法の候補を選び直すと、前の用法から画面が入れた内訳（1日の回数・間隔・時点・1日の量）を消してから新しい候補の内訳を入れます（手で入れた内訳は残ります）。用法を読み取れなかったときは、前の用法から決めた区分も外れます。番号を入れて Enter を続けて押しても、最後の候補の応答で番号の用法が入ります。
- 区分は、剤のすべての薬にマスターのコードと剤形があれば剤形から決め、剤形がそろわないときや内服・注射・外用以外の剤形のときは選ぶ欄を出します。コードや剤形の分からない薬があるときは用法から決め、用法でも決まらないときに選ぶ欄が出ます。薬を外す・戻す・移す・剤を分けると区分を決め直します。用法から決めた区分は、用法を読み取れない書き方に変えると外れ、選ぶ欄が出ます。手で選んだ区分は薬や用法を変えても変えません。
- 用法の欄で数字だけを入れて Enter を押すと、その番号の用法を使います。候補にない用法は文字のまま入れられ、欄を離れると決まった書き方だけを読み取ります。
- 前回Do は剤・調剤のグループ・混合・コメントをすべて写し、処方日を空けます。開始日は前回の定期の剤が終わった次の日を入れます。処方元が複数あるときは番号で選び、登録後に残りの処方元を続けて写せます。写した処方元はもう選べず、読み込むあいだはほかの処方元も選べません。読み込むあいだに入力や行の操作をしたとき、処方を保存したときは写しません。薬や、医療機関・診療科・処方医・定期/臨時・メモ・処方日を手で入れてあるときは、置き換える前に確かめます。
- 読み取りなどで作った下書きの「要確認」の行は、直すか「このまま使う」を選ぶまで登録できません。
- 行の操作（外す・移す・分ける）も未保存の変更として、画面を離れるときに確かめます。保存した処方の各薬の用法の読み取り方（usage_read）は、その剤の用法を読み直すか手で直すまで薬ごとに保ちます。
- 右の列に、次に押すボタンと、保存前の内容で計算した前回との違い・次回の見込み日が出ます。前回との違いは、入力した処方元・処方日・定期/臨時に合わせて計算し直し、保存後の比較と同じ相手（同じ処方元の前回の定期の処方）と比べます。銘柄の変更も保存後の比較と同じく一般名で対応づけます。臨時の処方は比べず、その旨を表示します。
- 作業面の上部にアレルギー・副作用歴と患者の注意事項が出ます。
- 表の先頭の行で定期／臨時を「未入力」のままにすると、「未選択です。区別のない処方は推定として扱われます。」と出ます。選ぶと消えます。
- 用法の候補の CSV は64KBまでで、送る前に画面で大きさを確かめます。取込みの前に、新規・上書き・誤りのある行を確かめられます。外した行の番号を上書きしても、外したままです。用法の候補の画面では、保存の応答はそれを送ったフォームだけを閉じ（応答待ちのあいだに開いた別の行の修正や、次に入れ始めた用法、保存の応答を待つあいだに同じ修正へ続けて入れた内容は残ります。続けて入れた内容は、保存し直すまで保存されていないと示します）、先に選んだ CSV の取込みの結果は、後から選んだファイルの確認画面の上には出しません（一覧は読み直します）。
- 幅760px以下では剤ごとのまとまりとして縦に並びます。幅699px以下の端末で新しい処方の登録を閉じる扱い（rx-mobile-create-gate）は、この作業面の「処方を受け付ける」「前回Do」「この処方から作る」にも同じく働きます。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_usage_presets.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/homecare.css、#1084

#### 連絡の検索で % と _ がワイルドカードとして働く問題を修正

- 検索語の %・_・\ をエスケープして LIKE に渡し、ESCAPE 句を付けました。
- エスケープの処理はタスク検索と通知検索に別々にあったものを homecare_store の escape_like に集約し、3か所で共通に使います。画面ごとの検索結果の意味の食い違いはなくなります。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_tasks.py、mcs/homecare/core/homecare_notifications.py

#### バックアップの照合で、処方の調剤グループ・混合の3表も行数を確かめる

- 照合は、バックアップに保存された目録が記録している表の組で行います。記録を省いてよいのは今回足した3表だけで、ほかの表が欠けた目録や、知らない表を含む目録は受け付けません。
- 3表の行数を記録していない古い目録で、3表を含むバックアップを照合した場合は失敗します。
- 根拠: #1123、mcs/ops/backup/backup_evidence.py

#### restricted 起動で事業所全体のリストに範囲外の患者の行が返る問題を修正

- 対象は pharmacy/missing-starts・pending-periods・usage-review・holiday-prep・expected-overdue・cooperation/cases・cooperation/incidents・cooperation/enrollments・cooperation/settlement です。
- 絞り込みは SQL で行うため、件数の上限やページの境界は従来どおり正しく数えられます。
- 範囲外の行を落とすだけで、範囲内の行の内容・並び順に変更はありません。
- 精算の確認文と実績報告の写しは事業所全体の文書のため、制限した起動では作れません（一部だけの文書が月全体に見えるのを防ぐため）。事業所全体の起動では従来どおり作れます。
- 制限した起動の精算・報告の画面では、使えない「確認文を写す」「実績報告の下書きを写す」のボタンを出さず、事業所全体の文書である旨の説明を表示します。起動の制限は session の office_wide で画面に伝え、患者の表示の絞り込み（全体・自分の担当・施設など）とは区別します。
- 制限した起動の精算の合計行には、範囲内の患者だけの集計であることを明記します（月全体の合計と誤認しないため）。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_cooperation.py、tests/homecare/test_patient_scope_guard.py、mcs/views/local_chat/pharmacy_cooperation.js、mcs/ops/mcs_local_chat.py

#### 読取りの登録に患者情報の対象宣言を必須化し、宣言のない読取りは登録できないようにします

- 対象は core の68経路と薬局の49経路の全読取りで、それぞれ patient（1人の患者）・office（患者をまたぐ・事業所の情報）・reference（患者情報を含まない）・self（登録情報や連絡の仕組みが独自に範囲を削る）のいずれかを宣言します。self 以外では patient・patient_id を直接指定した読取りが中央で拒否されます。処方や訪問の番号から患者をたどる読取りは、この宣言だけでは検査されず、従来どおり各経路の内部で番号から患者を解決して拒否する検査が必要です。
- self は中央の拒否を通らないため、対象となる経路の集合を試験で固定しています。新しい経路を self にするにはレビューを伴う意識的な変更が必要です。
- 範囲外の患者を指定した読取りの拒否・行の絞り込みの動作そのものは前回までの修正どおりで、この変更による応答の違いはありません。
- 患者情報の対象の宣言は機械可読の経路一覧（describe）にも載り、権限の文書化（#1206 の残件）の土台になります。
- 根拠: mcs/homecare/core/homecare_registry.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_patient_scope_guard.py、tests/homecare/test_homecare_route_registry.py

#### 患者の変化ボードで、同じ日の複数の訪問が1つのチップにまとまらない問題を修正

- 訪問の印も、取り込み時の印と同じ共通の足し込み処理で同じ日・同じ種類の既存の印へ件数と参照を足します。
- 参照の保持数（20件まで）と全件数の数え方、チップを開いたときの遷移先の扱いに変更はありません。
- 根拠: mcs/views/patient_board.py、tests/views/test_patient_board.py

#### ルート計画で同じ施設・同じ担当・同じ時刻の個別訪問を1つの停車にまとめる

- まとめられるのは巡回に入っていない訪問のうち、患者が施設に入居していて、担当が同じで、開始時刻が同じか両方とも時刻がないものだけです。
- 担当が決まっていない訪問はまとめません。
- 停車の見積もり滞在時間の計算はこれまでどおりです（人数×20分。既定の見直しは #558 の聞き取り待ち）。
- 根拠: mcs/homecare/core/homecare_route.py

#### 処方の入力を速くし、一包化・混合・コメントと受付日時・定期/臨時の区別を記録できるようにする

- 候補は入力の途中で薬剤マスターを検索して出ます。日本語の入力途中（変換中）には検索せず、Escで候補を閉じられます。マスターから選んだあと薬剤名を手で直すとコードの対応は外れ、確認し直す形になります。
- 複製では処方日・受付日時・服用期間と期間の確定を引き継がず、写し元の処方は変わりません。履歴の処方からは「この処方から作る」→「下書きを作る」で下書きを作り、処方日と服用期間を入れて登録します。写し元が同じ患者のものかと版はサーバーで確かめ、別の患者の処方からは複製できません。
- 受付日時は任意入力で、登録方法はサーバーが複製か手入力かを記録します。定期・臨時の区別が未入力の処方はどちらとも決めつけず、これまでどおり見込み日の計算に含めます。
- 外した薬の行は、保存前なら「元に戻す」で元の入力ごと戻せます。処方の登録・更新だけは通信量の上限が通常より大きく、60行分の内容も送れます。
- 医療機関の欄にはその患者の過去の表記が候補として出るため、表記ゆれを増やしにくくなっています。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/migrations/0019_prescription_entry.sql、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/ops/mcs_local_chat.py

#### 処方の「前回との違い」が処方元の違う処方と比べられることがある問題を修正

- 比較の相手は、同じ患者・同じ処方元（処方元の統合をたどる）・取消しを除く・臨時を除く、対象より前の直近の1件です。処方詳細・訪問前の1枚・写しの3経路と、計画の見直しに並べる比較で同じ選択を使います。
- 定期・臨時の区別が未入力の処方を含む比較で行が減っているときは、「比べる相手が違うためかもしれません」と注意を表示します。
- 同じ薬剤が2行ある処方で、行の順序だけが変わった場合は違いを出しません。内容が同じ行を先に対応付け、残りを薬剤名と行の順で対応付けます。
- 訪問前の1枚は、臨時の処方が直近にあっても定期の経過で比較します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy_history.js、docs/guides/LOCAL_CHAT.md

#### APIキーの設定で、提供元の既知の形式と合わない入力に警告を表示

- 警告は入力の直後にだけ表示され、保存の確認手順・既存の.envの保護・同時変更の検査に変更はありません。
- キーの値そのものは警告にも画面にも表示しません。
- 入力の検査は対話式の設定経路だけに適用され、実行時の解析経路・費用・送信条件に変更はありません。
- 根拠: mcs/ops/setup/api_key_setup.py、tests/ops/test_api_key_setup.py

#### 在宅ケアDBのschemaとmigrationを機械検査する開発基盤を追加

- 既存テーブルのうち規約に合わないもの（updated_at を持たないもの・変更禁止トリガのないもの・略称のindex名）は、修正ではなく例外と理由の記録として登録してあり、schema の書き換えは行いません。
- 新規インストールと1件ずつの段階適用で schema が一致することの試験を追加しました。
- 根拠: mcs/homecare/core/homecare_schema_contract.py、mcs/homecare/core/homecare_tables.py、mcs/homecare/pharmacy/pharmacy_tables.py、tests/homecare/test_homecare_schema_contract.py

#### セットアップの保存前確認で、期限切れの全体利用期限があるとき滞留分を「期限なし」で送信すると表示する問題を修正

- 期限切れの場合は「OpenAI・Anthropicへの個別の投稿・添付OCR・意味解析の新規送信は行いません」と表示されます。
- 誤った送信予告が表示されるだけで実際の誤送信は発生していませんでした。
- 根拠: mcs/ops/setup/setup_wizard.py、tests/ops/test_setup_save_confirmation.py

#### まとめ配信で繰り越して掲載した投稿を「24時間より前で対象外」と二重に数える問題を修正

- 対象外の件数は、繰り越しで掲載されず24時間の枠にも入らなかった投稿だけを数えます。
- 根拠: mcs/notify/notify_periodic_summary.py、tests/notify/test_notify_periodic_summary.py

#### 空きの検索が「その他」など休めない種類の予定も不在として扱う問題を修正

- 空きの検索は、訪問の重なり警告と同じ判定（種類が unavailable_events に含まれるか）で予定を数えます。
- 訪問の所要時間の目安・稼働の曜日と時間帯・警告の条件に変更はありません。
- 根拠: mcs/homecare/core/homecare_schedule.py、tests/homecare/test_homecare_free_slots.py

#### 不在期間の訪問予定を元に戻すときに実施済みの訪問を区別

- 同じ日時の訪問を見分けられるように、既存の訪問を確認する一覧には訪問番号も表示します。
- 取り消し履歴や対象の件数を読み取れないときは、対象がないと表示せずに再読み込みを案内します。
- 取り消しや復元の対象は変わりません。確認後に対象の訪問が変わった場合は操作を止めます。
- 根拠: mcs/homecare/core/homecare_visit_batches.py、mcs/views/local_chat/absences.js、mcs/views/local_chat/schedule.js

#### 施設の回診の一覧などで、入居者が多いと不在の確認が失敗する問題を修正

- 不在の照会は、患者の人数分の引数を並べる代わりに、ほかの在宅業務の照会と同じく患者の一覧を1つの引数で渡します。同じ患者の不在の期間は重ならないため、結果は変わりません。
- 根拠: mcs/homecare/core/homecare_absences.py、tests/homecare/test_homecare_rounds.py

#### 採用薬CSVで同じ品名の別製品を見落とす問題を修正

- 部分一致の候補が200件を超えても、完全一致する製品を見落とさないようにしました。
- 根拠: mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/medications/drug_catalog.py、mcs/views/local_chat/pharmacy_drugs.js

#### 採用薬のCSVを選び直したときに前のファイルの確認画面が出る問題を修正

- 取り込みを終えたときや確認をやめたときは、CSVを選ぶボタンにフォーカスが戻ります。
- 根拠: mcs/views/local_chat/pharmacy_drugs.js

#### 採用薬の変更後に検索候補の採用状態を更新

- 入力が変わると古い候補を消し、遅れて届いた一覧や検索結果が新しい内容を上書きしないようにしました。
- 根拠: mcs/views/local_chat/pharmacy_drugs.js

#### 採用薬の照合で空白を挟む数字を区別

- CSVの完全一致判定と一覧の絞り込みで、数字の間の空白を区切りとして扱います。通常の処方検索と候補の表示順は変わりません。
- 根拠: mcs/medications/drug_catalog.py、mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/views/local_chat/pharmacy_drugs.js

#### 解析結果の圧縮で読み取れない既存行があっても次の行に進めるように修正

- 再開位置が台帳で扱える範囲を超えている場合は、書き込みロックを取得する前に入力エラーを返します。書き換えには従来どおり人の確認と理由が必要です。
- 根拠: mcs/core/ledger/artifact_content.py、mcs/ops/mcs_artifact_compress.py

#### 圧縮して保存した解析結果を読めるようにする（読取りの準備）

- 新しい共通モジュール artifact_content が、圧縮形式（MCZ1＋展開後のバイト長10桁＋zlib）を元の文字列へ1文字も違わずに戻します。展開は宣言した長さまでに限り、長さの不一致・余分なデータ・壊れたストリーム・不正な UTF-8・NUL を含むものは読めない行として扱います（既存の読めない行と同じ扱い）。
- Ledger.artifact_add_tx は圧縮対象の種類（ENCODE_KINDS）だけを圧縮して書きます。この版では対象を空にしているため、何も圧縮しません。
- 意味解析の読取り（semantic_store・semantic_summary_stages・semantic_send_gate・semantic_publication・semantic_notice・semantic_chunk_cache）、スナップショット要約の復元（mcs_queries）、ケアボードと確認画面（view_qc・summary_review）、評価（semantic_blind・semantic_lifecycle）、意味解析の実行記録を読む診断（job_diagnostics・pipeline_doctor・semantic_observe・operational_progress）が、解析の直前に元の文字列へ戻します。保存済みのハッシュと証明は展開後の値から計算するため変わりません。
- 患者単位の読取りの事前確認（care_event_sources・measurement_reader）は、圧縮された解析結果を宣言された展開後の長さで数えて上限と比べ、NUL の検査は展開時に行います。TEXT の行の長さと NUL の検査は従来どおりです。
- pattern_cards の人名の拒否リストは、圧縮された解析結果の中の名前も集めます。展開できない圧縮行があれば、従来の読取り失敗と同じく検査せずに失敗します。
- 既存の行を圧縮形式へ移す（または --decode で元に戻す）コマンド mcs/ops/mcs_artifact_compress.py を追加しました。既定は試行で件数と保存バイト数だけを表示します。書き換えには --apply・--confirm-human・--reason が必要で、run.lock を短い単位で取り直しながら進み、本人専用の記録（data/artifact_compress/ 配下の操作IDごとのJSON）を残します。この版では圧縮の対象がないため、圧縮側は実行できません。
- locked_command に、run.lock と更新・復元の保留を確かめたうえで任意の処理を台帳に対して行う run_locked を追加し、apply_locked はそれを使う形にしました。apply_locked の動作は変わりません。
- 移行の1回分は、対象の行を1行ずつ読み、読んだ量がバイト数の上限（既定4MiB）に達した時点で読むのをやめます。上限の行数（300行）をまとめて先に読み込むことはなく、書込みロックを持つ間に読む量と使うメモリは上限と1行分に収まります。
- 根拠: mcs/core/ledger/artifact_content.py、mcs/core/ledger.py、mcs/core/mcs_queries.py、mcs/semantic/semantic_store.py、mcs/semantic/semantic_summary_stages.py、mcs/semantic/semantic_send_gate.py、mcs/semantic/semantic_publication.py、mcs/semantic/semantic_notice.py、mcs/semantic/semantic_chunk_cache.py、mcs/semantic/eval/semantic_blind.py、mcs/semantic/eval/semantic_lifecycle.py、mcs/views/view_qc.py、mcs/views/summary_review.py、mcs/views/operational_progress.py、mcs/ops/commands/job_diagnostics.py、mcs/ops/diagnostics/pipeline_doctor.py、mcs/ops/semantic_observe.py、mcs/patients/care_event_sources.py、mcs/patients/measurement_reader.py、mcs/extract/eval/pattern_cards.py、mcs/ops/commands/locked_command.py、mcs/ops/commands/artifact_compress_cli.py、mcs/ops/mcs_artifact_compress.py

#### 意味解析の解析結果を圧縮して保存する

- 対象の種類は semantic_facts・semantic_extraction_chunk・semantic_summary・semantic_summary_chunk・semantic_candidate・semantic_drain_run で、先頭 MCZ1 の BLOB として保存します。患者の経過まとめ（patient_rollup）・抽出（extract_llm）・クラウド利用記録・判定（semantic_assess）などほかの種類は従来どおり TEXT のままです。
- artifact_content.ENCODE_KINDS を semantic_facts・semantic_extraction_chunk・semantic_summary・semantic_summary_chunk・semantic_candidate・semantic_drain_run の6種類にしました。Ledger.artifact_add_tx はこの6種類の新しい行だけを圧縮します。
- 圧縮するのは 1024 バイト以上・64MiB 以下で、NUL を含まず、圧縮後が元の 80% 以下になる文字列だけです。それ以外は従来どおり TEXT で保存します。
- 既存の行を移すコマンド mcs/ops/mcs_artifact_compress.py は、--kinds を省くとこの6種類を対象にします。既定は試行で、書き換えには人の確認と理由が必要です。
- 圧縮に未対応の版まで戻す手順: バックアップを取り、圧縮行を書き込む常駐処理（gateway・抽出 worker・意味解析・LINE WORKS アダプター）をすべて停止します。所有者の承認を得て、この版の mcs/ops/mcs_artifact_compress.py を --decode --apply --confirm-human --reason '理由' 付きで実行します。途中で止まった場合は記録の next_after_id を --after-id に指定して再開します。完了後に --decode の試行で対象6種類の圧縮行がすべて0件であることを確かめてから、未対応の版を起動します。書込みが続いている間に復号すると、圧縮行がまた作られます。
- 既存の行を圧縮する場合は、バックアップを取ったうえでまず試行（--apply なし）で件数を確かめ、所有者の承認後に --apply --confirm-human --reason '理由' を付けて実行します。圧縮で空いた領域をファイルから返すには別途 VACUUM が必要です。
- 根拠: mcs/core/ledger/artifact_content.py、mcs/ops/mcs_artifact_compress.py

#### 手動起動のケアボードでも画面ファイルをまとめて配信

- 手動起動の専用URLは引き続きブラウザーに保存させません。常駐版では結合ファイルの更新確認に使うETagを圧縮の有無ごとに一度だけ計算します。
- 根拠: mcs/ops/local_chat/local_chat_assets.py、mcs/ops/mcs_local_chat.py

#### 担当解除・交代後に「自分の担当」の表示を更新

- 別の役割で担当を続ける患者や、担当患者が残る共用ルームは引き続き表示対象になります。
- 担当範囲を取得できない場合は以前の範囲を使わず、再読み込みを案内します。未保存の入力がある場合は画面の切り替えを保留します。
- 根拠: mcs/views/local_chat/relationships.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/chat.js

#### 補正しても同じ抜けが3回残るページの自動解析を止める

- 補正後の抜けと自動停止を、状態の保留理由に分けて表示し、稼働通知で確認方法を案内します。時間切れや通信待ちは停止回数に含めません。追加記録に本文は保存しません。
- 取得範囲、使用モデル、検証条件、クラウドへの送信条件、原本の保持期間、既読化、通知の承認条件は変わりません。
- 根拠: mcs/extract/attachment_inference.py、mcs/extract/attachment_inference_checkpoints.py、mcs/ops/mcs_ocr.py、mcs/ingest/health_alert_text.py、tests/extract/test_attachment_inference.py、docs/guides/ATTACHMENT_OCR.md

#### 監査ログで期間を間違えても前のタブの記録が残らないように修正

- 条件を変更すると、次のページに進む前に「絞り込み」で一覧を更新するよう案内します。絞り込む前のCSVには、表示中の記録とその取得条件が入ります。
- 読み込みに失敗した後に条件を変更して再試行すると、新しい条件の先頭から表示します。
- 根拠: mcs/views/local_chat/staff.js

#### 出力履歴の帳票を区別し、ページを戻っても同じ記録を表示

- 処方の出力はコピー用テキストを作った記録です。クリップボードへのコピーが成功したかどうかは示しません。画面には処方全体の行数と、出力した項目を表示します。
- 「絞り込み」を押すかタブを切り替えると、新しい記録を含めて読み直します。記録がない場合の重複した案内も省きました。
- 根拠: mcs/views/local_chat/staff.js

#### バックエンド全体監査で見つかった収集・復旧・LLM・意味解析・通知・ケアボードの不具合21件を修正

- writer_lock.py: restart_intent_active() が mcs_recovery_gateway.py の書き出す float 型の helper_started_at を受け入れるように修正。
- session_recovery.py / run_command_modes.py / attachment_refetch.py / update_execution.py / mcs_cli.py: ProviderSettingsUnreadable の未捕捉と設定読取不能時のアカウント照合フェイルオープンを修正。
- local_backup.py: 圧縮済み homecare-*.db.xz バックアップの .db.files サイドカー判定・last_backup 表記・欠損時展開復旧・一時ファイル掃除を修正。
- extract_llm_prepare.py / cloud_inference.py / cloud_backlog_pool.py / semantic_transport.py: unpinned 予約復旧のタプル長不一致、進行中プロファイル変更時の client 不整合、selected_key() の cfg 渡し漏れを修正。
- patient_context_refresh_save.py / patient_context_reset.py / patient_context_refresh_selection.py: 隠し再スキャン昇格の source_key 絞り込み、リセット対象への SCAN_RESCAN/CHUNK_RESCAN/WORK_COUNTS 追加、Lane A クォータ待ち中の rescan 候補保持を修正。
- semantic_job_summary.py / semantic_job_audit.py / semantic_summary_stages.py / semantic_llm.py / semantic_due_selection.py: 世代/モード移行時の空要約 hold ループ、クラウド要約修復の単一パート証跡検証、一時除外ジョブの選択キャッシュ保持を修正。
- adapters/discord/actions.py / adapters/lineworks/actions.py / read_model.py / registered_data.py / local_chat_files.py / local_chat_homecare.py: Discord 複数ルート遅延応答・スレッド内確定、LINE WORKS navigation 10件分割、read_model 除外プロジェクト適用、Care Board DB 接続失敗時の 503 応答を修正。
- 根拠: mcs/core/writer_lock.py、mcs/core/local_backup.py、mcs/ingest/session_recovery.py、mcs/ingest/run_command_modes.py、mcs/ingest/attachment_refetch.py、mcs/ops/update/update_execution.py、mcs/ops/mcs_cli.py、mcs/extract/llm/extract_llm_prepare.py、mcs/llm/cloud_inference.py、mcs/llm/cloud_backlog_pool.py、mcs/semantic/semantic_transport.py、mcs/patients/patient_context_refresh_save.py、mcs/patients/patient_context_reset.py、mcs/patients/patient_context_refresh_selection.py、mcs/semantic/semantic_job_summary.py、mcs/semantic/semantic_job_audit.py、mcs/semantic/semantic_summary_stages.py、mcs/semantic/semantic_llm.py、mcs/semantic/semantic_due_selection.py、adapters/discord/actions.py、adapters/lineworks/actions.py、mcs/views/read_model.py、mcs/views/registered_data.py、mcs/ops/local_chat/local_chat_files.py、mcs/ops/local_chat/local_chat_homecare.py

#### 更新前の添付コピーを中断した場合に未完成のバックアップを残さない

- 途中で停止した理由は呼び出し元に伝えます。復元や保持期間の設定は変更しません。
- 根拠: mcs/core/local_backup.py、tests/core/test_local_backup_homecare.py

#### 日次バックアップで未保存の添付を優先

- 未保存の添付とサイズの異なる添付を先に処理し、保存済みの添付も内容を検査します。時間切れの際は削除を見送ります。
- 根拠: mcs/core/local_backup.py

#### 在宅台帳のバックアップで訪問の進捗・履歴・作業の3表を検査

- 薬局機能を後から無効にしても、台帳に移行番号0024の記録があれば3表を確認します。
- 3表の件数を記載しなかった旧版の目録は、薬局の移行番号0024なら18項目、0025なら用法プリセットを含む19項目がすべてそろう場合に読み取れます。台帳のファイル全体、移行履歴、記載された件数を照合します。
- 3表の件数を記載した従来の21項目の目録も、用法プリセットの表がまだない台帳で読み取れます。新しく作る目録は用法プリセットを含む22項目です。
- 未圧縮の在宅台帳の日次コピーは、旧版の検証済み記録だけでは検査を省略しません。
- 根拠: mcs/core/local_backup.py、mcs/ops/backup/backup_evidence.py、tests/core/test_local_backup_homecare.py、tests/ops/test_mcs_backup_homecare.py

#### 24GBのMacの新規導入で選ぶローカルAIモデルをQwen3.5-9Bに変更

- install.sh の select_model_profile で、24GB以上32GB未満の分岐を削除し、qwen3.5-9b を既定にしました。MCS_LOCAL_MODEL=qwen4-35b-a3b-iq3xxs の明示指定は従来どおり使えます。
- 更新計画（update_preflight）が再導入に必要な空き容量を見積もるときのモデル予測を install.sh と同じ梯子に合わせ、24GBのMacではQwen3.5-9Bの取得量で見積もります。
- 根拠: install.sh、mcs/ops/update/update_preflight.py、docs/guides/INSTALLATION.md

#### 初回導入・ケアボード初期起動・初日の収集と通知・診断の不具合を修正

- attachment_ocr が未設定または無効のとき、本文のない添付だけの投稿で patient_context_refresh が待ち続ける不具合を修正しました。
- 常駐ワーカーが作業件数を集計するとき、1人分の読取りが1回の持ち時間（10秒）を超えても、その結果を捨てずに数えて次の患者へ進みます。これまでは読取りの重い患者がいると毎回同じ患者を読み直し、集計が保存されず、doctor の作業待ち件数が「時間内に確認できませんでした」か古い値のままになりました。doctor 側の期限付き集計は変えていません。
- 初回スナップショットの作成前でも、ケアボードの在宅台帳（患者登録・シート・編集）と日次締めの確認が 503 にならず動き、MCS 側は初回収集待ちとして表示します。初回収集前（原本台帳もスナップショットの公開記録もない状態）の締め履歴（api/ops/closing.history）は 503 closing_not_ready を返し、画面には初回のMCS収集の完了を待つ案内を表示します。初日でも原本台帳を読めない場合は closing_unavailable として通常のエラーと再試行を表示します（以前は初回待ちの案内で隠れていました）。
- スナップショットが一度公開された後に消えた場合（data/snapshots/.publish-sig.json に published_at がある場合）、在宅台帳の MCS 連携の読取りは空を返さず従来どおり 503 storage_unavailable を返し、session の snapshot_ready も true のままです。画面は初回待ちの案内ではなく再試行を表示します。常駐ケアボードの起動時も、公開済みのスナップショットが壊れている・旧形式・消えた場合は「初回収集待ち」ではなく、開けないため 503 を返すことと再公開・更新の確認を案内します。503 で閉じる動作と起動の継続は変わりません。
- 初回収集が完了したとき、別の確認経路が先に検知したり世代の確認が1回失敗したりしても、次の定期確認（60秒ごと）でケアボードの画面が初回待ちから切り替わります。
- 事業所の「システムの状態」は、スナップショットが未作成・読み取れないときも、運用記録・待ち件数・添付ファイル照合を表示します。スナップショットの作成時刻は、初回の作成前なら「未取得」、作成後に読み取れないなら「読み取れません」、取得できていない患者の件数は「未確認」と表示します。
- ケアボードの「今日を締める」の集計と翌日の繰越しから、初回取込みの過去投稿（部屋を初めて収集した時点より前の投稿）を除きます。日次サマリー・通知同期と同じ扱いで、至急の過去投稿も除きます。以前の締め記録に残る過去投稿も翌日の集計と繰越しの表示から除きます。保存済みの締め記録と締め履歴の表示は変えていません。
- ケアボードの通知センターは初回取込みで後から届く導入前の過去投稿（_initial_import.role が history、または初回取込みの境界時刻より前の投稿）について「【MCS】新着投稿」の通知を作りません。通知の読み位置は進むため、その後の新着は従来どおり届きます。未完了の緊急フォローアップ（mcs_urgent）は過去投稿でも通知します。初回導入と、運用中に新しく登録された部屋の両方が対象です。
- mcs setup browser でログインを確認した直後に、初回収集をバックグラウンドで1回起動します。共有アカウントの確認は y・yes・1・はい を肯定として受け付け、想定外の入力は聞き直します。個人アカウントや不明の場合の扱い（固定URL・職員登録には共有アカウントの確認が必要）は変えていません。
- mcs setup accounts で「このMacで開く」が失敗したときは、iPhone 用の QR コード（osascript のダイアログ）で続けるかを尋ねます。Enter は「はい」です。
- mcs setup remote --tailnet-https の待受確認は、回数ではなく約130秒（証明書取得の上限90秒に40秒を加えた時間）で打ち切ります。直接 HTTPS の職員認証構成では訪問ルート設定（--route-settings）を有効にできます。
- Slack・Discord の初期設定で、project_ids_auto の新規既定をオン、profile の既定を default にしました。ID の書き方の誤り（#名・@表示名・URL・空白）は、ウィザードで回答中の項目に新しく入力した値だけを拒否します。前の項目で保持した既存値や Enter で保持した現在値は、保存時の警告にとどめます。standalone の運用通知先（notify_system_target）に Slack の DM（D...）は新しく指定できません。
- project_ids を空欄のまま全患者の自動対象（project_ids_auto=true）を書くのは、mcs setup init の対話で Enter を選んだときと、利用者自身が mcs setup init --yes を実行したときだけです。slack-channels など内部の非対話経路は未設定として報告し、対象を広げません。明示した project_ids を保存するときは project_ids_auto をオフにします。Hermes モードで hermes config get が plugin 設定を読み取れない場合（タイムアウト・CLI 不在・未設定以外の非0終了）、その項目は変更せず未設定として失敗を返し、既存の project_ids を自動範囲に置き換えません。
- Slack のチャンネル準備が slack_setup_worker_pending または slack_setup_not_ready_or_config_changed で止まったときは、トークン・操作許可ユーザーID・対象プロジェクト設定と常駐接続サービスの稼働（mcs setup check）を確かめてから mcs setup slack-channels を再実行するよう案内します。
- standalone の常駐ホストは、通知トークンが未登録でもホスト全体を止めず、収集と抽出を続けて登録を待ちます。この待機（connector.last_error=credentials_missing）は standalone_connector_down の警報にせず、ホストの自動再起動も要求しません。私有 JSON（data/slack-credentials.json・data/discord-credentials.json）が保存されると、待機の間隔を待たずに接続し直します。.env だけを書いた場合は従来どおり待機の後に再試行します。登録を待っていた時間はその後の接続失敗の継続時間に含めないため、登録直後の一時的な失敗ですぐに警報や再起動要求は出ません。新規入力したトークンについて、直後に保持・変更を聞き直さなくなりました。
- standalone で LINE WORKS を対話の接続先にした新規導入では、認証登録（lineworks_adapter init）の前でも常駐ホストが起動し、登録までは LINE WORKS の接続を起動せずに待ちます。登録の直後に自動でつながり、待つ間に再試行間隔が最大30分まで延びることも、連続失敗の警報が出ることもありません。登録済みの環境と、不正な認証ファイルの扱いは変わりません。
- standalone で常駐する子（LINE WORKS アダプターと各 drainer）は、10分（CONNECTOR_STABLE_S）動き続けると status の失敗回数を0に戻します。回復済みの子を理由に standalone_child_failing の警報が続いたり、ホストが再起動されたりしなくなります。
- Slack の /mcs と /mcs-summary は、許可外のユーザーや対象外のチャンネルから実行されたとき、本人だけに理由を返します。返答は Slack への応答本文で返すため、アプリが参加していない非公開チャンネルや DM でも届きます。スナップショットが未作成なら snapshot_not_ready を返します。
- 初回ログイン前の session_expired について、health_watch の警報だけを最初の鮮度期限まで保留します。収集が出す認証切れの通知（kind=session_expired）は初回ログイン前でも従来どおりすぐ送ります。health.json がない状態が期限を過ぎて一度警報を出した後は、最初の session_expired を改めて保留せず、すぐに警報を出します。
- 添付 OCR は、初回収集の前（原本台帳・health.json・OCR の状態・スナップショットがどれもない状態）には database_unavailable ではなく awaiting_initial_collection を返し、失敗として扱いません。初回収集の最中で ledger.db はあるが health.json がまだない間も、OCR の状態ファイルがないことによる警報は最初の鮮度期限まで保留します。OCR を有効にした新規導入で初回収集の後も OCR の状態が一度も記録されていない場合は、最初の観測から鮮度期限1回分だけ保留し、記録されないまま期限を過ぎると1回だけ警報を出します。ほかの理由が同時に出ている場合と、判定を記録済みの既存環境では従来どおりすぐ警報を出します。gateway の再起動のために OCR が処理を譲った場合は、状態ファイル破損の警報ではなく処理保留（attachment_ocr_processing_deferred）として扱います。
- 導入初日の日次まとめ配信、まとめ配信の朝のブリーフ（periodic_summary）、朝のブリーフ（今日の訪問・件数）で、初回取込の過去履歴を新着として数えず、臨床集計・訪問予定の候補・静かな朝の判定にも入れません。処方期限が今日の朝は、日次まとめを静かな朝として抑止しません。notify_max_age_h を設定している場合、朝のブリーフの新着件数・臨床集計・訪問予定の候補も、日次まとめの本文と同じく設定した時間より前に投稿された投稿を数えません。
- mcs setup postinstall は、Hermes 形態の macOS では services の警告（ローカルAIの常駐なしなど）を合格扱いにします。standalone では常駐ホストの未導入・停止も警告になるため、services は従来どおり正常だけを合格とします。収集の警告が時間切れ・先送りだけなら合格とし、初回収集の完了待ち（health.json 未作成や、確認が必要な理由を含まない取得未完了の状態）は期限まで失敗扱いにせず待ちます。自動では解消しない取得未完了の理由（window_stalled・mark_result_unknown・reply_failed など）がある場合は待たずに失敗とし、修正依頼にその理由コードを書きます。期限を過ぎた場合と、ほかの失敗が混ざる場合は従来どおり失敗です。
- mcs setup postinstall は、ログイン前にサービスが書いた session_expired の health.json が残っていても、まだ一度も収集に成功しておらず、収集エラーが認証区分と初回取込の積み残しだけなら初回収集の完了待ちとして扱い、修正依頼を書きません。待つのは health.json の認証区分のエラーがすべて session_expired のときだけで、account_mismatch（設定と違う MCS アカウントでのログイン）を含む場合は待たずに失敗とし、修正依頼を書きます。エラーが256件を超えて全件を確かめられないときも待ちません。判定には固定の理由コードだけを使い、患者情報は読みません。成功扱いにはならず、期限（既定10分）を過ぎれば従来どおり失敗します。
- 取得できない添付（url_not_allowed・download_too_large・download_empty）は、mcs setup postinstall で人の対応が必要な失敗として即座に要修正にせず、修正依頼（agent-repair-brief.md）も書きません。これらは失敗したその回の収集結果にだけ報告されるため、次回の収集で消えるまでは初回収集の完了待ちとして期限まで待ちます。収集の診断の「添付の取得」区分の対処文も、一時的な失敗だけを再試行し、取得できない添付は記録して再試行しないことを示す文言に変えました。
- 初回履歴の取得で一覧の並びの不一致が8回続いた場合（投稿の多いグループで並びが変わり続ける場合）、取得を停止（window_stalled）せず、保存済みの投稿を残したまま6時間後に2回の一致の確認をやり直します。人の操作なしに完了まで進み、待機中の取得処理は history/pending/window_stalled として見えます。上限に達した回の収集結果には取得未完了（history_incomplete）を1回記録しますが、6時間の待機中は収集の健康表示で取得未完了として数えません。同じ一覧を取り直しても進まない場合と本文が取り切れない場合は、従来どおり window_stalled で停止します。
- 収集の状態（mcs doctor・mcs doctor --share の共有用診断を含む）に、取得未完了のうち自動では解消せず確認が必要な理由の件数（errors.attention、固定の理由コードのみで患者情報は含みません）を追加しました。この欄がない以前の記録もそのまま読めます。編集・削除の照合（reconcile）が出す window_stalled はこの件数に数えないため、postinstall と doctor が要修正と誤って判定しません。初回履歴取得（import）の window_stalled は従来どおり数えます。
- 収集の errors に出る account_mismatch（MCS のログイン先が設定の実行アカウントと違うため収集を止めた状態）を、「その他・原因未分類」ではなく「ログイン・認証」に分類します。この区分の説明は設定と違う MCS アカウントでのログインを含み、設定した MCS アカウント（mcs_account_user_id）で手動ログインし直すよう案内します。アカウント不一致で収集を飛ばした回は health.json の unread_at を進めないため、正しいアカウントに戻った後に停止中の取りこぼし補完と初回の即時収集が働きます。
- 患者一覧の取得（discovery・初期化）の上限を、未読確認と同じ1ページ100件・最大50ページ（5000件）にそろえました。これまでの上限は1000件で、プロジェクトが1000件を超える施設では discovery が pages_exceeded で失敗し続けていました。
- install.sh の事前確認で、ほかのログインユーザーがいる Mac（専用 Chrome の自動起動が manual_required:multi_user_host で止まる）を警告し、mcs setup check も同じ警告を出します。対処はアカウントの削除ではなく、施設の管理担当者への相談として案内します。
- install.sh の事前確認の疎通確認はリダイレクトを自動では追わず、移動先が同じホストの https か、huggingface.co から Hugging Face のホスト（*.hf.co・*.huggingface.co）への移動のときだけ、その移動先をリダイレクトなしで確かめます（最大3回）。移動先への接続に失敗した場合はそのホストと再確認用の curl コマンドを、許可していない移動先の場合は確認の対象外であることを表示します。
- standalone の新規導入で固定URLを使わない選択（2）では、固定URLのケアボードは使えないこと（このMacで開く閲覧専用の画面は使えること）と、後から --with-tailscale で追加できることを案内します。--no-brew で Tailscale が未導入のときの停止メッセージと事前確認の対処文に、固定URLを使わない場合の --without-tailscale を加えました。Hermes 形態の初回導入の事前確認では、固定URLを併用するための --with-tailscale を案内します。install.sh の中で初期設定が完了した場合は、続けて基本設定を求める案内を出さず、完了済みと表示します。
- 根拠: install.sh、mcs/patients/patient_context_refresh.py、mcs/patients/patient_context_refresh_readiness.py、mcs/ops/local_chat/local_chat_closing.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_system.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/mcs_local_chat.py、mcs/views/closing_view.py、mcs/views/followup_queue.py、mcs/views/local_chat/app.js、mcs/views/local_chat/office_status.js、mcs/views/local_chat/today.js、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_notifications.py、mcs/ops/setup/account_setup.py、mcs/ops/setup/browser_setup.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/setup_wizard.py、mcs/ops/setup/setup_integration.py、mcs/ops/setup/slack_channel_setup.py、mcs/ops/setup/slack_summary_channel.py、mcs/ops/setup/postinstall_watch.py、mcs/ops/mcs_setup.py、mcs/core/mcs_config.py、mcs_standalone/__main__.py、mcs_standalone/runtime.py、adapters/slack/actions.py、mcs/ingest/health_watch.py、mcs/ingest/health_report.py、mcs/ingest/ocr_health.py、mcs/ops/mcs_ocr.py、mcs/notify/notify_digest.py、mcs/notify/notify_morning_brief.py、mcs/ingest/job_ops.py、mcs/ingest/collection_diagnostics.py、mcs/ingest/run_check.py、mcs/ingest/mcs_read_api.py、mcs/ops/diagnostics/environment_diagnostics.py

#### Qwen4の内蔵MTPとAIサーバー設定の反映、抽出優先の意味解析順を修正

- Qwen4 の plist で後続の --spec-type ngram-simple が draft-mtp を上書きしていた問題を修正しました。Qwen4 以外のモデルの plist は従来と同じ内容です。
- 毎日04:00の定期再起動（llamacpp_restart_if_idle）は、data/.llama-reload-pending（本人所有・単一リンク・他者書込み不可）があり、稼働中のモデルが更新後の定義と同じときだけ、ai.mcs.llamaserver を bootout と bootstrap で読み込み直し、成功したら記録を消します。bootout の後は、ジョブが外れるのを最大300秒待ってから bootstrap します。300秒を過ぎた場合と bootstrap に失敗した場合は記録を残して非0で終わり、次回の定期実行で読み込み直します。300秒を過ぎた場合は、AIサーバーが次回の実行まで止まったままになり得ることをログと出力に明記します。定期再起動は、確認した稼働中のモデル名を記録に書き込んでから bootout し、bootstrap の直前にも公開済みの plist のモデル名がそれと同じかを確かめます。待っている間に install.sh が別のモデルの plist に書き換えた場合は読み込まず、記録を残して非0で終わり、install.sh の再実行を案内します。AIサーバーが読み込まれていないときは、定期再起動が自分で確認したモデル名の記録があり、公開済みの plist のモデル名がそれと同じ場合だけ読み込みます。install.sh が残した記録（稼働中のモデルで確認していないもの）だけのときは読み込まず、install.sh の再実行を案内します。
- install.sh が AIサーバーの再起動を見送ったときに表示する手動コマンドは、古いジョブが外れるのを最大60秒待ってから読み込み直します。古いジョブが60秒以内に外れない場合は読み込み直しが拒否され、AIサーバーは止まったまま、記録も残ります。その場合は launchctl print gui/$(id -u)/ai.mcs.llamaserver が失敗する（ジョブが外れた）のを確かめてから、同じ launchctl bootstrap を実行するか install.sh を再実行してください。モデルが変わる場合は、定期再起動では反映しないことと、反映後に install.sh を再実行して設定の AIモデル名をそろえることを案内します。
- Qwen4 に必要な llama.cpp 1.1.1 以降を確認できない場合（版を確認できない独自ビルドを含む）の停止・事前確認の案内に、MCS_LOCAL_MODEL=qwen3.5-9b で軽量モデルを選ぶ方法を加えました。
- 常駐の意味解析ドレインは、自分のレーンの抽出が投稿を保存し、まだ選べる残りがある間、通知対象にならない意味解析（初回履歴・再処理と、到着ジョブの上に再登録された静かな行）を後回しにし、抽出を先に進めます。導入初日に限らず、既存環境の再抽出のバックログでも同じです。新着として通知する投稿の意味解析と品質確認は待たせません。抽出が何も保存しなかった回は後回しにしません。抽出が続いていても各レーンで2時間に1回は従来の順序で処理します。この2時間は従来の順序の回で意味解析のジョブを実際に処理したときから数え直し、その回が品質確認（QC）だけだった、または処理するジョブが無かった場合は、次の回も従来の順序のままにします。このため、長い初回導入や再抽出の間も意味解析は止まらず、semantic_backlog_stalled（意味チェックの6時間以上の停止）の誤った警報は出ません。抽出が尽きると従来の順序に戻ります。
- 処理の空きを待つ間に install.sh が別のモデルの定義を公開した場合は、稼働中のサーバーを取り外さず、今の定義のまま再起動します。新しいモデルの読み込みは install.sh の再実行に任せます。
- 根拠: deployment/install/runtime.sh、deployment/launchagents/ai.mcs.llamaserver.plist、deployment/scripts/llamacpp_restart_if_idle.sh、install.sh、mcs/extract/llm/extract_llm.py、mcs/extract/llm/extract_llm_resident.py、mcs/semantic/semantic_drain.py、mcs/semantic/semantic_due_selection.py

#### 同じ日の訪問予定を一つの印にまとめて表示

- 施設ボードとチャットで部屋の情報を再利用し、閲覧範囲や所属の判定を保ったまま重複する読み取りを減らしました。
- 根拠: mcs/views/patient_board.py、mcs/views/facility_board.py、mcs/views/local_chat_view.py

#### 日付をまたぐ訪問の終了時刻を月間予定に表示

- 月間予定のCSVの列数は変わりません。
- 根拠: mcs/homecare/core/homecare_monthly.py、mcs/views/local_chat/monthly_outputs.js、tests/homecare/test_homecare_monthly.py

#### 訪問保存前に同日の予定と患者の閲覧範囲を再確認

- 患者の閲覧範囲が変わった場合は範囲外の登録・変更・再送を拒否します。
- 会議と重なるときは確認画面と保存結果に警告します。他の患者名や会議名は表示しません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_schedule.py、mcs/homecare/core/homecare_write_requests.py、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/schedule.js、tests/homecare/test_homecare_availability.py、tests/homecare/test_homecare_route_registry.py、tests/homecare/test_homecare_suggestions.py

#### 要約の修復待ちに処理状況から過去の合格結果が消える問題を修正

- 事実の監査に合格し、事実から再生成した内容が保存済みの投影と一致する場合に限り、旧世代の合格結果を集計します。
- 根拠: mcs/semantic/semantic_send_gate.py、tests/semantic/test_canonical_repair_coverage.py

#### ケアボードで古い読込みを取り消し、同じ重い要求を積み上げないようにします

- 取り消すのは、患者一覧、直接リンクで開く患者の確認、患者コンテキスト、患者見出しの件数、投稿タイムライン、記録パネル（MCS登録データを含む）、検索の最初の結果、右側の「いまの状況」の読込みです。新しい読込みが前のものを置き換えたときだけ取り消し、取り消しはエラーとして表示しません。
- ナビの「今日」の件数は、今日の画面が読んだ確認項目の応答に含まれる範囲全体の件数から表示します。種類で絞り込んでいても件数は範囲全体です。今日以外の画面と、保存の後は、これまでどおりナビが自分で件数を読みます。読めなかった件数は表示しません。
- 閲覧範囲、既読化、承認条件、通知、記録の保存には変更はありません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/today.js、mcs/views/local_chat/panels.js、tests/views/local_chat_dom_checks.js

#### 統計・設定・システムの状態・添付の画面で、未取得と0件を見分けやすくし、元の一覧へ移れるようにします

- 期間の推移で、期間の一部だけを含む最初と最後の区分に「（12/15〜12/19のみ）」の形で日付を添えます。台帳の訪問などの取得範囲を持たない項目は、週・月・四半期でも記録のない区分を表示しなくなります。
- 期間比較の「職員別の負荷（期間内）」で数える対象のない欄は「対象なし」と示します。
- 期間比較・月報・CSVの分類選択は、選ぶだけでは移動せず、横の「移動」ボタンで移動します。
- 統計の職員の負荷は、職員ごとの週の目安と比べた「目安超」で示し、週40件の確認は対象の種類の訪問だけを数えた件数として表の下に分けて示します。
- システムの状態では、運用構成の検証エラーを見出しと表の先頭に出します。どの項目かは配信元のMacの構成チェックで確認します。クラウドLLMの利用状態は日本語で示します。
- MCSの統計の「通知の構成要素」「観測済み・投稿者ID不明」を、「通知を分けて送った部分（合計）」「観測済み・投稿者を特定できない投稿」に言い換えました。
- 事業所の設定から、設定のキーや選択肢の内部名、「常駐必須」の表示を除き、日本語の説明に置き換えました。
- 添付の「原本を開く」は新しいタブで開くことを示し、取得失敗・未取得・保持期間切れの添付にもMCSで原本を確かめるリンクを出します（グループ部屋は除く）。添付の詳細の表記は「文字記録」にそろえました。
- 関係機関の検索欄の案内に、照合に使っている所在地を加えました。
- 通知・既読化・承認条件・取得範囲・モデルの既定値に変更はありません。
- 根拠: mcs/views/local_chat/statistics.js、mcs/views/local_chat/office_status.js、mcs/views/local_chat/settings.js、mcs/views/local_chat/organizations.js、mcs/views/local_chat/app.js、mcs/views/office_report.py、mcs/views/office_report_homecare.py、mcs/views/local_chat_view.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_stats.py、tests/views/local_chat_dom_checks.js、tests/views/test_office_report.py、tests/views/test_local_chat_ops.py、tests/views/test_local_chat.py、tests/homecare/test_homecare_stats.py

#### 新着の一括確認を高速化し、対応付けと巡回で所要時間の目安を表示

- 新着の確認記録を送れる大きさに合わせて、対象を最大100件ずつに分けます。残りの投稿は別に確認してください。記録の送信上限と人による確認の条件は変わりません。
- 別の部屋の投稿が混ざった場合や全文を取得できない場合は、一括確認を止めます。緊急・依頼・シグナルはこれまでどおり個別に確認します。
- 処理中は進行状況と経過時間を表示します。巡回で確認を記録したときは処理結果を照会し、反映を確認できてから確認済みと表示します。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat_view.py、mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_rounds.py、tests/views/test_round_batch_preparation.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 自動登録を保留した患者も、同じカルテの2室をまとめて確認

- 確認中に部屋の組み合わせや氏名が変わると、その候補の保存を止めます。最新の候補を読み直してください。
- 氏名が未取得のときは患者の登録を保留します。どちらかの部屋で氏名を確認できたら、同じカルテの患者を1人だけ登録します。
- 根拠: mcs/homecare/core/homecare_mcs_import.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/relationships.js、tests/homecare/test_mcs_patient_import.py

#### 両室の訪問候補と対応付けの履歴を閲覧範囲に合わせる

- 候補に元の部屋と投稿のIDを残し、閲覧範囲外の候補は一覧から除きます。職員が対応付けを解除した後は、その部屋から作った候補を採用できません。
- カルテIDがない場合や、同じカルテの部屋や氏名を特定できない場合も、「患者一覧」に自動登録の保留件数を表示します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/core/patient_channels.py

#### 同じ患者のMCSの投稿を1つのタイムラインに集約

- 患者コンテキスト、訪問時の確認、本文と添付の検索、依頼一覧も両方の部屋を対象にします。片方だけを閲覧できる場合は、その部屋の情報のみ表示します。
- 返信、添付、依頼ごとに元の投稿と部屋を保持します。MCSからの取得範囲、通知、既読操作、承認条件は変わりません。
- 根拠: mcs/views/local_chat_view.py、mcs/views/patient_channel_view.py、mcs/views/patient_directory.py

#### チャットの変化パネルに「指定日時以降」を加え、台帳なしでも期間の変化を表示

- 「指定日時以降」は日本時間で入れた日時から数える。日時が空のとき、まだ来ていない日時のとき、1970年より前の日時のときは読み込まず、理由を表示する。まだ来ていない日時かどうかは押した時点の時刻で確かめる。
- 変化が複数のページに分かれるときは「変化 全Nページ中 Mページ目」と表示する。応答に総件数は無いため、件数は1ページのときだけ出す。
- 台帳を使わない環境の既定の期間は直近7日。期間の変化は部屋の panel を読み、訪問の記録（hc/sheet-brief）は読まない。
- 「訪問メモを開く」は訪問IDと日付を渡し、「訪問・業務」をその日に絞って開く。訪問は訪問IDだけで特定し、その日の記録に見つからないときはほかの行を開かずにその旨を表示する。
- どのタブから選んだかを訪問ごとに持つ。「自分の担当」から選んだ訪問は、進むときに担当が流れを始めた操作者のままかを確かめ、変わっていれば理由を示して流れを終える。「本日の訪問」「施設の巡回」から選んだ訪問は、担当が変わっても続く。
- カードの中の返信の保存も、部屋・投稿・返信先などの参照だけを保存し、本文や患者名は保存しない。
- 比較のカードの要約は8行まで表示し、それより多いときは残りの件数を示す。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/mcs.css

#### チャットの列を開く・閉じる・動かす操作のあとのフォーカスと入口を整え、比較と詳細の行き来をつなぐ

- リンクで開き直すと、リンクに含まれない列は状態ごと閉じ、その患者の「あとで確認」の一時保存も消える。閲覧範囲の外のために閉じた列は「閲覧範囲の外のため、N件の列を閉じました（MCS ID …）。」と知らせる。患者一覧を閉じると、開いた列の見出しへフォーカスが戻る。リンクで開いた列や、リンクで指定した患者のうち、上限（20人）を超えて開かなかった列の状態も残さず、その一時保存も消える。
- 列を閉じた後のフォーカスは、閉じた列を選んでいたときは隣の列の見出しへ、選んでいなかったときは選択中の列の見出しへ移る。続きの読み込みを待つ間に、押したボタンからほかの場所（同じ列の見出しを含む）へ移っていたときと、読み込みを取り消したときはフォーカスを動かさない。
- 投稿の詳細は、表示している投稿の部屋で患者の列と結び付ける。比較から開いた原文の詳細も、その患者の列を閉じると閉じる。開き元の「保存」がある列を閉じても閉じない。
- 比較への戻りは、利用者が詳細を閉じたとき（閉じるボタンか Esc）だけ起こる。比較していた2件のどちらかが保存から外れていれば、比較には戻らない。
- 詳細の「あとで確認」は列のカードと同じ部品で、部屋・投稿・返信先などの参照だけを保存する。本文や患者名は保存しない。返信は返信先の投稿と同じ単位で保存する。
- 「指定日時以降」の日時欄からブラウザの選択の上限を外した。まだ来ていない日時かどうかは、これまでどおり押した時点の時刻で確かめる。「1970年より前」の境界を日本時間の1970年1月1日0時に合わせた。
- 固定した列はリンクで開き直したときも「すべての患者」の列の直後に並ぶ。列のつまみにフォーカスがあるときの Alt+矢印キーでは列を動かさない。
- 携帯の幅で隠れていた列は、隠れている間は読み位置を動かさず、表示したときに1回だけ元の位置へ戻す。ほかの画面から戻ったときの列の再描画は1列につき1回にした。
- 列の見出しのボタンは PC では吹き出しの説明とポップアップの属性を付けず、携帯の幅でだけ切替シートを開くボタンとして読み上げる。
- 「要約 処理待ち」などの要約の状態の表示を、カードと比較で同じ関数にまとめた。
- 文言: 返信先が取れていないときは「返信先の投稿は未取得です。」と出す。本文未取得のカードには「収集が進んだあと、「更新」で本文を読み直せます。」を添える。古いサーバーで返信の読込みが打ち切られたときは、患者一覧またはこの患者の画面を開くボタンを添える。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/index.html

#### チャット画面の読込み・表示・訪問の流れの不具合をまとめて直します

- 新しい内容の公開後に「さらに過去の投稿を表示」「以前の返信を表示」が使えなくなった列は、読み込んだ投稿を残し、「更新」で読み直すよう表示します。「更新」を押すと最初のページから読み直し、読んでいた投稿を探します。自動では読み直しません。
- 列を閉じると、その患者の投稿の詳細と切替シートを閉じます。範囲や操作者を変えたときも閉じます。別の列から開いた詳細は閉じません。
- 読込みに失敗した列は、表示密度・絞込み・画面の往復の後も、失敗の表示と「もう一度読み込む」を残します。
- 読み込める500件の上限は返信も含めて数えます。上限に達した列では「以前の返信を表示」を出さず、上限で切り捨てた返信の続きの位置は進めません。
- 原文重視から標準・コンパクトに戻すと、原文重視で自動的に開いた原文を閉じます。自分で開いた原文は開いたままです。
- 上端（80px以内）で読んでいるときに「更新」で新着が届くと、列の先頭に新着を表示します。上端でなければ従来どおり読んでいた投稿の位置を保ち、上の帯で件数を示します。
- 変化別の表示で、同じ部屋の同じ内容の再報告を捨てず「同じ内容の報告 ほかN件」から1件ずつ開けます。
- 患者の列が20人開いているときに訪問の流れが次の患者を開けない場合は、理由と「選び直す」を今の列に出して流れを終えます。
- 施設で共有する部屋の列では、訪問の流れの帯に「○○さんの訪問」、候補の行に「施設で共有する部屋」と表示します。列の見出しは部屋の名前のままです。
- 「あとで確認」を開くボタンに文字と件数（保存 N）を表示します。
- 前回の訪問からの変化のパネルは高さに上限を設け、パネルの中でスクロールします。スマホでは列の見出しの氏名を1行目に広く表示します。
- 通知、既読化、承認条件、書込みの有無、取得範囲に変更はありません。訪問の流れは今までどおり何も書き込みません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### チャットで同じ患者の2つの部屋が別の列や別のまとまりに分かれる問題などを修正

- アドレスに同じ患者の2つの部屋が残っていたときも、読み込んだ時点で1つの列にまとめる。
- 患者別の表示に、同じ名前の患者を見分けるMCS IDと所属、絞込み中の件数と続きの読み方を出す。
- 「あとで確認」の比較は、一覧や比較を開いたときに読み直した投稿の部屋のまとまりで同じ患者かを決める。保存した後や読み直す間に連携が分かれた2件、施設の共有部屋、台帳で施設の共有部屋として連携した部屋を含む患者、患者を確かめられない部屋、台帳の連携を読めなかったときは比較しない。
- カードの中の返信と「前回の訪問からの変化」の読込みも同時3件までに収め、表示されていない列では表示されるまで読み込まない。
- 列のキーと読む部屋は、チャットの応答の project_ids と各投稿の unit_id で決める。同じ患者の2つの列がどちらも未読の非表示列の間は、「開いている患者」に2件並ぶことがある（どちらかを読み込むと1件にまとまる）。
- column_state が no_access の列は開いたまま理由を示し、unknown_room の列は閉じる。
- 再読込みで読んでいた返信が最初のページに無いときは、親の投稿のページをたどらずに復元できないと表示する。
- 期間を選んだ「前回の訪問からの変化」で共有部屋かどうかは応答の unit_kind で判定する。
- 投稿1件の読み直し（evidence）の応答に、その時点の部屋のまとまりの先頭の部屋（unit_id）、まとまりの全部屋（unit_project_ids）と種類（unit_kind）を加える。比較は2件それぞれの読み直しが相手の部屋を同じまとまりに含むときだけ通す。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat_view.py

#### チャットの絞込み「要確認」が該当する投稿を数えるようにします

- サーバーが返す要確認の理由（対象未確認・急ぎの確認依頼）をそのまま使い、画面で新しい判定はしません。
- 患者別のまとめの「緊急・要確認」の件数、通知、既読化、承認条件に変更はありません。
- 根拠: mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### 「チャット」タブ: 範囲内の全患者の投稿を新しい順に並べる画面を追加

- 新しい読取りルート api/chats は、患者タイムラインと同じ投稿処理（要約・緊急度・スタンプ・添付の状態）を患者横断で適用し、キーセットカーソルで過去へページングします。閲覧専用ワークスペースでも使え、スコープ（全体・担当・施設・ユニット）と起動時の閲覧許可の両方で常に絞られます。
- スコープ（全体・担当・施設・ユニット）や操作者を切り替えると、新しい範囲に入らない患者の列は閉じられ、読込み済みの列は新しい範囲の内容で読み直されます。読んだ位置・開いた原文・確認の印・閉じた列の閲覧状態・「あとで確認」の保存もこのとき消えます。切替前の範囲や操作者の投稿が残り続けることはありません。
- チャット画面の閲覧も患者ごとのアクセス記録に残ります（表示された投稿の患者が記録対象です）。
- 返信スレッドの詳細・スタンプ送信・依頼作成は列の各投稿からそのまま使え、スタンプ送信の確認には患者名が表示されます。
- 開いている列はアドレスのハッシュ（cols）に書いた順のまま残るため、再読込や共有で同じ並びに戻ります。1人の患者を指すリンクで開くと、その患者の列が選択された状態で開きます。開けない患者（範囲外や不正な番号）の列は閉じて「すべての患者」の列に戻し、どの列を閉じたかを「すべての患者」の列に示します。患者名は投稿データから解決するため、一覧の読込みが済んでいない直リンクでも名前が表示されます。
- 列は「すべての患者」の列の右に開いた順に並びます。開いている患者をもう一度押すとその列に移動し、読み直さずにその列の見出しへフォーカスを移します。閉じる操作は列の見出しの×だけです。列を閉じると、その列の閲覧状態とその患者の「あとで確認」の一時保存は消え、走っている取得と「前回の訪問からの変化」の読込みも止まります。選択中の列を閉じたときは右の列、なければ左の列、なければ「すべての患者」の列が選ばれ、その見出しへフォーカスが移ります。左の患者一覧では、選択中の列の患者に「表示中」、ほかに開いている列の患者に「開いている」の印が付きます。列の見出しには患者名の下にMCS IDと事業所・施設名が並び、同じ名前の患者を見分けられます。患者の部屋の組み合わせが変わった場合（部屋の連携や分離）、その列は以前の部屋の投稿を捨てて読み直します。同じ患者の複数の部屋から開いても列は重複しません。見出しの「タイムライン」から患者ごとの画面へ進めます。
- 列の閲覧状態（読んだ位置・開いた原文・読込み済みのページ）は画面を移っても端末のメモリに保たれるため、患者タイムラインから戻ると同じ位置で再開できます。読んだ位置は画素ではなく投稿（列の上端に見えていた投稿と上端からの距離）で覚え、列を描き直しても同じ投稿が同じ位置に戻ります。デッキの横方向の位置も戻ります。ブラウザの永続保存には記録しません。
- 列の読込みは画面に見えてから（PCでは画面のすぐ外に近づいた時点から）始まり、同時に走る取得は3件までに抑えられます。待っている取得は、選択中の列、画面に見えている列、画面のすぐ外の列の順に始まり、列を選び直すとその列が先頭に繰り上がります。列を閉じると走っている取得は中断され、閉じた後や読み直しで置き換わった後に届いた古い応答は表示しません（中断の仕組みがないブラウザでも同じです）。読込み中に範囲や操作者を切り替えた場合も、切替前の範囲の応答は表示せず、新しい範囲で読み直します。モバイルでは選択中の列だけを取得し、ほかの列は枠だけを復元します。表示から外れた列の待ち中の取得は取り消され、再び表示したときに読み込みます。画面の表示を判定できないPCのブラウザでは、開いている列を順に読み込みます。「更新」では表示中の列だけを読み直し、表示していない列は印だけを付けて、表示したときに読み直します。1つの列の取得に失敗しても、ほかの列の読込みは続き、失敗した列は再試行できます。
- 古い投稿に付いた新しい返信は、親の投稿が一覧に並ぶ古さでなくても、返信の日時で一覧に載ります。返信のカードには返信先の投稿者と書き出しが添えられ、詳細を開くとその返信へ直接移動します。返信先が削除された投稿の場合は「削除された投稿への返信」と示し、以前の本文は表示しません。最初に並ぶ返信は新しいものから一定数までで、続きがあるときは列の下の「以前の返信を表示」で読み込めます。読み込んだ返信は投稿の日時の位置に加わり、同じ投稿が二重に並ぶことはなく、読んでいた投稿の位置も保たれます。過去の投稿の続きと返信の続きは別々に読み込まれ、片方を読み込んでももう片方の位置は変わりません。続きの読込みに対応していないサーバーでは、並びきらない古い返信がある旨だけを列に表示します。
- 「すべての患者」の列は、投稿順・患者別・変化別の3通りで整理できます。患者別は患者ごとに最終更新と件数（「投稿4・返信3」のように投稿と返信を分けて）を示し、依頼・薬・状態などの要点を最初の3項目まで並べます。残りは「ほかN件の要点を表示」で開け、隠れている中に依頼や「原文で確かめる」項目があればその件数をボタンに示します。緊急・要確認の投稿の件数も示します。同じ文の要点が複数の投稿にある場合は1行にまとめつつ、各投稿の日時・投稿者・部屋を残し、それぞれの投稿を開けます。施設の共有部屋と、患者を確認できない部屋はそれぞれ別の行になり、その旨を示します。先頭には集計した読込み済みの範囲（投稿と返信の件数）を常に示します。関連投稿の展開や患者チャットへの移動ができます。投稿順・患者別・変化別は、それぞれ切り替える前に読んでいた位置に戻ります。変化別は依頼・薬・状態・測定・予定などの種類ごとに患者名つきで並べます。いずれも読込み済みの範囲で整理し、要約を確認できない投稿はその旨を示します。患者別の並びは、新しい投稿が届いても帯を押すまで変えず、その間は「並びは更新前のままです」と示します。
- 患者の列と患者別の集約は、部屋ではなく患者（カルテ）で統合されます。医療者側・患者側の2部屋を持つ患者は、投稿がどちらの部屋にあっても1つの列・1つの集約にまとまり、患者一覧の読込みが遅れた場合も後から正しい単位にそろえ直されます。同じ名前の別患者や施設の共有部屋は、患者の列に紛れ込みません。
- 各列の「絞込み」から、読込み済みの投稿を検索語なしで絞り込めます。1段目は「すべて・依頼・薬剤・返信・その他」で、「その他」から症状・状態、測定、予定、添付、自分宛て（取得に使っている MCS アカウント宛ての @メンション）、自事業所発、自事業所宛て、要確認、未分類、どれにも当たらない投稿を選べます。条件は複数選べ、いずれかに当たる投稿を表示し、各条件に読込み済みの件数を出します。各条件は「当たる・当たらない・判定できない」の3通りで判定し、判定できない投稿は解析待ち・本文未取得などの理由別に件数を示して、求めに応じて表示します。削除された投稿は対象外として件数だけ示します。読込み済みの投稿のどれにも判定材料がない条件は、理由を添えて選べなくします。適用中の条件は列の見出しに出し、「解除」の1操作で外すと絞込み前の位置へ戻ります。当たる投稿がないときは「この範囲で一致なし」と出します。変化別の表示は各分類20件を超える分を「ほかN件を表示」で開けます。「どれにも当たらない」は、ほかのすべての条件で「当たらない」と判定できた投稿だけで、判定できない条件が残る投稿は「判定できない」に数えます。本文が未取得の投稿は、添付の有無も判定できないものとして扱います。投稿領域の中の切り替え（判定できない投稿の表示、要点や関連投稿の展開、変化別の続き）を押した後も、フォーカスは同じボタンに残ります。
- 投稿カードの表示密度を「標準・コンパクト・原文重視」の3段階で切り替えられます。「すべての患者」の列の見出しで全体の密度を選び、患者の列の見出しではその列だけ別の密度にできます（「全体と同じ」で全体の設定に戻ります）。密度を変えても読んでいた投稿の位置は保たれ、スタンプ・依頼・外部への連絡などは何も送られません。標準では要約の「依頼」が見出しの直下に独立して示され、要点・原文・状態の順に読めます。コンパクトでは状態・確認・操作を1つの折りたたみにまとめて一覧を詰め、原文重視では各投稿の原文を最初から開きます。緊急性・本文や返信の未取得・不確実さなど判断に関わる警告と、投稿の変更・削除を観測した表示は、どの密度でも折りたたみません。80字以内かつ2行以内の短い投稿は、どの密度でも原文を最初から示し、原文を言い換えただけの要約は重ねて表示しません。依頼・条件つきの依頼・緊急・伝聞やご家族についての記述・原文で確かめる項目は、短い投稿でも残します。同じ投稿者の連続した投稿は、同じ部屋・同じスレッド（同じ投稿への返信どうし、または返信でない投稿どうし）の中だけで詰めて表示し、投稿者はサーバーが渡す投稿者の識別子で判定します（識別子のない古いサーバーでは表示名で判定します）。保存済みの返信がある投稿では「返信N件をここで開く」でカードの中に返信を開けます。開いた返信は列の再描画や密度の変更でも閉じず、読み直しもしません。
- 患者の列には「前回の訪問からの変化」を開けます。患者台帳の訪問記録を基準に、新しい報告・あとから届いた記録・編集・削除などを示し、各項目から根拠の投稿を詳細で開けます。期間は「前回の訪問から・本日・直近24時間・直近7日」から選べ、パネルの先頭に起点（前回の訪問の日時、訪問がまだない場合は「訪問の記録がないため直近7日」、期間を選んだ場合はその開始日時）と、変化を取得側の時刻（初めて取得した時刻・編集を観測した時刻）で判定していることを示します。変化が多い場合は8件ずつのページで読み進められ、続きのページは最初のページと同じ公開内容・同じ起点のときだけ表示します（食い違う場合は読み直しを案内します）。部屋の対応付けが保留中の場合はその旨を示し、根拠の投稿を特定できない項目は件数とともに元の部屋の投稿から確かめるよう案内します。施設の共有部屋では、ほかの入居者の投稿が含まれる旨を示し、その患者の変化の件数としては数えません。台帳と対応付いていない部屋では訪問を起点にした変化は表示せず、期間を選んだ場合だけ表示します。開いている間は、「更新」や範囲・操作者の切替のたびに読み直し、切替前の内容は表示しません。
- チャット画面の「更新」はページの再読込みではなく、その場で各列を読み直します。列の並び・読んだ位置・開いた原文が保たれ、新しい内容は「新しい投稿・返信・あとから届いた記録・投稿日時が不明な記録・編集・削除・要約の更新」の種類ごとの件数が列の上の帯に示されます。要約だけが作り直された投稿や投稿日時が不明な記録は、新しい投稿として数えません。以前の最新の投稿（または最新の返信）が新しい最初のページに見当たらず、さらに続きがある場合は、1ページに収まらない量が届いたため件数を断定せず「更新あり（件数は確認できません）」と示し、その列は最初のページから読み直して読んでいた投稿を探します（読込み済みの範囲に抜けを作りません）。帯を押すと、新しい投稿なら列の先頭へ、編集・削除・遅れて届いた記録などだけなら最初に変わった投稿へ移動します。新しい公開内容に切り替わる更新では、以前の続きの位置は使えないため各列を最初のページから読み直し、読んでいた投稿を最大3ページ先まで探して元の位置に戻します。見つからない場合は「元の位置を復元できません。最新の投稿から表示しています。」と示して最新の投稿を表示し、探している途中で自分でスクロールした場合は探すのをやめます。閉じた列の閲覧状態もこのとき消えます。「あとで確認」の一時保存は残り、次に開いたときに確かめ直します。同じ投稿は、帯を押すまでに何度変わっても1件として数えます（削除を最優先し、新しく届いた投稿に後から起きた編集や要約の更新は新着として数えます）。初めて要約された投稿は「要約の更新」に、本文があとから取得できた投稿は「編集」に数えません。
- チャットの列から投稿の詳細・返信を開けるようになりました。これまでは患者を選んでいない画面では詳細が開かず、返信カードや要点からの移動ができませんでした。
- ナビゲーションはチャットを先頭に、今日の確認・患者・訪問・施設・事業所の順に並びます。連絡・タスクのアイコンはタスク形に変わり、吹き出し形はチャットが使います。
- 存在しない画面指定を開いた場合の移動先もチャットです。患者一覧の並び順は、統合一覧では名前順、MCSの一覧とチャットでは最新の投稿順が既定で、自分で選んだ並び順（確認項目の多い順）は画面を移っても保たれます。
- モバイルでは横方向の移動はなく、列の見出しを押すと切替シートが開きます。シートは「すべて」「開いている患者」「患者検索」に分かれ、検索は患者一覧と同じ読取りで氏名・MCS IDから探します。各行にはMCS IDと事業所・施設名が並びます。選ぶとその患者の列が開いて見出しへフォーカスが移り、閉じる・Escで閉じると元のボタンへフォーカスが戻ります。表示していない列は操作の対象になりません。開いている列の構成は画面幅が変わっても保たれます。
- 投稿を「あとで確認」に一時保存できます。各カードのトグルで保存し、列の見出しの「保存」から一覧を開きます。保存するのは投稿を指し示す情報（部屋・投稿・返信先・読んだ時点の公開内容・変更の観測時刻）だけで、本文や患者名は保存しません。一覧や比較を開くたびに投稿を読み直して確かめ、保存した後に変更された投稿・削除された投稿・閲覧範囲の外の投稿・読み取れなかった投稿は理由を示して使えない状態で表示します（変更された投稿は開いて確かめられます）。一覧では患者・時刻・投稿者と要点が並び、詳細を開く・比較に選ぶ・外す・すべて外すができます。比較できるのは同じ患者の個人のチャット（2部屋を持つ患者はそのどちらか）にある2件だけで、別の患者・同じ名前の別人・施設の共有部屋・関係を確認できない部屋の投稿は選んでも比較できず、その理由を示します。比較では2件を左右に並べ、各カードに元の部屋・投稿者・日時・原文・要点と、原文を開く・元の部屋の列を開く操作を付けます。比較を開いたときに一方が使えなくなっていれば、使える側だけを理由とともに表示します。閉じると一覧を開いたボタンへフォーカスが戻ります。一時保存はこのタブのメモリだけに残り、タブを閉じたとき、範囲・操作者を切り替えたとき、その患者の列を閉じたときに消えます。新しい公開内容への更新では消えません。患者情報を外部へ送ることはありません。
- 確認の位置を列ごとに印せます。カードの「ここまで確認」を押すと、その投稿まで確認した印として帯が付き、電話や来客で中断しても確認の再開位置が分かります。印は別のカードで付け替えられ、同じカードで解除できます。画面を移っても保たれますが、ページを読み直したときと、範囲や操作者を切り替えたときに消えます。この画面は患者情報をブラウザの保存領域に残さない方針のため、印や保存はこのセッションのメモリだけに置かれます。
- PCでは列の幅を変えられます。列の右端のつまみをドラッグするか、つまみに焦点を当てて←→キーを押すと、280から640ピクセルの間で幅が変わります。幅は列ごとに保たれ、画面を移っても同じ幅で開きます。モバイルでは出しません。
- PCでは患者の列の見出しの下に「固定・左へ・右へ・最大化」が並びます。固定した列は「すべての患者」のすぐ右にまとまり、固定した列どうしの中でだけ動きます。ほかの列がその前に入ることはありません。列はボタンのほか、列の中で Alt+←/→ を押すか、見出しをドラッグしても動かせ、どれも同じ並べ替えを使います（入力欄の中のキーは奪いません）。並べ替えや最大化では投稿を読み直さず、各列の読んだ位置も変わりません。最大化すると選んだ列だけを画面の幅いっぱいに表示し、「元の表示に戻す」か Esc で元の並び・横位置に戻ります。詳細を開いているときの Esc は先に詳細を閉じます。最大化中に別の患者を選ぶと、最大化を解いてからその患者の列へ移ります。「すべての患者」の列は「たたむ」で見出しだけにでき、たたんでいる間は読込みません。最後の患者の列を閉じると元に戻ります。左の患者一覧の上に「開いている患者」が並び、画面の外にある列へも1回で移れます。アドレスに残るのは列の並び（cols）だけで、幅・最大化・固定の状態や患者名は入りません。新着や絞込みで列の並びや幅が変わることはありません。モバイルではこれらの操作は出さず、たたんだ「すべての患者」も広げて表示します。
- ケアボードの台帳を使う環境では、「すべての患者」の列の「訪問の順に開く」から、今日の予定をもとにチャットを開けます。候補は「本日の訪問」「自分の担当」（操作者の担当の訪問）「施設の巡回」（巡回順、施設・ユニットごと）の3通りで、選んだ患者だけを選んだ順に1人ずつ開きます。MCSの部屋と未連携・連携保留・閲覧範囲外の患者と中止の訪問は、理由を添えて一覧に残し、選べなくします。開いた患者の列には「訪問 1/3」と訪問の日付・時刻（時刻のない訪問は日付だけ。訪問の一覧と同じ書き方で、内部の訪問番号は出しません）、「訪問メモを開く」（その患者の「訪問・業務」を開き、チャットへ戻ると同じ段とボタンに戻ります）「事業所内に連絡」「タスクを作る」「訪問の予定へ」と、次の患者の氏名と患者IDを示す「次の患者へ」が出ます。同じ患者を1日に2回訪問する場合も列は1つで、日付・時刻は訪問ごとに保ちます。候補を作るときと各患者へ進むときに範囲と予定を確かめ直し、範囲や操作者が変わったときや、選んだ訪問が中止・削除・別の患者に変わったときや、MCSの部屋との連携が外れたときは流れを終えます。「次の患者へ」を押した後、予定の読込み中にチャット画面から離れたり、押したボタンが画面から消えたりしたときは、チャットへ連れ戻さずに流れを止めます。終えた理由はいま見ている列に出し、「選び直す」に焦点を移します。流れの途中の患者の列を閉じたときも流れを終えます。開く・進むだけでは訪問・確認・担当の記録は付かず、何も書き込みません。訪問の予定・施設の巡回・施設の入居者の一覧には「チャットを開く」が加わり、連携していない患者ではその理由を示します。押した後の連携の確認中に別の画面へ移ったときは、チャットへ移りません。
- 患者を指定してチャット画面を開いたとき（予定の「チャットを開く」やリンク）、その患者の列がまだなければ開いて選択します。範囲外になって閉じた列は、アドレスの cols からも外れます。
- 一つの列で読込みが走っている間は、「さらに過去の投稿を表示」と「以前の返信を表示」を押せなくし、読み込んでいる方に「読込中…」と示します。チャット以外の画面にいる間に範囲や操作者が変わっても、「前回の訪問からの変化」は読み直さず、チャット画面に戻ったときに読み直します。ほかの画面から戻ったときも新着の帯は残ります。患者一覧を読み込む前に開いた列を閉じたときも、その列が読んだ部屋の一時保存は消えます。一時保存の一覧で「外す」「すべて外す」を押すと、フォーカスは次の行か「閉じる」に移ります。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat_view.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/facility_residents.js、docs/guides/LOCAL_CHAT.md

#### チャット画面の読取り: 返信の続きを取得でき、返信だけに現れた患者も閲覧記録に残す

- api/chats の閲覧記録は、親の投稿（items）と返信（replies）の両方の部屋を対象にします。
- api/chats の応答に replies_next_cursor を加えました。返信が30件を超えるとき、続きの位置を示します（続きがなければ null）。要求に replies_cursor を付けると、返信だけの続きを返します。そのとき items は空、next_cursor は null で、親の投稿は返しません。
- replies_cursor は最初の応答と同じ範囲・部屋の組合せ・スナップショット世代に結び付いています。範囲や世代が変わったカーソル、親の投稿用のカーソルは cursor_scope_or_generation_changed で拒否します。cursor との同時指定、空の値、chats 以外の画面での指定は bad_arguments です。
- 返信の引用（reply_card）は親の投稿の状態（body_state）を返します。親が削除済みのときは状態だけを示し、保持している本文の書き出しは返しません（snippet は null）。親を一度も取得していないときは引用がなく（null）、parent_available が false になるため、削除済みと未取得を見分けられます。
- 患者の列（api/chats?project=）は、閲覧範囲が絞られているときも患者の詳細と同じ条件で、保留中や台帳の記録と食い違う相手の部屋を外します。これまでは部屋番号を文字列のまま照合していたため、範囲を絞ると食い違いの確認が働きませんでした。
- チャットの投稿の行（api/chats と患者のタイムライン）に mention_own_station を加えました。自事業所のステーションへのメンションを確認できたときは true、メンションを確認したが自事業所宛てでなければ false、メンションが未取得・読み取れない、または自事業所を特定できないときは null です。null を「宛てていない」とは扱いません。削除済みの投稿は null です。@自分宛て（flags.mention_self）と要確認（urgency.review）は従来どおり行に含まれます。
- チャットの投稿の行に sender_key を加えました。同じ投稿者の投稿で同じ値になる16文字の不透明な識別子で、連続投稿をまとめる判定に使えます。職員IDや氏名そのものではなく、画面のサーバーを起動し直すと値が変わります。投稿者が不明な投稿は null で、null どうしを同じ投稿者とは扱いません。
- 多くの患者にまたがるチャットの読取りを軽くしました。投稿ごとの詳細（投稿者・返信・編集の観測・スタンプ・添付）と返信数・添付の集計を、部屋ごとではなくページ全体で1回ずつ読みます。合成データ（50件の投稿を50室に1件ずつ、添付なし）の実測で、api/chats 1回のSQL文は2,008（変更前の版）から437に減り、同じ50件を1室に置いた場合と同じになりました。返す内容は1件ずつの読取りと同じです。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat_view.py、mcs/views/mcs_view.py、mcs/views/patient_context_view.py

#### メッセージとタスクを一覧で見比べ、選んだ1件を操作する

- 一覧の読み込みと絞り込み、前後への移動をメッセージとタスクで共通にしました。操作欄は選択中の1件だけ作ります。返信と経過メモの下書きは開いている画面のメモリ内で、職員と対象ごとに分けます。
- 期限超過と本日締切を選ぶと未完了に切り替わります。条件外の通知先を開いた場合や指定の記録を取得できない場合は、その旨を表示します。
- 本文の編集中は絞り込みを保留します。保存中に絞り込みを変えても、古い一覧が手順の変更を取り消したり、完了したタスクやアーカイブしたメッセージを再表示したりしません。一覧を開いてもメッセージの確認やMCSの既読化は行いません。閲覧できる範囲や通知先は変わりません。
- 根拠: mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/collab.js、tests/views/local_chat_dom_checks.js

#### MCSの投稿を読みやすくするため、補足を「背景」に集約

- 記録や連携サマリーは、引き続き投稿の上から開けます。取得失敗と新着データの案内も残しました。
- 背景の読み込み中も開閉でき、再試行後は背景を開いたまま、見出しからキーボード操作を続けられます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/index.html、mcs/views/local_chat/mcs.css、mcs/views/local_chat/panels.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js

#### 患者シート・メッセージ・タスクで作成欄を共通化

- 作成欄に宛先や表示範囲、定型文、キーボード操作のヒントをまとめました。個別連絡からタスクを作るときは共有先を表示し、件名と本文を転記しません。
- メッセージとタスクの一覧で作成中の下書きは、この画面のメモリ内で操作中の職員別に保ちます。下書きがある場合は画面を更新する前に確認します。未入力のタスクを翌日に開くと、期限の初期値は当日になります。宛先の在籍や患者の台帳IDが確認できない場合は選び直せます。
- 保存結果が不明なときは同じ内容の再送を止め、確認先を表示します。通知、既読化、承認の条件は変わりません。
- 根拠: mcs/views/local_chat/collab_composer.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/notifications.js、tests/views/local_chat_dom_checks.js

#### 解析待ちの投稿が多い患者の背景情報を早く表示

- 本文に明記された病名などの見出しは、解析前でも引き続き読み取ります。削除済みの投稿や、本文と一致しない解析結果の扱いも従来どおりです。
- 解析結果や要約が空の場合に限り、同じ読取りの中で照合用の値を再利用します。要約の有効性や処理中の記録は投稿ごとに確認します。
- 根拠: mcs/core/mcs_queries.py

#### 患者背景を開くときの投稿ごとの照会を削減

- 患者背景に使う投稿の範囲と、予約がある投稿で解析時の入力を照合する手順は変わりません。
- 根拠: mcs/core/mcs_queries.py、mcs/patients/patient_context_refresh_sources.py、tests/views/test_chat_page_reads.py

#### 患者コンテキストと「いまの状況」の読込みをまとめ、見出しの取得項目を限定

- 背景と「連絡・返答の確認」で、同じ部屋の取得・解析状況を共有します。投稿と見出しの件数は背景の計算を待たずに読み込みます。
- 「いまの状況」の表示は各項目の先頭5件までです。続きは「すべて見る」で確認できます。一方の項目が取得できなかった場合も、もう一方と背景は読み込めます。
- 医療者側と患者側の部屋の組み合わせが患者選択時と異なる場合は、該当する背景や件数、確認項目を表示しません。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js

#### 患者コンテキストと解析状況をまとめて読み込む

- 同じ患者と設定で同じ時点の履歴を確認する間だけ、読み取った投稿などを共有します。公開時と現在の対象範囲や解析の条件はそれぞれ照合します。
- 画面を開き直したときは改めて履歴を取得します。読取りの記録が必要な照合や、根拠となる本文の確認には、共有した結果を使いません。
- 根拠: mcs/patients/patient_context_refresh_readiness.py

#### 今日・通知・タスク・予定・訪問の画面で、患者を氏名で示し、要対応と一括操作の対象を見えるようにする

- 今日の対応: 前の締めで未確認の投稿は「患者名　時刻の投稿」で示し、読込みに失敗したら再読込のボタンを出す。要対応の台帳のお知らせが1件以上あると一覧の上に件数の帯を出し、押すとお知らせへ移る。
- 今日の対応: 画面に戻ると「さらに表示」で読んだページ（最大10ページ）を読み直し、開いていた項目へフォーカスを戻す。状態名は「確認済み」「まとめへ移動済み」「MCSの外で対応済み」にそろえ、「Loop候補を依頼に採用」は「このやり取りを依頼にする」にする。
- タスク: 一括の完了・担当変更・期限変更は、どれもタスク名と担当の一覧を確認画面に出す。一括完了では手順が未完了のタスクの件数を示す。サーバーは手順が残っていても完了にするため、該当があるときは確認欄のチェックを必須にする。一括操作の後は処理した最後の行の隣へフォーカスを戻す。
- 予定: 日別画面の担当の絞込みは、操作者にその日の予定があれば操作者から始まり、選んだ担当は日を移っても保つ。その日にいない担当は全員を表示し、選択は保つ。
- 通知: 未読を新しい順で見ているとき、未読の緊急通知があれば先頭に件数を固定で出し、「緊急を先に表示」で重要度順に切り替えられる。「すべて既読」は従来どおり、新しい順で絞り込みのない一覧でだけ使える。
- 訪問: 患者の訪問一覧の先頭に「次の訪問　日付 時刻」を出す。予定がないときは「予定なし」、確認できないときはその旨を出す。
- サーバー: closing_view.carryover_rows が持越しの投稿に patient_name と posted_at_ts を付ける（本文は返さない）。hc/visits の患者別の1ページ目に next_visit（今日以降で最も早い予定、ない場合は null）を付ける。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/notifications.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/urgent.js、mcs/views/closing_view.py、mcs/ops/local_chat/local_chat_closing.py、mcs/homecare/core/homecare_api.py

#### 患者一覧でIDの一部を検索

- 氏名の一部と数字を空白で区切って絞り込めます。MCSの医療者側と患者側をまとめた場合は、閲覧できる両方のIDが対象です。
- IDの部分一致では、候補が1人でも患者を自動で開きません。患者との紐付けや、リンクから開く患者の照合は変更していません。
- MCSの一覧と確認項目の集計に同じ検索条件を使い、該当する患者に絞ってから件数を計算します。
- 根拠: mcs/core/patient_name_search.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_records.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/index.html、mcs/views/local_chat/style.css、mcs/views/local_chat_view.py、mcs/views/patient_channel_view.py、mcs/views/patient_directory.py、tests/homecare/test_patient_initial_reads.py、tests/views/local_chat_dom_checks.js、tests/views/test_patient_channels.py

#### 患者一覧と直近7日の変化で、部屋の照合の重複を削減

- 医療者側と患者側の部屋が同じ患者に属するかの確認と、保存済みの対応付けとの照合に、同じ範囲の情報を使います。次の読込時には対応付けと保留の状態を改めて確認します。
- 根拠: mcs/core/patient_channels.py、mcs/homecare/core/homecare_links.py、mcs/ops/mcs_local_chat.py、mcs/views/patient_board.py、mcs/views/patient_directory.py

#### 患者一覧でMCSの並べ替えと絞り込みに対応

- 名前順を標準とし、投稿の集計が必要な条件を選んだときだけ読み取ります。医療者側と患者側の記録は1人分として扱います。
- 自分の担当で絞ると、ログインした職員の担当患者のうち、選択中の範囲に含まれる人だけを表示します。
- 根拠: mcs/core/patient_name_search.py、mcs/views/local_chat_view.py、mcs/views/patient_directory.py、mcs/ops/mcs_local_chat.py、tests/views/test_patient_channels.py

#### 長い患者一覧でも、その場で検索

- 横幅が狭い画面では検索欄だけを固定します。患者名を読む高さが足りないときは、固定を解除します。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/index.html、tests/views/local_chat_dom_checks.js

#### 患者の検索を確定した後も一覧をすぐに絞り込み

- 検索を確定するたびに、最新の結果を確認します。閲覧範囲が限定されている場合や紐付けなどが変わった場合は、以前の一覧を使い回しません。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 患者一覧から患者情報を開き、連携状況を確認

- 患者情報からは、閲覧できる部屋の投稿だけを開けます。施設の共用ルームでは、ほかの入居者についての投稿も含むことを示します。閲覧権限や登録・対応付けの確認手順は変わりません。
- 連携状況を取得できないときは患者一覧を表示したまま、連携状況だけを読み直せます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### ケアボードを開くまでの待ち時間を短縮

- 画面用のまとめたファイル（workspace.js・workspace.css）だけを、ブラウザが保持して毎回変更の有無を問い合わせる扱いにしました。変更がなければ中身を送りません。問い合わせのたびにログインを確認し、ログイン画面と画面本体のページはこれまでどおり保存させません。
- Tailscale専用HTTPSで直接つないだ端末では、本文のない読み込みの通信に限り、同じ接続を続けて使います。接続を開いてから30秒を過ぎるか100件に達すると、その時点の通信を最後に閉じます。2秒間通信がない場合も閉じます。書き込み、拒否、エラーの応答のあとは接続を閉じます。Tailscale serve経由の接続は使い回しません。Tailscaleの端末確認は接続ごとに行い、ログインと端末の承認は通信ごとに確認します。
- 患者情報から開いたときは、投稿の先読みを待たずに患者の画面を表示します。部屋の組み合わせが変わっていた場合は、先に読んだ投稿を表示しません。先読みに失敗した場合は通常の読み込みで取り直します。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_assets.py、mcs/views/local_chat/app.js

#### 今日・施設・統計・監査ログの表示と導線の不具合を修正

- 患者が同じ名前のときの区別は、部屋の組または台帳の患者番号で判定し、部屋番号と患者番号が偶然同じでも別人として扱いません。
- 施設のカルテから戻るボタンを使ったときだけ、開いていた施設とスクロール位置を復元します。画面の移動では復元しません。
- サーバーは監査ログの絞込みに表示名を受け付け、その表示名に対応するすべての種別を返します。範囲外の部屋の内容は読まず、名前も出しません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/facilities.js、mcs/views/local_chat/statistics.js、mcs/views/local_chat/staff.js、mcs/views/facility_board.py、mcs/homecare/core/homecare_history.py

#### 「今日」の件数と、患者の表示範囲外にある緊急の確認項目をまとめて集計

- 「今日」を開いたときは、選んだ種類の最初のページと件数を一緒に読み込みます。集計できなかった場合や未集計の場合は、0件と区別します。
- 取得未完了の表示単位はMCSの部屋です。1人の患者に医療者側と患者側の部屋があるためです。部屋が多いときは先頭から順に表示します。
- 根拠: mcs/views/followup_items.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/today.js

#### 通知の件数と一覧を少ない読み込みで表示

- 通知の本文、宛先、保存期間、既読と再通知の判定、MCSの取得範囲は変わりません。
- 通知番号で表示する範囲を決めてから本文やタスクの状態を取得します。
- 根拠: mcs/homecare/core/migrations/0041_notification_page_order.sql、mcs/homecare/core/homecare_notifications.py、tests/homecare/test_homecare_notifications.py

#### MCSの患者と投稿を入力しながら検索

- 患者は表示中のページ以降も含め、閲覧できる範囲から探します。入力中に候補が1人になっても、自動では開きません。
- 投稿の本文、読み取り済みの添付の文字、投稿者名を同時に検索します。語句を変えたり患者を切り替えたりすると、古い検索を取り消します。
- 投稿者名だけが一致したときの「一致なし」の表示を省きました。検索できなかった範囲は引き続き表示します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### ログイン・共用PC・端末管理の画面を分かりやすくする

- 期限切れは「ログインの有効期限が切れました。パスキーでもう一度ログインしてください」と表示する。パスキーの失敗文に、未登録のときに押すボタンを示す。
- 共用PCの警告の秒数は読み上げず、残り30秒と10秒で1回ずつ読み上げる。接続待ちの帯は端末がオフラインのときにそう伝え、「今すぐ再試行」を押せる。
- ログアウトでいま使っている画面も閉じるときは確認画面で伝える。名前のないパスキーは「パスキー #番号」と表示し、失効の確認に最終利用日時を出す。全端末ログアウトの後は一覧を読み直す。
- 監査ログの開始日が終了日より後なら読み込まずに知らせる。CSV出力は「表示中のN件をCSV出力」とし、表示中のページの条件をファイル名と1行目に書く。
- 用語を「ログイン／ログアウト」「ログイン中の端末」「いつも開くアドレス」「事業所のMac」にそろえ、患者を見る権限がないときと管理者だけの操作のときは理由を表示する。
- api/hc/staff-security の sessions の各行に、要求した画面自身のログインかどうかを示す current（真偽値）を追加する。ハッシュやCookie由来の値は返さない。
- 監査ログの種別名は、個別の語がなければ対象と操作から日本語で組み立て、分からなければ「その他の操作」と返す。
- 期限切れで閉じる画面は ./enroll#expired&back=（画面の位置）&staff=（職員ID） へ移り、ログイン画面が位置を検査し直して同じ職員のときだけ開く。
- 根拠: mcs/views/local_chat/resident_session.js、mcs/views/local_chat/enroll.html、mcs/views/local_chat/staff.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/style.css、mcs/views/local_chat/app.js、mcs/views/local_chat/operations.js、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_sessions.py、mcs/ops/local_chat/local_chat_homecare.py

#### 患者コンテキストの長い記録を開くときの待ち時間を短縮

- 日付や時刻の書式を患者一覧や投稿、背景の各行で再利用します。時刻が不明な場合の表示は「時刻未取得」です。
- 記録の順序、本人や家族の区別、医療者側と患者側の投稿元、根拠はそのままです。表示を開いた後は末尾の根拠までブラウザーのページ内検索で探せます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/ui_kit.js

#### MCSの部屋の登録内容が変わったときに患者の取り違えを防止

- 氏名が一致しない場合や同じ種類の部屋が重複した場合は、関係する部屋をすべて確認できるまで統合を保留します。元の対応関係を確認できたときは、職員が解除していない連携だけが戻ります。
- 旧版で職員が別々の患者に対応付けた部屋や、片方だけ対応付けを解除した部屋は、自動で統合しません。
- 解除の確認中に部屋が増えた場合は、対応付けを残して再確認を求めます。
- 根拠: mcs/homecare/core/migrations/0043_mcs_channel_holds.sql、mcs/homecare/core/homecare_mcs_import.py、mcs/homecare/core/homecare_links.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/relationships.js、tests/homecare/test_mcs_patient_import.py、tests/views/test_patient_channels.py

#### 職員が確認したMCSの部屋だけを在宅協力の案件に反映

- 投稿のカルテIDや返信先の患者が一致しないときは、以前の患者の案件を変更せず、投稿を患者未確定として残します。
- 本文の取得を待つ投稿が多いときも、別の部屋で取得が済んだ投稿を順に処理します。
- 朝の予定やまとめ通知でも、患者を確認できなくなった部屋を除いて訪問先を照合します。通知先、既読化、承認条件は変更しません。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/homecare/core/migrations/0044_mcs_link_sources.sql、mcs/homecare/pharmacy/pharmacy_cooperation_import.py、mcs/homecare/pharmacy/migrations/0018_cooperation_source_chart.sql、mcs/views/local_chat/relationships.js、tests/homecare/test_mcs_cooperation_channels.py、tests/notify/test_morning_patient_channels.py

#### MCSの対応付けをまとめて確認した後に変更された行だけを再確認

- 他の職員が一度対応付けてから解除した場合も、古い確認画面からは再登録できません。履歴は残ります。
- 患者情報と登録内容、表示範囲の絞り込み、職種別の参加状況にも、表示時に確認できた対応付けを使います。利用できなくなった部屋は候補から外します。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_api.py、mcs/core/patient_channels.py、mcs/views/local_chat/homecare.js、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/core/homecare_participation.py、tests/homecare/test_mcs_patient_import.py、tests/views/local_chat_dom_checks.js

#### MCSの部屋と患者の対応が変わったときに以前の担当者への通知を停止

- 施設別のまとめは、対象の部屋すべてで入居者の施設を確認できる場合に限ります。ユニット名は全員が同じユニットに入居している場合だけ表示します。
- 他職種を選ぶときや訪問実績の候補を作るときにも、閲覧できる範囲で部屋の重複やカルテの変更を確認します。対応を確認できない部屋の投稿は使いません。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/notify/notify_assignment.py、mcs/notify/notify_homecare.py、mcs/notify/notify_batch.py、mcs/notify/notify_render.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/office_report.py、mcs/views/patient_directory.py、mcs/views/patient_board.py、tests/views/test_patient_channels.py、tests/notify/test_mcs_channel_delivery.py、tests/homecare/test_mcs_professionals.py

#### MCSの投稿者の所属から患者ごとに他職種を選択

- 同じ送信者は両方の部屋の投稿をまとめ、所属を確認できた最新の投稿を使います。複数の所属は個別に選べます。投稿本文は読みません。
- 削除済みの投稿、閲覧範囲外の部屋、施設の共用部屋、自事業所の職員と確認できる人は候補に含めません。確認中に患者情報や所属が変わった場合は登録を止めます。
- 同じ職種の人も複数登録できます。解除は選んだ患者と相手の組み合わせだけに反映します。共有の連絡先、職員の権限、MCSの収集範囲、既読化や通知先は変更しません。
- 根拠: mcs/homecare/core/homecare_professionals.py、mcs/homecare/core/migrations/0045_patient_professionals.sql、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/patient_context_view.py、mcs/views/local_chat/organizations.js、mcs/views/local_chat/homecare.js、tests/homecare/test_mcs_professionals.py、tests/views/local_chat_dom_checks.js

#### 同じ氏名の職員を区別してメッセージやタスクを送信

- メッセージ・返信・タスク詳細・経過メモで同じ宛先判定を使います。引用文とメールアドレスからは通知しません。改名や退職で氏名と職員IDを照合できない場合、氏名の一部が別の職員や「全員」「当番」と一致しても宛先にしません。後の文で別の職員を参照する場合も、氏名と職員IDを照合します。個別連絡に返信しても参加者以外に閲覧範囲は広がりません。
- 個別連絡の確認人数の横に事業所全体の在籍人数を表示しないようにしました。確認した職員名と担当変更の候補でも同名の職員を区別できます。
- 既存の記録、全員・当番への通知先、MCSの既読化や承認の条件は変更しません。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/views/local_chat/notifications.js、mcs/views/local_chat/collab.js、tests/homecare/test_homecare_notifications.py、tests/views/local_chat_dom_checks.js

#### メッセージ一覧と自分宛ての検索を効率化

- 索引を作り直す間は台帳の更新を待つことがあります。メッセージや確認状況の書き換えはありません。
- 取り下げた返信は自分宛ての判定から除外し、複数回宛てられた場合も同じスレッドを1件だけ表示します。
- 根拠: mcs/homecare/core/migrations/0040_message_feed_order.sql、mcs/homecare/core/homecare_messages.py、tests/homecare/test_homecare_notifications.py

#### スマホで患者一覧を開いたときにキーボードが出る問題を修正

- 小さい画面でも、一覧を開くボタンに「患者」と表示します。横向きで高さが足りないときは、検索欄の右に候補が並びます。入力中も「閉じる」は隠れません。
- タブレットを回転したり画面の分割幅を変えたりしても、入力中の検索語とカーソルの位置を保ちます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/patient_profile.css、tests/views/local_chat_dom_checks.js

#### 朝のまとめで同じ訪問予定の確認事項を両室から集計

- ケアボードで保存済みのまとめを開くと、閲覧できる部屋の確認事項だけが訪問予定の行に表示されます。
- 朝のまとめ配信を送る前に片方の部屋を保管した場合は、その部屋の確認事項を除きます。
- パソコンで「まとめ配信」を開いたときに、時刻の末尾だけが次の行に折り返される問題を修正しました。
- 根拠: mcs/notify/notify_morning_brief.py、mcs/notify/notify_periodic_summary.py、mcs/notify/notify_digest.py、mcs/views/periodic_summary_view.py、mcs/views/local_chat/summary.js、mcs/views/local_chat/homecare.css、tests/notify/test_morning_patient_channels.py

#### 通知一覧の先頭が重なる問題と、操作中の新着まで既読になる問題を修正

- 返信や編集があった連絡と、省略された連絡は詳細を開いて確認します。既読と送信者に伝わる確認を区別しています。
- 手順付きのタスクは通知から詳細を開いて完了します。担当者や内容が変わった場合は更新を止めます。通知の着手・完了で手順や本文、別の職員への担当変更は受け付けません。
- 職員や通知の照合が合わない場合は操作を止め、結果が不明な場合は再読み込みで確認できます。MCSの投稿の既読化や外部への通知には変更ありません。
- 根拠: mcs/views/local_chat/notifications.js、mcs/views/local_chat/collab.js、mcs/homecare/core/homecare_notifications.py、tests/homecare/test_homecare_notifications.py、tests/views/local_chat_dom_checks.js

#### 通知パネルをダイアログとして読み上げ、背景を暗くする

- index.html の通知パネルを role="dialog" の div にした（aside には dialog の役割を付けられないため）。閉じている間も DOM に残るため aria-modal は静的に付けない。
- Tab の閉じ込めと背景の操作停止（モーダル化）はまだ行わない。
- 根拠: mcs/views/local_chat/index.html、mcs/views/local_chat/homecare.css

#### 期限超過タスクの通知確認で書き込み待ちを削減

- 通知の候補を読み取りで絞り込み、通知が必要なときだけ書き込み処理に入り、対象者と通知履歴を再確認します。
- 根拠: mcs/homecare/core/homecare_notifications.py、tests/homecare/test_homecare_notifications.py

#### 「今日」の未確認件数と連絡一覧の対象を統一

- 連絡一覧、患者シート、引き継ぎで、閲覧できるMCSの範囲と個別連絡の宛先を同じ条件で確認します。引き継ぎの対象期間や通知・既読化の条件は変わりません。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_notifications.py

#### 患者シートや他職種の候補を開くときの照合と、MCSの一括対応付けを高速化

- 一括対応付けでは氏名とフリガナを探すための索引を一度作り、同姓同名の候補はすべて残します。保存前に患者ごとの変更と部屋の重複を再確認します。
- 患者一覧に表示する直近30日間の投稿件数と職種を一度に集計します。集計に投稿本文は使いません。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_api.py、mcs/core/patient_channels.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/core/homecare_professionals.py、mcs/homecare/core/homecare_notifications.py、tests/homecare/test_mcs_patient_import.py、tests/homecare/test_mcs_professionals.py

#### 関連患者の候補を30人ずつ取得

- 患者一覧と同じ並び順と検索条件を使います。対象範囲・未連携の絞り込みはページ分割より先に適用します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_records.py、tests/homecare/test_homecare.py

#### 患者一覧に戻ったときの待ち時間を短縮

- 一覧内で検索してから患者情報を開いた場合は、戻るときに同じ閲覧範囲と絞り込み条件で一覧を読み直し、検索語を適用します。続けて検索語を変えても、一覧を再度取得せずに候補を表示できます。
- 読み込み中に検索条件や操作対象を変えた場合は、元の患者にフォーカスを戻しません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css

#### 患者一覧に戻るときに、開いていた患者の行を表示

- 検索語はURLやブラウザの保存領域に書き込みません。操作者や閲覧範囲が変わったときは、MCSを開く前の検索語を復元しない仕様です。
- 別の検索やスクロールを始めた場合は、そちらの操作を優先します。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 患者一覧で入力中に候補を絞り込めるように

- 日本語の変換中は一覧を動かさず、変換が確定してから絞り込みます。連携状態の絞り込みはそのまま使えます。
- 虫眼鏡か Enter キーで検索すると、表示中の候補を残して最新の情報を確認します。検索に失敗したときは候補を消し、再試行のボタンを表示します。
- 検索の確定後も同じ一覧を使える場合は、その場で絞り込めます。一覧を読み直す必要がある場合は、選択中の閲覧範囲で取得します。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/boot.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 患者情報を開いてMCSの投稿元を確認

- 返信や添付を開くときは元の部屋と投稿を確認します。両方の部屋に同じ注意がある場合は、まとめて表示します。
- MCSから登録した患者は、本人の電話番号が分かる前でもほかの項目を編集できます。手入力での新規登録や、電話番号を登録した後の必須条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js、mcs/homecare/core/homecare_records.py

#### 患者の切り替え欄で今開いている患者を見つけやすく

- 日本語の変換中は矢印キーで候補を移動しません。候補に移動しただけでは患者情報を開きません。
- 連携状態で絞り込んだために候補が0人になったときは、検索語やほかの条件を残して連携状態の絞り込みだけを外せます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/index.html

#### 患者一覧からチャットと訪問記録を開く時間を短縮

- 医療者側と患者側の部屋の組み合わせを、閲覧できる範囲で一時表にまとめます。一覧の並び順やページ送り、閲覧記録の対象は変わりません。
- 一覧から取得した直後は、未解消シグナルと返信確認の件数をそのまま使います。表示中の一覧から患者を選び直したときは、最新の件数を取得します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat_view.py、mcs/views/patient_channel_view.py、mcs/views/scope_temp.py、tests/views/test_patient_channels.py、tests/homecare/test_patient_initial_reads.py、tests/views/local_chat_dom_checks.js

#### 患者のタイムラインで投稿の詳細と返信をそのまま確認

- 「閉じる」で元の投稿に戻ります。MCSの画面で操作するときは「MCSの詳細で開く」を押してください。
- 詳細や続きを読み込むたびに、患者と部屋の対応、閲覧範囲、投稿元を確かめます。未取得の返信があるときは、その旨を表示します。
- 患者側の投稿からテナント内連絡やタスクを作るときに、医療者側の部屋を参照する不具合を修正しました。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/notifications.js、tests/views/test_patient_channels.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 患者情報に服薬・生活状況・連携先などをまとめて登録

- 依頼・対応では、調剤先の変更や受け入れ判断も記録できます。
- 基本情報・病名・補足情報をまとめて更新します。保存時に患者と変更対象の病名の版を照合し、1件でも競合・入力エラーがあればすべて取り消します。変更内容と操作した職員を監査記録に残します。
- 申告内容はアレルギーの確認記録、保険、算定、訪問予定、タスクに自動反映しません。通知、既読化、外部送信は行いません。
- 根拠: mcs/homecare/core/homecare_profiles.py、mcs/homecare/core/homecare_profile_fields.py、mcs/homecare/core/homecare_conditions.py、mcs/homecare/core/migrations/0039_patient_profiles.sql、tests/homecare/test_homecare_profiles.py

#### 患者を続けて選んだときに最後の患者を早く表示

- 通常は患者を選ぶとすぐに投稿を読み始めます。投稿が1,000件以上あるときは最初のページを優先し、50ミリ秒たっても投稿が届かなければ、背景情報の読込みも始めます。投稿の取得に失敗しても、背景情報の読込みは止めません。
- 患者一覧の続きの取得や、入力した内容の保存は中止の対象に含めません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js

#### 患者の背景・返信・訪問前確認などの表示を速くします

- 患者の抽出結果をページごとに読むときの絞り込みを変えました。読み取る行は同じで、ほかのページの行に対する確認を減らしています。
- 患者情報の読み取り結果を使い回すのは、同じ公開スナップショット、同じ患者、同じ設定で、読み取りから60秒以内の場合だけです。保持するのは16人分までです。新しいスナップショットが公開されたとき、設定が変わったとき、60秒を過ぎたときは読み直します。稼働中の台帳を直接読む処理と、読み取りの記録を残す処理では使い回しません。
- 投稿一覧の要約に使う原文と患者名を、投稿ごとではなく、表示する1ページ分をまとめて読むようにしました。要約の確認手順は変わりません。
- 抽出・意味解析の結果、候補の指紋、保存形式、通知、既読化、承認条件には変更はありません。
- 根拠: mcs/patients/rollup_source_pages.py、mcs/views/patient_context_view.py、mcs/views/generation_store.py、mcs/views/local_chat_view.py、mcs/views/structured_view.py

#### 患者一覧の先頭を先に表示し、患者情報の各欄をまとめて取得

- 認証後に起動に必要な情報を並行して読み込みます。患者一覧と患者の選択欄には、連絡先や注意事項などの詳細を送りません。
- 患者情報で一部の欄を取得できなかった場合は、その欄だけを再取得します。編集後や次のページの表示時にも最新の情報を取得します。患者ごとの閲覧範囲とMCSのアクセス記録は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_registry.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_patient_initial_reads.py、tests/views/local_chat_dom_checks.js

#### 患者情報から患者別の連絡とタスクを開き、引き継ぎでも同じ操作を使えるように

- 連絡の確認やタスクの完了は、保存先の返答を照合します。結果が不明なら再送を止め、読み直して確かめられます。自分が書いた連絡には確認操作を出しません。手順があるタスクは詳細を開いてから完了します。
- 患者情報からの新規作成では患者IDを使い、現在の個人用MCSルームを確認します。施設の共有ルームには自動で紐づけません。対象患者の一覧は他の患者の下書きを引き継ぎません。
- 引き継ぎと患者情報で返信数・確認状況を共通化し、表示上限を超える場合も区別します。通知先、MCSの取得範囲、既読化、承認条件は変わりません。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js、tests/homecare/test_homecare_notifications.py

#### 患者の切り替えと当日の訪問予定を早く表示

- 「直近7日の変化」は全員分の件数を先に示し、表は先頭から順に表示します。別の画面に移った後に前の表を作ったり、前の患者の対応付けを取得できなかったエラーを表示したりしません。
- 「今日」と「訪問」の件数はそれぞれ届き次第表示します。画面と件数表示が同じデータを同時に求めたときは1回の取得で済ませ、保存前に読み始めた件数で保存後の件数を上書きしません。
- 確認操作と巡回の記録は並行して読み込みます。どちらかが取得できなかった場合はその記録を明示します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/today.js

#### MCS投稿の読み込み中も患者情報のタブを切り替えられるように

- 古い応答が届いても、別の患者やタブの内容とキーボードの操作位置は変わりません。
- 患者を切り替えたときは前の患者の内容を消します。MCSの投稿は引き続き患者との対応と閲覧範囲を照合してから表示します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js

#### 患者のタイムラインを1回の通信で開けるように改善

- ページごとに、患者の絞り込み条件、部屋の対応付け、閲覧範囲を確かめます。途中で対応付けを解除した場合は、以前の投稿を追加しません。
- 最初のページでは見出しに必要な患者情報だけを取得し、以前の投稿を開く際は患者IDで照合します。患者シートのMCS欄でも、ほかの画面と同じようにデータの更新を確認します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、tests/views/test_patient_channels.py、tests/views/local_chat_dom_checks.js

#### 投稿の詳細を開いた位置に戻りやすくし、重複する読み込みを削減

- 投稿を切り替えたり詳細を閉じたりすると、不要になった読み込みを中止します。次の検索結果を確認できなかったときも、開いている詳細は引き続き操作できます。
- 返信数と保存済みの返信数がともに0件なら、返信欄と「返信へ」を省きます。投稿に記録された情報の空欄も省き、未取得や取得失敗の案内は残します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/mcs.css

#### タイムラインと投稿の検索結果、返信欄の読込みを高速化

- 投稿と患者の対応、要約の根拠、情報の新しさは引き続き確認します。削除した投稿の本文や要約は表示しません。
- 通常収集で取得したスタンプを表示し、未取得や取得失敗を区別します。別に再取得した情報で置き換えることはありません。
- 根拠: mcs/views/mcs_view.py、mcs/views/read_model.py、mcs/views/local_chat_view.py、mcs/core/ledger/message_observations.py、mcs/core/mcs_queries.py、tests/views/test_chat_page_reads.py

#### 投稿一覧と投稿者検索で解析の進み具合を表示する処理を軽くしました

- 保存済みの結果を確かめる手順や、進み具合の判定条件は変わりません。
- 根拠: mcs/extract/llm/extract_llm_progress.py、mcs/extract/llm/extract_llm_proofs.py、tests/views/test_chat_page_reads.py

#### 投稿と添付の検索で原文を読み直す回数を削減

- 分類の指定があるときは引き続き分類の根拠を確認します。取得できなかった本文や添付、分類が未確定の資料は、該当なしと区別します。
- 検索する範囲や一度に表示する件数、原文を開くときの閲覧範囲と変更の確認は従来どおりです。
- 根拠: mcs/notify/notify_task_views.py、mcs/views/patient_search.py、tests/views/test_patient_channels.py

#### 投稿の検索結果を届いた順に表示

- 別の患者や検索語に切り替えた後に届いた結果や、選択中の部屋と一致しない結果は表示しません。
- 後から結果が届いても、操作中の投稿の位置とキーボードのフォーカスを保ちます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/panels.js、tests/views/local_chat_dom_checks.js

#### MCSの投稿と返信を並行して読み込む

- 返信の取得だけが失敗した場合は、元の投稿を残したまま返信を読み直せます。投稿先が一致しない返信や、詳細を閉じた後に届いた返信は表示しません。
- 患者シートでは先に患者と部屋の紐付けを照合します。確認を記録する際は、従来どおり返信を別に取得して確かめます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js

#### 事業所内の連絡で返信の本文も検索できるように修正

- 閲覧できる連絡のうち、同じスレッドに表示される返信だけを検索します。アーカイブした返信は対象外です。
- 次のページに進むときや連絡を操作した後も同じ条件で絞り込みます。通知の検索や配信先は変わりません。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/views/local_chat/collab.js、tests/homecare/test_homecare_messages.py

#### 患者横断検索でOCR結果が出ない・LLM停止のお知らせが出ない問題などを修正

- 検索はOCRパイプラインが実際に書き込む種別を正しく参照するようになり、チャット本文だけでなく添付文書のページも該当します。
- LLM停止のお知らせは現在の健康記録の理由コード（local_llm_down）を見て判断します。古い形式の記録も引き続き検知できます。
- 既定の協力薬局名は新規登録で空欄のときだけ使われ、登録済みの内容を消したり更新で上書きしたりしません。
- 稼働中に新しい版がデータベースを移行したことを旧い側のプロセスが見逃す経路（WAL側面ファイルに書き込みが残る場合）を塞ぎ、版の確認が必ず届くようにしました。
- 通知の走査では、到着の多い部屋が一度の読み取り枠を埋めても、ほかの部屋の未確認の投稿を通知済みと誤認しないようにしました。誤認した環境では次の走査で正しく通知されます。
- 共有PCでは、複数のタブの操作が重なってもアイドル期限が後ろに短くなることはなくなりました。
- レポートの所属機関による絞り込みは、投稿者が複数の機関に所属する場合もそれぞれの機関名で一致し、選択肢にも個別の機関名が並びます。
- 根拠: mcs/views/local_chat_view.py、mcs/ops/local_chat/local_chat_notifications.py、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_sessions.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/office_report.py

#### ケアボードの範囲外参照・添付原本の検証・管理者向け履歴の権限を強化

- 患者情報のMCSタイムラインは、部屋から患者を引く前に閲覧範囲を確認します。患者IDと部屋IDを併せて指定した場合も、範囲外の部屋IDなら患者氏名・かな・生年月日との対応を返しません。
- MCS添付の原本は、添付IDに対応する保存先のファイルだけを開き、シンボリックリンクをたどらず、記録されたサイズとSHA-256を必須で照合します。記録の欠けた行や保存先を外れる行は配信しません。
- 閲覧権限を失った部屋の添付、削除された投稿の添付、保持期限後に取り下げられた添付は返しません。範囲外の添付と存在しない添付は同じ404で応答し、拒否だけをアクセスログに残します。
- 設定の変更履歴は管理者限定になり、一般職員の画面には管理者のみ確認できる旨を表示します。システム通知の保留一覧も管理者限定です。
- 職員の端末情報では、画面が使う端末IDの先頭16文字だけを返し、device_key全文は返しません。
- 個人端末のHTTPS接続確認ではTLS 1.2未満を使いません。初期設定で認証情報を保存した報告は、設定名だけを表示する実装であることを静的検査でも追跡できるようにしました。
- 通知内容の確認のプレビューを開いた記録に、対象の部屋IDを残します。
- 1日の締めの確定は、プレビュー時と同じ部屋の範囲で再計算し、確認内容の部屋一覧がサーバーの範囲と一致しないものを拒否します。
- チャットの「あとで確認」で保存を外す操作が実ブラウザーで例外にならないようにしました。訪問の順に開くとき、施設の共有部屋には1人の患者名ではなく部屋の名前を表示します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_devices.py、mcs/ops/local_chat/local_chat_files.py、mcs/ops/local_chat/local_chat_notifications.py、mcs/ops/local_chat/local_chat_closing.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/setup_integration.py、mcs/views/local_chat/settings.js、mcs/views/local_chat/operations.js、mcs/views/local_chat/chat.js

#### 横向きのスマホでも患者を切り替えやすく

- スマホでは患者の切り替え欄をスクロールしても「閉じる」が上部に残ります。
- 高さの低い画面では連携状態の選択欄を並べ替えの横に置き、検索欄と患者名を一緒に見やすくしました。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/style.css

#### 患者一覧を1つにまとめ、患者情報からMCSの記録を開けるように変更

- 患者一覧ではMCSとケアボードの対応付け、次の訪問日、直近7日の変化を確認できます。患者の登録や編集、訪問・業務と薬局の機能も引き続き使えます。
- MCSにだけある患者や施設のグループも、先に閲覧専用の患者情報を表示します。患者情報と投稿の間を移動しても、同じ一覧の検索語と絞り込みが残ります。
- 従来のリンクを引き続き使えます。担当や閲覧範囲、患者と部屋の照合を維持し、連携が保留中のときは別の患者の訪問予定を部屋に表示しません。
- 根拠: docs/guides/LOCAL_CHAT.md、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/facility_residents.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/index.html、mcs/views/local_chat/notifications.js、mcs/views/local_chat/patient_profile.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/style.css、mcs/views/patient_directory.py、tests/views/local_chat_dom_checks.js、tests/views/test_patient_channels.py

#### ケアボードの常駐処理・全患者検索・画面更新の安定性を強化

- 患者台帳の取り込みと通知の同期は、それぞれ独立に失敗を数えて次の周期へ進みます。要求側の取り込み再試行が失敗した直後は短時間控え、接続を占有し続けません。背景処理の失敗だけで閲覧要求を遮断しません。処理そのものが予期しない例外で落ちても、常駐処理の周期だけは継続します。
- 緊急通知の再走査は、通知種別と時刻・投稿IDに対応する索引を使います。古い通知全体を毎回なめないように、最近の行と再送対象の元投稿の行を分けて検索します。
- システム通知の保留一覧を読む処理には2秒のSQL期限を設け、原本DB側の負荷が高いときは件数なしで扱います。
- MCS添付の原本は検証後にファイル記述子から送るため、大きな添付を一度にメモリーへ読み込みません。検証した長さを超えて送らず、配信の途中で元ファイルが短くなったときは接続を閉じ、次の応答と混ざらないようにします。
- 全患者MCS検索は2秒で打ち切り、打ち切られた検索を0件として表示しません。完了までに確認できた一致は、集計が時間を超えても捨てずに返します。取得が完了していない部屋、本文を取得できていない投稿、OCRで検索できない添付の件数を画面に表示します。添付OCRが無効または設定を読めないときはOCR側を検索しません。
- 薬剤検索は、承認済み辞書と同梱マスターのどちらが答えたか、使えない側の状態とあわせて表示します。検索語として扱えない入力をサーバーエラーにしません。
- チャットの範囲指定フィードはアーカイブ済みの部屋を除きます。アーカイブ済みの部屋を直接開いたときは、取得済みの履歴だけを読めます。複数の患者に対応付いた部屋では、誰の訪問を基準にするか決められない旨を表示します。
- 患者別表示では、返信も要約未確認の件数に数え、投稿時刻が1件も分からない集まりに1970年と表示しません。
- スナップショット生成の確認は15秒、通知の確認は20秒で止め、同じ確認を重ねて実行しません。1回の時間切れをサーバー停止と混同せず、接続待ちの帯を誤って出しません。時間切れが続いたときは接続待ちの帯を表示し、自動で再接続します。チャット画面の「更新」は保留中の生成を先に取り込んでから各列を読み直します。
- 共有PCで通信が切れたまま操作期限を過ぎたときは、ブラウザー内の患者画面とロック解除の値を消し、再接続後に再ログインを求めます。
- チャットの患者の列は20人までです。リンクに21人以上指定されても超過分は開かず、画面にその旨を表示します。各列の読み込みは500件までで、それより過去は検索へ案内します。表示範囲から外れた展開・返信キャッシュ・確認印は破棄します。幅調整はポインター操作が途中で切れても解除し、Escapeキーで開いた操作面だけを閉じます。
- 患者画面の固定表示の高さは、上限で切り詰められた表示ではなく内容の高さから決め、画面幅や端末の向きが変わったときの上下の振動を抑えます。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_files.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_notifications.py、mcs/homecare/core/migrations/0048_notification_repeat_scan.sql、mcs/views/local_chat_view.py、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/notifications.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/resident_session.js、mcs/views/local_chat/summary.js

#### 表示が古いとき、今日の対応と患者一覧の先頭に帯を出します

- しきい値は、変化がなくても表示用のデータを作り直す間隔（1時間）に、10分ごとの収集2回分を足した値です。サーバーの状態確認が表示用のデータを古いと警告する時間と同じです。通常の収集間隔では帯は出ません。
- 「更新」ボタンの色が30分で変わる動きは変わりません。30分では帯は出ません。
- 帯はデータの古さだけを示します。定期の収集処理が動いて表示用のデータが作り直されていれば、MCS からの取得が失敗していても帯は出ません。取得の失敗はこれまでどおり取得状況の表示と状態確認で確かめます。
- 通知、既読化、承認の条件、取得範囲、書き込みに変更はありません。帯は読むだけの表示で、何も記録しません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/today.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 閲覧範囲に新しい部屋が現れるとケアボードの通知同期全体が止まる問題を修正

- 原因は、部屋ごとの新着位置をまとめて調べる問い合わせで、表の別名を付け忘れたまま別名つきの列を参照していたことです。投稿のある部屋では別の経路を通るため、投稿のない部屋が現れたときだけ失敗していました。
- 失敗は内部で記録されず再試行されていましたが、同じ部屋が残る限り毎回同じ箇所で中断するため、その間はMCSの新着通知が一切作られませんでした。ケアボード内の連絡・タスクなどMCSに関係しない機能は動いていました。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_notifications.py

#### iPadでMCSの投稿を読む欄を広げる

- 切替の条件は画面の幅・高さとタッチ操作の有無で決め、マウスで操作するPCは従来の段組みのまま。
- 開いた直後は最新の投稿の位置に移るため、背景欄（アレルギーなど）と状態チップは上へスクロールすると表示される。
- 画面キーボード表示中の見え方は実機で未確認。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/style.css、mcs/views/local_chat/mcs.css

#### 患者のタスクとメッセージの続き、タスクの件数を確認しやすくする

- 患者シートと引き継ぎは期限超過、本日締切、緊急、優先度の高いタスクの順に並べ、手順の数も取得します。患者シートのメッセージは未解決とピン留めを優先し、返信などで更新された順に取得します。
- タスク一覧では経過メモを一度だけ取得し、本文と件数を合わせました。職員や閲覧できる部屋の制限は変わりません。
- 根拠: mcs/homecare/core/homecare_tasks.py、mcs/homecare/core/homecare_notifications.py、mcs/views/local_chat/collab_feed.js、tests/homecare/test_homecare_notifications.py

#### 「今日」で確認項目と台帳のお知らせを並べて表示

- 画面に合わせて患者の範囲と表示タブを見出しにまとめ、補足は「？」で開けるようにしました。「テナント内連絡」タブの表示名は「メッセージ」です。
- 通知の読み込みと画面切り替えの順番によって未読表示が消える問題を修正しました。件数の表示やタブの切り替えで確認を記録することはありません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### タッチ端末で件数チップや開閉欄を押しやすくする

- タッチ端末では患者見出しのチップ行が高くなる（幅390pxで147px→177px）。
- マウスで操作するPCでは、「MCSで開く ↗」が行の右端に寄り、「原文全体」の開閉欄が「原文」と同じ36pxになる。ほかの寸法は変えない。
- 根拠: mcs/views/local_chat/style.css、mcs/views/local_chat/mcs.css、mcs/views/local_chat/homecare.css

#### 今日の画面の未取得の部屋の見出しを分かりやすくする

- 見出しの文言だけを変更し、対象の部屋・件数・並び順・取得状況の表示は変えない。
- 根拠: mcs/views/local_chat/today.js

#### ケアボードの画面上部を日常操作と設定メニューに分けます

- 画面幅が狭いときも患者の範囲は同じ場所にあり、患者のアイコンと選択中の範囲で判別できます。施設・ユニットの選択では接頭辞を省いて施設名を優先して表示し、完全な範囲名は選択欄のタイトルで確認できます。範囲の切り替えに失敗したときや範囲外の緊急があるときの案内は、メニューを圧迫せず下に表示します。
- リンクの範囲を確認できないときも、主な画面・患者の範囲・操作者メニューを表示したままにし、その場で範囲を選び直せます。
- 患者一覧は本文を狭める固定列ではなく、必要なときに開く一覧へ変えました。検索と絞り込みは患者一覧と患者ディレクトリで同じ操作順にそろえています。一覧は外側を押すかEscキーでも閉じ、広い画面のチャットでは開いたまま複数の患者を列に追加できます。狭い画面では患者を選ぶと一覧を閉じてその患者へ移ります。
- 共有PCでは操作者メニューの切り替え操作は従来どおり職員切替へ進み、個人端末ではログイン設定とログアウトを同じ場所から開けます。メニューはEscキー、外側のクリック、次の操作へ移ったときに閉じます。メニューから設定やシステムの状態を開いたときは見出しへ、ログアウトの確認をやめたときは操作者メニューの開くボタンへフォーカスを戻します。
- データの取得や保存、閲覧と編集の権限、患者の範囲の既定値は変わりません。
- 根拠: mcs/views/local_chat/index.html、mcs/views/local_chat/boot.js、mcs/views/local_chat/app.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/patient_profile.css、mcs/views/local_chat/resident_session.js、mcs/views/local_chat/staff.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/facilities.js、mcs/views/local_chat/pharmacy.js、tests/views/test_local_chat.py、tests/views/local_chat_dom_checks.js

#### 患者からMCSを開くときに最新の紐付けを確認

- 投稿を開くときに確認するのは、選んだ患者の部屋です。閲覧範囲が変わっていなければ、すでに開いている患者一覧を引き続き使えます。
- 患者ID、部屋の種類、医療者側と患者側の部屋の組み合わせ、投稿元を照合します。照合が終わるまで、再読み込み用のURLには部屋IDを含めません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/relationships.js

#### 患者情報のMCS欄で重複する説明を整理

- 医療者側と患者側の説明が同じ場合は、両方に当てはまることを示して一度だけ表示します。
- 履歴の取得完了だけを伝える通知は省きます。部屋ごとに状況が違う場合や未取得の返信がある場合は引き続き表示します。
- 根拠: docs/guides/LOCAL_CHAT.md、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/patient_channel_view.py、tests/views/local_chat_dom_checks.js、tests/views/test_patient_channels.py

#### 患者情報でMCSの返信状況を表示するまでの待ち時間を短縮

- 集計結果を共有するのは、同じ部屋を一度に読み取る間だけです。判定の期限を過ぎたときや画面を開き直したときは再確認します。
- 閲覧範囲、投稿や返信の判定条件、通知、既読化の動作は変わりません。
- 根拠: mcs/notify/notify_views.py、mcs/views/patient_context_view.py

#### 患者シートの基本情報とMCSの記録を並行して表示

- 同じ部屋の複数の欄で使う投稿や経過は、患者シートを開くたびに一度だけ照合します。起動時に読み込むのは照合に必要なプログラムです。新たな推論や外部への送信はありません。
- 患者、閲覧できる部屋、前回の訪問日時が食い違うときは、記録を表示せずに再読込を案内します。ページを送るときも部屋の対応付けと記録の更新を確認します。
- 長い患者一覧では、対応ブラウザーが画面外の行の描画を後回しにします。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/notify/notify_views.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/patient_brief.py、tests/views/local_chat_dom_checks.js、tests/views/test_patient_channels.py

#### 患者の記録や訪問予定を確認する画面の名前が「ケアボード」になります

- これまでに受け取った通知のリンクも引き続き使えます。通知にリンクを付ける条件と、通知先や既読にする条件は変わりません。
- コマンド、設定のキー、保存済みのデータの形式は変わりません。
- 根拠: mcs/views/local_chat/index.html、mcs/views/local_chat/enroll.html、mcs/ops/local_chat/local_chat_passkeys.py、adapters/slack/presentation.py

#### ケアボードで患者を開いたときの訪問用のまとめの読込みを速くする

- 同じ公開スナップショットから1回読んだ根拠（evidence）を各節で使います。チャットのカードなど1つの節だけを表示する経路は従来どおりです。
- 節の名前・職種の指定が不正な場合は、記録を読む前に拒否します。
- 根拠: mcs/views/patient_brief.py、mcs/notify/notify_views.py、tests/views/test_patient_brief.py

#### ケアボードで患者を開いたときの依頼・返信と出来事の読込みを1回にする

- 訪問前の確認（patient_context_view.previsit）は、同じスナップショットで読んだ依頼・返信の照合結果を受け取れます。渡されないときは従来どおり自分で読みます。
- チャットのカードなど1つの節だけを表示する経路は従来どおりです。
- 根拠: mcs/views/patient_brief.py、mcs/views/patient_context_view.py、mcs/notify/notify_views.py、tests/views/test_patient_brief.py

#### ケアボードで新規登録の結果が分からなくなっても、入力を残したまま安全に送り直せるようにする

- 送り直しの間は入力欄を固定し、最初に送った内容と同じものだけを送ります。登録した操作者から変わった場合は送り直しません。
- 最初の送信が閲覧記録を残せない（access_log_unavailable）として断られたときも、念のため結果が分からないときと同じく識別子と入力を残して送り直せるようにします。
- 結果が分からない登録の送り直しが、保存先の障害・ログイン切れ・画面の接続情報の変更・入口での拒否・すでに使われた識別子で断られても、識別子と入力を残したまま「もう一度送信」を続けられます。新しい識別子で送り直して二重に登録することはありません。
- 登録の処理そのものが入力の誤りなどで断り、サーバーがその識別子で何も保存していないと示した場合（request_key_unused）だけ、入力欄の固定を解き、次の登録には新しい識別子を使います。
- 画面は最初の送信から20時間を過ぎると送り直しを止め、記録を確かめる案内に切り替えます。サーバーが1日で記録を消したあとに送り直して、新しい登録として扱われることを防ぐためです。
- 対象の登録の種類は在宅のメタ情報（request_key_ops）で画面に伝えます。対象外の登録と、処方の登録は、これまでどおり画面を読み直して確かめる案内のままです。
- 根拠: mcs/homecare/core/homecare_write_requests.py、mcs/homecare/core/migrations/0046_write_requests.sql、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.js

#### ケアボードの拒否の記録に、拒否した経路の種別を残す

- 種別は記録の channel 欄に page・api・static のいずれかで入ります。理由のコード（kind）は従来どおりです。URL の経路そのもの・患者ID・クエリは残しません。
- 同じログイン・同じ理由の拒否を60秒に1回にまとめる処理は、経路の種別ごとに数えます。
- 対象は職員セッションの確認（session_required）、Tailscale のログインの確認（header_invalid・login_not_allowed）、端末の承認（device_not_approved）の拒否です。登録・パスキーの失敗の記録は従来どおり種別を持ちません。
- 根拠: mcs/ops/mcs_local_chat.py、tests/views/test_local_chat_ops.py

#### ケアボードの患者一覧が新しいスナップショットの最初の表示で長く待たされる問題を修正

- 一覧の各行の依頼・返信の件数は、保存済みの集計（なければその場の集計）を従来どおり使い、状態は partial（下限）として返します。完了を確かめていない0件を確定の0件として示さないためです。
- 患者の見出し（counts）と患者を開いたときの表示は、従来どおり解析の完了を確認します。確認した結果は同じスナップショットのあいだ一覧でも使います。
- 公開スナップショットへの解析完了の表の作成は戻していません。発行は導出の処理を行わない設計で、全患者分の計算は発行の時間枠に収まらないためです。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_local_chat_mcs_coverage.py、tests/views/test_patient_list_scale.py

#### ケアボードの患者一覧の読込みが重なって積み上がる問題を修正

- 計算をまとめる条件は、スナップショットの世代、問合せの引数（検索語・並び順・絞り込み・ページ位置）、職員ごとに決まる閲覧範囲のすべてが同じことです。閲覧範囲が違う読込みの結果を共有しません。
- 共有するのは計算中のあいだだけです。終わった計算や失敗した計算の結果は使い回さず、次の読込みは計算し直します。
- 打ち切りはSQLiteの実行中の文も中断します（progress handler）。打ち切った読込みの途中の結果は応答にも世代内の保存値にも使いません。
- 打ち切りの応答は HTTP 503 と {"error": "read_timeout"} です。閲覧記録は応答を返した読込みだけに残します。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat_view.py、tests/views/test_local_chat_list_flight.py

#### MCSの患者をケアボードに自動登録

- 初回の取り込みでは、電話番号がなくても氏名を登録します。保管済みの部屋や施設グループ、カルテIDを確認できない部屋は自動登録の対象外です。
- 未連携の手入力の患者と氏名が一致するときは職員の確認を待ちます。職員が解除した対応を自動で戻すことはありません。
- 元の部屋IDと投稿、添付、既読状態を維持します。MCSの取得範囲、外部への送信先、操作の承認条件は変わりません。
- 根拠: mcs/homecare/core/homecare_mcs_import.py、mcs/homecare/core/migrations/0042_mcs_patient_channels.sql、mcs/ops/local_chat/local_chat_homecare.py

#### ケアボードの通知から、判定の却下と読み取りの誤りの報告を理由付きで記録できます

- 対象の投稿は保存済みの通知（自分宛て・閲覧範囲内のMCS投稿）からサーバーが決め、画面から別の投稿は選べません。画面で選べるのは、サーバーが示したその投稿の操作（却下するシグナルか、誤りを報告する項目）だけです。却下できるのは、その投稿を根拠にした未解決のシグナルだけです。誤りを報告できるのは、その投稿に現在の読み取り結果がある場合だけです。
- 確定のときも、サーバーが同じ通知から操作を組み立て直し、一致した場合だけ受け付けます。自分宛てでない通知、その投稿を根拠にしないシグナル、内容を書き換えた操作は記録しません。作業やMCSの外での対応の確定の経路からは、却下も誤りの報告も受け付けません。
- 人の確認操作の条件はカードと同じです。理由は必須で、却下では理由の区分（誤検知・対応済み・重複・対象外・その他）と、表示したシグナルの版の一致が必要です。確定の前に内容を再確認し、確定した操作は既存の受付と処理結果（receipt）の経路で処理します。結果は処理結果で確かめ、受付だけでは完了と表示しません。
- 確定の直前にシグナルや読み取り結果が更新されていたら受け付けず、記録しません。
- アクセス記録には操作の種類と部屋だけを残し、理由の本文は残しません。MCSのチャットには何も送信しません。
- 根拠: mcs/ops/local_chat/local_chat_notifications.py、mcs/ops/local_chat/local_chat_requests.py、mcs/homecare/core/homecare_notifications.py、mcs/views/local_chat/notifications.js、tests/views/test_local_chat_ops.py

#### ケアボードの通知で使う言葉を職員に通じる表現にします

- ブラウザのOS通知に出す固定の件名も「事業所内の連絡」に合わせました。患者名や本文を出さない扱いは変わりません。
- あとから緊急と分かった投稿の通知の件名は「【緊急MCS・あとから緊急と判明】」になります。
- 根拠: mcs/views/local_chat/notifications.js、mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_messages.py

#### ケアボードでまとめ通知の対象外になる投稿を明記

- 設定画面に、投稿がまとまるのはまとめ通知が有効な場合と明記しました。
- 根拠: mcs/views/local_chat/ops.js

#### ケアボードの操作不具合・権限境界・固定薬局名の既定値を修正

- 巡回画面の「MCSの外で対応済み」で submitExternalDoneAction に status と frame を正しく渡すよう修正。
- システム状態画面の hc.routes 表示を「訪問ルートの計算」に修正し、ログイン設定のパスキーボタンへ button-primary を適用。
- 薬局モジュールが無効な構成では訪問記録タブ（pharmacy.episode）を非表示にするよう修正。
- 運用画面の通知保留一覧取得を workspaceFetch へ統一し、取り下げ理由・確認を reviewAction ダイアログへ移行、ステータス要素の重複生成と画面遷移後の遅延再描画を防止。
- 在宅協力薬局の登録・取り込み・インシデント報告から特定薬局名の固定値を撤去し、訪問者名の括弧付き所属表記の除去を汎用化。
- 職員の稼働条件更新は本人または管理者のみ許可し、起動スコープ限定時の統計・月次確認APIを project_not_allowed で拒否するよう制限。
- 運用通知の取り下げ（notification-retire のシステム通知経路）を管理者のみに制限し、feedback_confirm の homecare.db 読み取り失敗時は storage_unavailable を返すよう修正。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/office_status.js、mcs/views/local_chat/staff.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/operations.js、mcs/views/local_chat/pharmacy_cooperation.js、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/pharmacy/pharmacy_cooperation_import.py、mcs/homecare/core/homecare_availability.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_notifications.py

#### 在宅ケアボードの並行読書き性能と世代キャッシュのスレッドセーフ性を改善

- homecare_store.py でマイグレーション定義のキャッシュキーを (ファイル名, st_mtime_ns, st_size) に変更し、同一プロセス内の同一 inode かつ同一マイグレーション署名のDB再接続時は再マイグレーションと PRAGMA journal_mode=WAL を省略する。
- homecare_sessions.py の resolve() を通常読取り優先に変更し、無効・期限切れセッションや直近更新済みセッションでの不要な BEGIN IMMEDIATE 書込みを削減する。revoke_on_staff_change() に admin_changed によるセッション失効を追加する。
- homecare_files.py の add() と serve() で画像サニタイズ・SHA-256計算・コンテンツ読書きを書込みトランザクション外へ移し、check() でドット始まりの一時ファイルや .tmp/.part/.partial を orphan_content から除外する。
- generation_store.py に最大2世代保持とロック保護 API（get/set/get_or_set/set_bounded/update）を追加し、patient_context_view.py（既存キー再登録時の余分な追い出し修正を含む）と local_chat_view.py（identity/replies/reply-stats/reply-counts の上限512件設定）の全参照を移行する。
- 根拠: mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_sessions.py、mcs/homecare/core/homecare_files.py、mcs/views/generation_store.py、mcs/views/patient_context_view.py、mcs/views/local_chat_view.py

#### 常駐ケアボードの停止・Tailscale接続・監査とスコープ境界の安定性を改善

- SIGTERM 受信時に直結 HTTPS では gateway.stopped を立て、通常/Serve 起動時は別スレッドから server.shutdown() を呼んで処理中リクエスト完了後に終了する。
- build ハッシュの対象を index.html・workspace.css・workspace.js の3種連結へ拡張し、Cookie ヘッダーの複数行結合と CSRF 鍵フォールバック状態の記録を統一した。
- 起動時および定期処理で非PHIの状態ファイル data/local_chat_status.json を原子的に書き出し、health_watch が存在する環境でのみ TLS 証明書更新失敗や PatientImport 継続失敗を検知できるようにした。
- Tailscale トンネルの一時未検出や if_nametoindex の OSError を Unconfirmed 扱いとし、直結 HTTPS の同時接続上限を 64 へ引き上げ、accept 待ち時間を短縮した。
- live_ledger / snapshot の読み取りを解決済み file:// URI + mode=ro + timeout=1 に統一し、round.marks・stamp-status・system.status の監査ログ必須化・スコープ検査・本人確認・空値クエリ検証を強化した。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/tailnet_client.py、mcs/ops/local_chat/tailnet_https.py、mcs/ops/local_chat/local_chat_rounds.py、mcs/ops/local_chat/local_chat_stamps.py、mcs/ops/local_chat/local_chat_system.py、mcs/ops/local_chat/local_chat_closing.py、mcs/ops/local_chat/local_chat_assets.py、mcs/ingest/health_watch.py

#### ケアボード通知の信頼性修正と運用アラート・操作導線を強化

- あとから緊急と判明した投稿でも緊急配信時刻を記録し、48時間以上前のキャッチアップ緊急投稿も配信時刻基準で再通知対象にする。
- 緊急MCS通知を一覧から隠しても既読（確認済み）扱いにしないよう統一し、自事業所宛て依頼の未確認再通知（request_after_min）も対象に追加する。
- 通知同期の全ルームN+1 SQLをバッチクエリへ改善し、MCS患者名簿の同期更新をMCS連携ルートに限定し、サーバー側バックグラウンド同期ヘルパーとサインアウト時の3種Cookie消去（Max-Age=0）を追加する。
- 事業所内メッセージのアーカイブ時に該当未読通知を同一トランザクションで非表示にし、既読時のupdated=0競合エラーを解消し、複数タブ間の未読数変化・refresh受信時にドロワーと通知タブを再描画する。
- スヌーズ期限通知に未確認時の再配信ウィンドウと受領確認APIを追加し、非表示タブの120秒バッジ更新ではスヌーズを消費しないようにする。
- 未読に戻す・非表示一覧・非表示の取り消し（元に戻す導線付き）・検索/重要度/並び替え・コンパクトドロワーからの却下/誤り報告と完了後の自動既読化・通知設定の未保存保護と緊急通知オフ時の警告・OS通知名の「ケアボード」統一・緊急トーストのrole=alert化を追加する。
- health.json・local_chat_status.json・保留通知を読み取り、MCSログイン切れ・収集失敗・LLM停止・Jev予算/402・TLS更新失敗・保留通知を管理者へsystem_alertとして通知する。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/migrations/0047_notification_system_alert.sql、mcs/ops/local_chat/local_chat_notifications.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/notifications.js

#### 事業所の設定タブと設定変更履歴・運用構成サマリを追加し、事業所座標と報告書固定文言を実機能へ接続

- homecare_settings.py のスキーマに min/max/max_length/format/nullable/multiline/implemented を追加し、日付のYYYY-MM-DD検証・文字列最大長・制御文字禁止・有限数値検証を実装。
- core.schedule.generation_horizon_days の不要な reload フラグを外し、届出・報告書フッター・先読み日数・配達確認・既定期限日数・事業所プロフィール項目を admin_only に統一。
- pharmacy.report.footer_note を報告書HTML出力へ接続し、core.office.lat / lon を算定要件確認の16km距離チェックと急な訪問の予定案作成（origin_lat / origin_lon）へ接続。
- 事業所画面に settings.js（設定タブ・変更履歴・JSONエクスポート）と api/hc/settings-history を追加。
- api/ops/system.status と office_status.js に非秘密の運用構成サマリ（収集間隔・通知種別・緊急再通知・まとめ配信・クラウドLLM費用上限・有効モジュール・validate_config 警告件数）とCLI案内を追加。
- 根拠: mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/ops/local_chat/local_chat_system.py、mcs/ops/local_chat/local_chat_assets.py、mcs/views/local_chat/index.html、mcs/views/local_chat/settings.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/office_status.js、mcs/views/local_chat/pharmacy_requirements.js、mcs/views/local_chat/urgent.js

#### 統計・月次実績の集計バグ修正と事業所内コラボ統計・予実対比・職員別負荷・CSV出力の強化

- 台帳統計で入院中カウントを利用中患者に限定し、保険未登録判定を当日有効な保険の有無に修正、施設巡回（round_id）を1件にまとめて visit_counting 契約と整合させ、長期未訪問（stale）判定を単一SQL化した。
- 期間比較の訪問記録・報告書・協力薬局インシデントの抽出に期間絞り込みを追加し、報告書あり（訪問記録数）と報告書合計（通数）を分離、勤務曜日目標超過での巡回統合、職員絞り込み時の処方予測表示、報告日数の負値ガード、協力薬局精算額の共通式適用を行った。
- 月次実績で職員別集計を staff_id 基準にして同姓同名の合算を防ぎ、同日重複（same_day_overlap）で1件目にも異常フラグを付与し、月次実績CSV出力ボタンを追加した。
- 期間比較の職種・組織フィルタを安定した値ベース（複数職種のカンマ区切り対応）へ改善し、統計CSVに数式インジェクション対策とクリップボードコピーボタンを追加、「90パーセンタイル」表記を「90%が確認された時間」に統一した。
- 事業所内連絡（未確認・未解決）とタスク（未着手・進行中・完了・期限超過・完了率・担当別）の統計、訪問の予実対比表、期間内の職員別負荷横並びテーブルを追加し、homecare_statistics.py の薬局固有依存を条件付きプロバイダ構造へ整理した。
- 根拠: mcs/homecare/core/homecare_stats.py、mcs/homecare/core/homecare_statistics.py、mcs/homecare/core/homecare_monthly.py、mcs/views/office_report_homecare.py、mcs/views/office_report.py、mcs/views/local_chat/statistics.js、mcs/views/local_chat/monthly_outputs.js

#### タスク編集・一括操作・フィルタ拡充と二重登録防止・入力保護を強化

- タスクカードにインライン編集（タイトル・詳細・優先度・期限日・期限時刻・チェックリスト項目の編集/削除/並替）と完了時の完了メモ入力・未完了チェックリスト確認ダイアログを追加。
- write_requests の対象を task.create / task.comment / message.create / notice.ack / handover.record / series.create / round.create / duty.create へ広げ、結果不明時にボタンを再有効化せず同じ内容で安全に再送できるようにした。
- チェックリストの連続操作を直列キュー化してバージョン競合を防ぎ、返信・経過メモ・タブ切替・依頼フォーム・日次予定表の操作に未保存入力の保護を適用した。
- 当日かつ期限時刻を過ぎたタスクを超過判定に含め、未割当の期限超過フォールバック通知・担当変更時の旧担当者通知・第三者完了時の担当者通知・監査ログの詳細差分・検索の記号エスケープ（手順と担当者名を含む）を追加した。
- タスク一覧の状態フィルタ（未着手・進行中）、担当・優先度・期限・並び順・患者範囲フィルタ、チェック選択による一括操作（task.bulk-update）、施設グループ部屋起点の入居者選択、および「シフト申し送り」への名称整理を行った。
- 根拠: mcs/homecare/core/homecare_tasks.py、mcs/homecare/core/homecare_write_requests.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_composer.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/schedule.js

#### テナント管理（職員稼働予定・端末/パスキー個別失効・監査ログ・関係機関管理・退職前チェック）を強化

- 職員詳細に「稼働予定」タブを追加し、本人または管理者が稼働曜日・時間帯・1日の目安件数を編集可能にした。
- 承認済み端末・登録済みパスキー（上限10件表示）・有効セッションの一覧読取りAPI（api/hc/staff-security）と、理由・監査記録付きの個別失効API（passkey.revoke / session.revoke）およびUIを追加した。
- 管理者限定の監査ログAPI（api/hc/audit-log: 監査イベント・出力履歴・端末イベント）と、フィルタ・ページング・数式インジェクション対策付きCSV出力を備えた閲覧画面を追加した。
- 外部事業所の更新・無効化API（organization.update / organization-contact.update）、連絡先の必須項目・電話形式検証、無効事業所の紐付け防止、関係機関管理ディレクトリUIを追加した。
- 退職処理前の残存予定・未完了タスク・当番・外部IDチェックと同時終了オプション、個人宅スコープからの終了患者除外、共用PC無操作ロック30秒前の警告バナー、WebAuthn CBORパーサの配列・null拡張読飛ばしを追加した。
- 根拠: mcs/homecare/core/homecare_organizations.py、mcs/homecare/core/homecare_devices.py、mcs/homecare/core/homecare_passkeys.py、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_scope.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_webauthn.py、mcs/views/local_chat/staff.js、mcs/views/local_chat/organizations.js、mcs/views/local_chat/resident_session.js

#### ケアボードにMCS添付原本閲覧・横断検索/集計・通知レベル設定・お知らせ拡張フック・写真拡大回転を追加

- 常駐認証済み職員向けに GET /api/mcs-attachment を追加し、患者スコープ検証・symlink拒否・サイズ上限・sha256照合・アクセスログ記録のうえでPDFおよび画像を安全に配信する。
- measurements パネルの除外を解除し、GET /api/search-all・GET /api/digest・GET /api/drug-search を追加してまとめ配信画面から切り替えられるようにする。
- 人承認経路（preview/confirm + reason + data/cmd + アクセスログ）で ops.patient_notify_level_set を実行できるエンドポイントと、閲覧範囲内の全患者横断MCS依頼一覧（GET /api/ops/requests-all）を追加する。
- homecare_notices.compute で有効な職種モジュールの notices フックを安全に収集・結合するよう拡張する。
- 写真モーダルに等倍/拡大切替、90度回転ボタン、呼び出し元へのフォーカス復帰、一意ID採番を追加する。
- 根拠: mcs/ops/local_chat/local_chat_files.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat_view.py、mcs/ops/local_chat/local_chat_requests.py、mcs/homecare/core/homecare_notices.py、mcs/views/local_chat/summary.js、mcs/views/local_chat/patient_files.js

#### ケアボードの操作性・タッチ端末対応・アクセシビリティ・日別会議と次回処方目安の表示を改善

- writeHashParams に pushState オプションを追加し、readingSnapshot に締めの履歴と確認済みお知らせの表示中状態を含めて履歴閲覧中の自動リセットを防止
- 取得済み MCS 添付に原本を別タブで開くリンクを追加し、「患者コンテキスト」や「Loop候補」などの一部画面文言を現場向けに平易化
- panels.js で登録データ表の ResizeObserver を再描画時に確実に disconnect し、measurements パネルの表形式表示に対応
- ui_kit.js の el() に危険プロパティ代入ガードを追加し、確認ダイアログの ID を一意採番化、切断時の再接続に非表示時停止と 5〜20 秒の指数バックオフを導入
- style.css / homecare.css でタッチ端末（any-pointer: coarse）の --control とコラボ小ボタンを 44px 以上に統一し、メンション候補の z-index 引き上げと印刷バーのセーフエリア対応を追加
- schedule.js で hc/meetings-on の当日カンファレンス・会議一覧を表示し、pharmacy_previsit.js で hc/pharmacy/expected-next の幅付き見込み日と訪問前準備の案内を表示
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/schedule.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/today.js、mcs/views/local_chat/index.html

#### ケアボードで患者を開いたときの背景情報の読込みを速くします

- 読取り上限（件数・容量・不正な文字）の事前確認が、患者1人分の解析結果を探すたびに台帳の解析結果全体を読んでいました。患者の投稿から解析結果を引くように変え、選ばれる行は従来と同じです。
- 約82万件の解析結果を持つ台帳の公開スナップショットで実測すると、この確認の1回分の集計は13〜18秒から0.04〜1.3秒になりました。背景情報の読込みは最も遅かった患者で37.6秒から2.0秒、訪問用の要約は79.9秒から6.4秒になり、応答の内容は同じでした。
- 測定値の原文記録を読むときの同じ確認にも適用しました。投稿1件分の確認（Slackの測定値ボタンなどから呼ばれ、表全体を読んで1回14〜15秒かかっていたもの）は0.01〜0.02秒になりました。
- 解析結果の生成、抽出・意味解析の指紋、通知、既読化、承認条件に変更はありません。
- 根拠: mcs/patients/patient_artifact_scope.py、mcs/patients/care_event_sources.py、mcs/patients/measurement_reader.py、tests/patients/test_patient_artifact_scope.py

#### 薬局の確認画面で、見込み日を計算できない患者・見込み日を過ぎた患者・上限で切れた一覧を区別して表示

- 休日準備: 有効な処方があるのに見込み日を計算できない患者（直近の処方に日数か終了日の入った定期の薬がない患者）を別に返し、0件のときは「ただし見込み日を計算できない患者が N 人います」と区別します。処方のない患者は数えません。
- 次回処方の見込み日を過ぎた患者: 休日準備と同じ見込み日（傾向による補正があればそれ、なければ計算日）が今日より前の患者を、古い順に過ぎた日数つきで出します。今日はサーバーの現地日付です。
- 服用開始の未入力と用法の確認は201件を読み、切れたかどうかを返します。用法の確認の並びを処方日の新しい順に揃えました。切れたかが分からない応答は空の一覧ではなく読込みの失敗として示します。
- 訪問前の1枚: 傾向による目安の読込みに失敗したときは、計算日を出したまま「傾向による目安を読み込めませんでした」と再読込を示します（以前は黙って省いていました）。毎回出ていた準備の案内文を削りました。
- 処方は「処方日・医療機関・N行目」で示し、薬局の確認・訪問前の1枚・処方歴の見出しと前回との比較に内部の処方IDを出しません（訪問前の1枚の記録ID・訪問番号も外しました。取消しなどの確認画面の処方IDは残します）。選んだ患者の範囲内の行はサーバーから返す患者名で示し、範囲外の行は名前を出さず患者IDと「全体に切り替えて開く」を示します（休日準備の範囲外の行も名前を出さなくなりました）。
- 範囲外の行を「全体に切り替えて開く」で開いた後、開いた画面に「範囲を元に戻す」を出し、元の範囲と元の一覧へ戻れます。
- 休日準備の期間は、画面を開き直しても直前に表示した期間を保ちます（ページの再読込では初期値に戻ります）。
- 処方の訪問候補の各行に「この日で予定表を開く」を、候補がないときは「予定表で別の日を探す」を付けました。予定表のその日を開くだけで、予定は登録しません。
- 文言: 「区分が未設定」を「内服・頓服などの種類が未入力の行」、「規則の読み取り」を「用法から読み取った内容（保存されません）」、計画書の「台帳で未登録の項目」を「登録内容に未登録の項目」に揃えました。読込み中の告知は、先に置いた告知領域の文言を替えて伝えます。
- 根拠: mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/pharmacy_plans.js

#### 薬局の事業所横断の確認画面・MCS依頼の横断一覧・患者ごとの通知レベル設定をローカル画面に追加

- 「薬局の確認」は薬局モジュールが有効なときだけナビゲーションに出ます。各一覧は独立して読み込み、1つの読み込みに失敗しても他の一覧は表示されたままです。0件の一覧は静かな文言で示し、警告しません。
- 休日準備の見込み日は服用期間からの計算で予約日とは異なること、訪問候補は規則による候補で患者の都合や入院を考慮しないことを画面に明示します。
- 運用画面を開いただけではMCS依頼の横断一覧は読み込まず、「MCS依頼」タブを初めて開いたときに読み込みます。100件を超えたときは一部だけの表示であることを明示します。
- 通知レベルの設定はプレビューで内容を確認してから確定する2段階で、「すべてすぐに通知」以外を選ぶときは再確認までの日数（1〜365日、既定30日）を入力します。通信が途切れたときは再送せず、処理結果の確認で照合できます。
- 依頼の状態タブや編集への移動で、入力中の通知レベル設定が黙って消えないように既存の未保存ガードを通しました。運用通知の確認をやめたとき、フォーカスが行のボタンへ戻るようにしました。
- 根拠: mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/operations.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/style.css

#### ケアボードの判定途中・対象・取得状態の説明を、触れるだけの端末でも読める表示にする

- 件数のボタンと「MCSで開く」リンクに、それぞれ count-chip と mcs-open-link のクラスを付けました。押しやすい大きさはスタイルで別に調整します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、docs/guides/LOCAL_CHAT.md

#### ケアボードの患者一覧の読込みが打ち切られたときに理由を表示する

- サーバーが返す 503 の read_timeout に、画面の文言を割り当てました。見た目のスタイルは変わりません。
- 根拠: mcs/views/local_chat/app.js

#### ケアボードが更新や通信の途切れのあいだ「接続を待っています」と表示して自動でつなぎ直す

- つなぎ直しは5秒後に始め、つながらない間は10秒、20秒と間隔を延ばし、それ以後は20秒ごとに試します。つながると5秒の間隔に戻ります。
- つなぎ直しの確認はログイン状態の確認（api/session）だけで行い、患者の記録は取得しません。
- 「再読み込み」は保存していない入力があると確認を出してから読み直します。
- 通信エラーの文言を「通信できませんでした。電波やネットワークの状態を確かめてください。」に改め、本文・添付と投稿者名の検索が同じ通信エラーで失敗したときは1つの案内と1つの「もう一度読み込む」にまとめます。
- 画面全体のエラーの既定文言を、ボタン名に合わせて「「更新」を押して読み直してください」に改めます。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js

#### Tailscale専用HTTPSのケアボードが一時的な確認失敗で再起動を繰り返す問題を修正

- 応答がないあいだは、前回の確認結果で接続を受け付けることはしません（その接続は断ります）。
- 待ち受けを閉じたときと開始に失敗したときは、標準エラー（常駐ログ）に {"event": "local_chat_exit", "reason": 理由のコード} を1行出します。コードは tailnet_device_changed・tailnet_serve_configured・tailnet_unanswered・https_stopped・interrupted と、開始失敗の unavailable_personal_https・certificate_unavailable・invalid_tunnel・tunnel_unavailable・invalid_address・not_tailnet・https_start_failed です。ログイン名・端末名・アドレスは出しません。
- 3回・30秒は、launchd が常駐サービスを再起動する間隔（ThrottleInterval 30秒）より短い中断を、再起動せずにやり過ごすための値です。
- 根拠: mcs/ops/local_chat/tailnet_https.py、mcs/ops/local_chat/tailnet_client.py、mcs/ops/mcs_local_chat.py、tests/ops/test_tailnet_https.py

#### 開いていない緊急のMCS投稿の通知を、ケアボードでも時間をおいて再通知できます

- 再通知の条件: 最初の通知がケアボードに届いてから after_min 分（既定30分）たっても、その職員がこの投稿の緊急の通知を開いた記録がないときです。ただし、この投稿の緊急の通知のうち、一覧から隠しておらず後で通知する（スヌーズ）で先送り中でもないものが残っている必要があります。一覧から隠しただけでは開いたことになりません。同じ投稿のほかの緊急の通知が一覧に残っていれば再通知します。
- 投稿が再通知の対象かどうかは、Slackのカードの再通知と同じ判定を公開済みの記録で行います。現在の判定が患者についての緊急（高）で品質確認による取り消しがなく、誰かの確認の記録・依頼の登録・自事業所のその後の投稿・カードでの担当がまだ見つからない投稿だけが対象です。自事業所が分からない設定では再通知しません。
- 以後は repeat_min 分（既定60分）ごとに最大 max_repeats 回（既定2回）。1日（日本時間）の再通知は max_per_day 回（既定10回）まで、同じ部屋では room_cooldown_min 分あけます。ケアボードの再通知の回数と上限はSlackのカードの再通知とは別に数えます。
- 再通知は件名「【緊急MCS・再通知】」で届き、本文の先頭に「この緊急投稿を開いた記録がまだありません。」と付けます。同じ投稿の古い未読の通知は一覧から外し、記録は未読のまま残します。
- 閲覧範囲を絞って起動したケアボードでは、範囲内の部屋だけを再通知します。個人設定で緊急のMCS投稿の通知を切っている職員には再通知しません。
- 根拠: mcs/ops/local_chat/local_chat_notifications.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/core/homecare_notifications.py、tests/views/test_local_chat_ops.py、mcs/notify/notify_urgent.py

#### 通知の重要度順のページングを修正し、通知タブの絞り込みを拡充、訪問からタスクを作成できるようにする

- 重要度順では、重要度の順位と通知番号を組み合わせた位置情報で続きを読みます。同じ重要度がページをまたいでも取りこぼしません。
- 通知タブの非表示フィルタには一覧から隠した通知が並び、各通知の「一覧に戻す」で元に戻せます。隠した直後の「元に戻す」お知らせは従来どおりです。
- 訪問からのタスク作成では、今日以降の訪問はその日付と開始時刻が期限の初期値に入り、過去の訪問では期限は従来の初期値のまま訪問日時は文脈行に示されます。いずれも作成前に書き換えられます。
- 期限の初期値の引き上げは、入力済みの日付や定型文・訪問文脈の指定を上書きしません。入力を始めたあとの欄は変わりません。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_composer.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/homecare.css

#### 期間比較の推移が複数月を見やすくなり、お気に入りの登録者を確認できるようになります

- 週・月・四半期の単位では、対象期間内で記録のない週・月・四半期を0件の行として表示します。投稿の系列では、部屋ごとの履歴の取得が連続して確かめられている範囲のうち最も狭い境界をサーバーが系列に添え、その範囲を超える区分は件数に「未取得の可能性」を添えます。範囲の内側の0件は観測済みの0件です。訪問など投稿以外の系列と日別の表示にこの注記は付きません。日別は行数が増えすぎるため従来どおり0件の補完をしません。
- 翌月の予定など現在の状況の系列は、対象期間ではなく記録のある範囲で表示します。対象期間の集計と同じ名前の系列は「（現在）」を付けて区別します。
- 期間が31日を超えるときは週、120日を超えるときは月の集計単位を最初に選びます。366日以内の制約と集計の仕組みに変更はありません。
- お気に入りはこれまでどおり事業所全体で共有され、個人別の保存にはしません。登録者の名前は参照専用で、閲覧できる範囲は職員名を見られる従来の画面と同じです。
- 作業の既定の期限(日)はタスク作成画面の初期値に使う旨を説明に明示しました。期限なしのタスクは有効な状態のため、サーバー側で期限を自動補完する動作は追加しません。
- 根拠: mcs/views/local_chat/statistics.js、mcs/views/office_report.py、mcs/homecare/core/homecare_report_favorites.py、mcs/homecare/core/homecare_settings.py、mcs/views/office_report.py、mcs/views/local_chat/statistics.js

#### 変化別で新着を残し、更新帯から該当投稿を開く

- 絞り込み中は件数不明の表示を保ち、読み込み範囲外の通知と絞り込み対象外を区別します。
- 根拠: mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### チャットの応答が、列で読んだ部屋と投稿の患者のまとまりを返す

- 全患者の応答は、閲覧範囲の部屋の統合を1ページにつき1回だけ計算し、部屋を1つ読む列の経路は既存の1回の部屋の読取りから決める（患者表の全件読みを足さない）。
- 投稿の患者名は、同じ部屋の読取りから付ける。
- 取得禁止の部屋は no_access として空の投稿一覧を返す。スナップショットの患者表に無い部屋は unknown_room とし、投稿は従来どおり読む。
- 根拠: mcs/views/local_chat_view.py

#### チャットの列が、部屋の分離と範囲の切替えに追従する

- 入力欄やダイアログでの Esc は従来どおり最大化を解きません。
- 返信の元投稿の引用は、ページ上の部屋の数によらず1回の読取りでまとめて取得します。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat_view.py

#### 未要約の投稿が多いチャットの表示を高速化

- 削除済みの投稿と要約を表示できる投稿は一括判定の対象から除きます。
- 根拠: mcs/views/local_chat_view.py、mcs/notify/notify_preview.py、mcs/notify/notify_render.py

#### チャットの追加読込を軽くし、薬剤や測定値の投稿を絞り込めるようにする

- 要約の分類がない投稿は判定できないものとして残し、条件付きの依頼や対象の未確認を区別します。返信と原文は必要なときに開けます。
- スタンプ画像や操作を小さくまとめ、タッチ操作の範囲を確保しました。スタンプの送信・切り替え・取り消しの条件は変わりません。
- 表示を離れた列で待っている取得を取り消します。画面を戻したときは必要な列の取得を再開します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/ops.js、tests/views/local_chat_dom_checks.js

#### ケアボードのチャット初期表示で重複する照会を削減

- 要約の表示に使う一括照会の結果を進捗確認にも使い、抽出記録のない投稿では使用モデルの照会を省きます。
- 根拠: mcs/views/local_chat_view.py、mcs/views/extraction_progress.py、tests/views/test_chat_page_reads.py

#### チャットの初回表示を高速化

- 時刻が不明な投稿と最小の時刻が混在し、表示順に影響する場合は従来の並べ方で取得します。
- 複数の部屋に絞るときは、他の部屋の投稿が多くても遅くならないよう対象の部屋から読みます。
- 根拠: mcs/views/mcs_view.py、mcs/views/local_chat_view.py、tests/views/test_chat_first_page_index.py

#### 施設の巡回からチャットを開く前に入居先を再確認

- 最初の患者を開くときも「次の患者へ」を押したときも、選んだ巡回を確認します。訪問が巡回から外れた場合や、入居先や居室が変わった場合、巡回を確認できなかった場合は、チャットを切り替えずに選び直しを案内します。
- 「本日の訪問」「自分の担当」から選んだ訪問の確認条件は変わりません。
- 根拠: mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### ケアボードで原文と返信先の抜粋を初めから折りたたむ

- 返信先の抜粋は投稿者名と時刻を押すと開きます。削除や未取得の案内は折りたたみません。
- 投稿の詳細や投稿者名での検索結果でも原文は初めは閉じています。本文の検索結果や比較の「原文を開く」から移動したときは、該当する投稿の原文を開きます。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、tests/views/local_chat_dom_checks.js

#### チャットの投稿で依頼作成や連絡を折りたたみ、要約を読みやすく変更

- 確認の記録も折りたたみます。標準表示では「あとで確認」と「ここまで確認」のボタンを残し、コンパクト表示では「操作」にまとめます。
- 要約にある依頼内容、注意が必要な表示、スタンプを送れない理由は折りたたみません。
- 根拠: mcs/views/local_chat/chat.js、docs/guides/LOCAL_CHAT.md

#### 投稿内で開いた返信のスタンプを1行に整理

- 返信をその場で開ける投稿とその中の返信では、重複する文言を省いて「詳細」と表示します。読み上げには返信件数を残しました。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/app.js

#### ケアボードのスタンプをMCSの画像で選べるように

- 押した人の一覧を開かなくても種類ごとの件数が分かります。自分が押した種類は重複して表示しません。
- MCSの「ご利用ガイド 基本操作」8ページの操作欄から5種類の画像だけを取り出し、ケアボードから配信します。表示時に外部のサイトへ接続しません。画像が読み込めないときも種類の名前を表示します。
- 操作者の権限と送信結果の照合は従来どおりです。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/mcs.css、mcs/ops/local_chat/local_chat_assets.py

#### スマホのチャットで読んでいた位置を保ち、更新の案内を操作欄の下に表示

- 患者名を押して列を切り替える矢印を名前の横に移しました。パソコンで列の見出しが短く切れる問題も修正しました。
- 表示範囲や列の数を示す見出しの重複を省き、患者の列を追加するボタンに操作をまとめました。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css

#### 長い原文を開いても日付にボタンが隠れないよう調整

- 画面の高さに応じて、投稿者や患者名も確認できる余白を取ります。原文は標準表示では引き続き閉じた状態です。
- 根拠: mcs/views/local_chat/mcs.css

#### チャットから患者情報を直接開き、処方や訪問へ移動しやすくする

- 押した時に現在の対応付けを確認します。施設の共有部屋や未連携の部屋から個人を開くことはありません。
- チャットに戻るときの患者別表示で同じ投稿を続けて描画する処理を省きました。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 患者ワークスペース読取りを追加

- 処方履歴は日付単位の出来事として返し、前回との比較には既存の処方詳細・訪問前確認・写しと同じ処方元判定を使います。
- 確認事項は残薬・服薬、副作用の申告、依頼・返答、次回確認事項、状態・測定に分け、各行に元投稿への参照を保持します。
- 統合された患者ルームでは確認事項を時系列で統合し、部屋ごとの取得状態はMCS ID付きで区別します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/views/patient_review_view.py、mcs/views/local_chat_view.py

#### 職員や患者の範囲を切り替えたときにチャットの絞り込みを解除

- 開いている変化のパネルは既定の期間で読み直します。同じ操作者と範囲での更新では選んだ条件を保ちます。
- 根拠: mcs/views/local_chat/chat.js

#### MCS投稿の改行と、要約から開いた原文の強調表示を復元

- 原文は初期表示では折りたたみます。長い英数字は画面幅に合わせて折り返します。
- 根拠: mcs/views/local_chat/mcs.css

#### チャットの切り替えと一時保存の案内を整理

- 一時保存した投稿がないときは、保存に使うボタンを示します。保存済みの投稿があるときは、保存が消える条件を表示します。
- 訪問の順にチャットを開く画面では、対象の日付と、開くだけでは記録が付かない旨を残しました。
- 根拠: mcs/views/local_chat/chat.js

#### チャットの更新時に患者一覧も読み直すよう修正

- チャットの更新時に同時に読み込むのは、新しいデータの確認、患者一覧、投稿、返信を合わせて3件までです。
- 一覧を取得できなかったときは、古い一覧を消して取得失敗を表示します。
- 更新の確認中に別の画面へ移動しても、移動先の表示時点と警告の帯はそのまま保ちます。
- 根拠: mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### 返信を開き直したときも最新のスタンプ送信結果を表示

- 結果の再確認では送信を繰り返しません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/ops.js

#### チャットの投稿内で開いた返信にも列の表示密度を反映

- 「コンパクト」では返信の保存ボタンも「操作」にまとめます。スタンプのボタンはどの表示密度でもそのまま使えます。
- 表示密度を変えても返信は取得し直しません。
- 根拠: mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### 返信の編集中に入力が消える問題と宛先の誤選択を修正

- 個別連絡の返信では参加者に通知先を絞り、候補をスクロールしただけでは宛先を挿入しません。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/notifications.js、tests/views/local_chat_dom_checks.js

#### 通常の返信に「返信の検索結果」と表示される問題を修正

- 投稿者名の検索結果では、引き続き「返信の検索結果」と表示します。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js

#### 返信からのタスク作成や事業所内の連絡で患者名を確認

- 患者名を確かめられない場合は、別の部屋の名前を使わずMCS IDを表示します。送信先や承認条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/collab_composer.js

#### チャットから作成する依頼の患者と戻り先を確認

- 二つの部屋をまとめているときも、依頼の起点には元の投稿がある部屋のIDを使います。
- 根拠: mcs/views/local_chat/ops.js

#### 「原文を開く」から再試行したときも原文を表示

- 通常の詳細画面では、再試行した後も原文は折りたたんで表示します。
- 根拠: mcs/views/local_chat/app.js

#### 確認位置に印を付けた後もチャットの操作を続けられるように修正

- 入力した日時をまだ反映していないときは、「この日時以降を表示」で更新するよう案内します。
- 根拠: mcs/views/local_chat/chat.js

#### チャットから処方の変更と患者の経過を確認

- 「確認事項」で残薬・服薬や依頼・返答などをまとめて確認できます。記載箇所は初めは折りたたみ、原文から戻ると元の項目に移動します。
- 本人と投稿元を照合し、患者に対応付けた個人の部屋だけで開きます。解析中、未取得、測定値の取得失敗を区別して表示します。
- 薬局機能を使わない場合は「経過」と表示し、処方以外の記録を確認できます。
- 根拠: mcs/views/local_chat/chat_patient.js、mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom_checks.js

#### 訪問予定の件数と施設巡回の明細が食い違う場合に再読み込みを案内

- 巡回の明細と訪問一覧で対象の訪問や版が一致しない場合は、古い内容と新しい内容を混ぜて表示せず、巡回の操作や一覧の出力も止めます。
- 患者の絞り込みで巡回の一部だけが対象になる場合や、巡回を取得できない場合は、これまでどおり訪問ごとに表示します。
- 根拠: mcs/views/local_chat/schedule.js、tests/views/local_chat_dom_checks.js

#### 「あとで確認」の一覧と比較で原文より先に要約を表示

- 比較する投稿の再照合と権限確認は従来どおりです。要約が未完成の場合も、一覧に本文を抜き出しません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 「あとで確認」で読み終わった投稿から選べるように修正

- 一覧を閉じたときや全件を外したときは、待機中の投稿の読み込みを止めます。
- 根拠: mcs/views/local_chat/chat.js

#### 「あとで確認」で同じ時刻に変更された投稿の取り違えを防止

- 本文や患者名は一時保存しません。識別する値を受け取れない旧版の投稿は、従来どおり変更の観測時刻を確認します。
- 根拠: mcs/views/local_chat/chat.js

#### チャットの更新に失敗した列の上部から再読み込み

- 列の更新が完了すると案内は消えます。過去の投稿や以前の返信を追加で読み込めなかったときは、従来どおり列の末尾から再試行できます。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 投稿のスタンプを押した人の一覧を初期表示で折りたたむ

- 「押した人」を開くと、取得済みの内訳を確認できます。自分のスタンプと送信操作は折りたたみの外に残します。
- 根拠: mcs/views/local_chat/app.js

#### 続けて押した別の投稿のスタンプをまとめて反映

- 結果を待つ間に操作中の欄から移動した場合や入力中の場合は、自動で画面を切り替えません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/ops.js

#### スタンプの件数と押した人の記録が違うときに区別して表示

- 押した人の一覧は初期表示で折りたたみます。取得失敗や不一致の案内は一覧を開かずに読めます。押した人をまだ取得していない場合も、取得済みの件数にはMCSの画像を表示します。
- 自分の投稿に自分が押したスタンプは、従来どおり他の人の件数から除きます。送信の判定には引き続き通常収集した記録を使います。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/app.js

#### スタンプを受け付けなかった理由を表示

- 操作記録が上限に達した場合や、復元や承認記録の確認が必要な場合には、管理者への連絡を案内します。
- 送信結果の照合が期限切れになった場合は、再送していないことを明示します。
- 根拠: mcs/views/local_chat/ops.js

#### スタンプの権限が戻った際の誤操作を防止

- 操作可能になったときはスタンプ欄にフォーカスを移します。Tabキーで送信する種類を選べます。
- 送信を受け付けなかった場合は、操作前の選択状態を再び表示します。
- 根拠: mcs/views/local_chat/ops.js

#### スタンプの取得時刻が壊れていても投稿と返信を表示

- スタンプの集計時刻を読み取れず、押した人の一覧に有効な取得時刻がある場合は、一覧を古い情報として扱います。一覧の取得完了時刻自体が壊れている場合は、取得失敗として扱います。
- 保存済みの記録は変更しません。スタンプの送信条件も変わりません。
- 根拠: mcs/stamps/stamp_read.py、tests/views/test_chat_page_reads.py

#### 投稿の要約とスタンプ欄を短く表示

- スタンプの種類と件数は画像と数字で示し、押した人は一覧を開くと表示します。送信の結果と更新ボタンを1行にまとめました。
- 原文は「原文」から開けます。字数はポインターを合わせると表示します。操作の説明はボタンにポインターを合わせるか、読み上げ機能で確認できます。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/app.js

#### 複数の投稿でスタンプの結果が前後しても表示を更新

- 表示中の投稿や自分のスタンプが変わっていた場合は、その場の「更新」から読み直せます。入力中や別の場所を読んでいる間は自動で画面を切り替えません。更新だけでスタンプを再送することはありません。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/chat.js

#### ケアボードのスタンプは1回押すだけで送信・変更・取り消し

- 操作者と操作内容を記録し、理由には選んだ種類と操作を自動で残します。患者名や投稿本文は理由に含めません。操作できる職員とMCSアカウント、送信対象の照合は変わりません。
- 同じ投稿や返信で送信待ちの間は、別の列からも重ねて送れません。結果が不明な場合は、再送せずに「送信結果を再確認」で結果を照合してください。
- 根拠: mcs/views/local_chat/ops.js、docs/guides/LOCAL_CHAT.md

#### 自分のスタンプを識別できない投稿やアーカイブ済みの部屋で送信不可の理由を表示

- アーカイブ済みの部屋でも、送信できない理由を表示します。スタンプの件数や取得済みの記録は引き続き確認できます。
- 表示と送信の受け付けに同じ判定を使います。送信条件や操作者の権限は変わりません。
- 根拠: mcs/stamps/stamp_contract.py、mcs/views/local_chat/ops.js

#### コンパクト表示でも投稿や返信からスタンプを直接選べるように修正

- 送信できない理由も折りたたみの外に表示します。送信できる職員の権限は変わりません。
- 閲覧専用や再取得に失敗した場合は、送信できない理由を投稿に表示します。「事業所」の「システムの状態」でスタンプ送信の利用条件を確認できます。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/ops.js、mcs/views/local_chat/office_status.js

#### 送信設定が変わった後もスタンプの結果を再確認

- 結果の再確認は読み取り専用です。新たな送信、切り替え、取り消しは無効のままです。取得に失敗した情報では送信結果を確定しません。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/mcs.css

#### 送信後に新しいスタンプをチャットへ反映

- 送信の確定と、画面用データの更新を区別します。新しいデータを読み込むまでは、古いスタンプを続けて押せません。
- 入力中、別の操作に移った場合、別のスタンプの送信結果を待っている場合は自動で読み直しません。送信が確定した欄の「更新」でも読み直せます。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/ops.js

#### 返信でスタンプを操作した後も同じ位置を表示

- 返信を読み直す間も欄の高さを保ちます。別の操作に移ったときはフォーカスを返信に戻しません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/mcs.css

#### スタンプを送れない理由を1か所に表示

- 押した人の情報の取得失敗や、件数が一致しない場合の注意は引き続き表示します。送信できる職員や投稿の条件は変わりません。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/app.js

#### チャットの患者検索で以前の検索結果が残る問題を修正

- 検索欄を変更した後に前の検索結果やエラーが届いても表示しません。
- 根拠: mcs/views/local_chat/chat.js

#### 訪問予定からチャットを開く直前に患者の連携先を再確認

- 「次の患者へ」を続けて押しても訪問予定の確認を重複させません。確認中に別の列を選んだ場合は、選んだ列に留まります。
- 根拠: mcs/views/local_chat/chat.js

#### チャットで患者情報を開くときの読み込みを削減

- 患者の注意事項、アレルギー、病名、副作用の申告、処方履歴と投稿の確認項目は引き続き取得できます。
- part=chat を指定した場合は前回訪問日時を返さず、指定がない場合は従来の取得内容を維持します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py

#### チャットの返信先をまとめて一度だけ取得

- 対象の部屋、削除された投稿、取得できない投稿の扱いは変わりません。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_local_chat.py

#### 副作用歴の編集中もアレルギーの登録結果を反映

- 病名、アレルギー・副作用歴、キーパーソン、写真・書類の登録中にフォームを取り消して次の入力を始めても、前の保存が完了したときに新しい下書きが消えません。
- 根拠: mcs/views/local_chat/clinical.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/patient_files.js、mcs/views/local_chat/homecare.js

#### 投稿の要約と検査値の比較から訂正前の値を除外

- 訂正の対象を項目名や該当する測定値の単位で確認します。訂正後の値を自動では補いません。
- 測定用の日付判定を患者要約の生成処理から分離し、日付表示だけの変更で患者要約を作り直さないようにしました。
- 根拠: mcs/patients/measurement_sources.py、mcs/patients/measurement_timeline.py、mcs/patients/rollup_vitals.py、mcs/views/clinical_display.py、tests/views/test_post_summary_ir.py

#### 閉じた計画の書面を後から開かないように修正

- 発行を承認した後に計画を閉じた場合は、発行済みの記録を残し、印刷画面を開いていないことをお知らせします。
- 根拠: mcs/views/local_chat/pharmacy_documents.js

#### gpt-6.2-sol の料金表を2026-12-17の公式確認へ更新

- 2026-12-17に公式の gpt-6.2-sol モデルページで、入力 $2・キャッシュ読取り $0.10・30分キャッシュ書込み $2.50・出力 $10（100万トークンあたり）と、272,000入力トークン超で入力2倍・出力 $15 になる条件が従来表と同じことを確認した。
- 確認日2026-12-17・期限2027-01-15の料金版 openai-gpt-6.2-sol-2026-12-17 を追加した。2026-12-14確認版（期限2027-01-13）は保存済みの予約を照合するため旧版として残し、12月16日以前の日付の新規送信は従来どおりその版を使う。
- docs/guides/CLOUD_LLM.md の料金表の確認日と期限、docs/development/RELEASE_NOTES.md の対象モデル数（4→5）を実際の値に合わせた。
- 根拠: mcs/llm/providers/openai_client.py、tests/llm/test_price_recheck_notice.py、tests/release/test_cloud_price_runway.py、docs/guides/CLOUD_LLM.md、docs/development/RELEASE_NOTES.md

#### クラウドへローカルと同じJSONスキーマを送るprofileを追加

- 追加したprofile: Anthropic の haiku-medium-s・sonnet-medium-s・sonnet-high-s、OpenAI の luna-medium-s・sol62-medium-s・sol62-high-s。それぞれ -s のないprofileと同じ (モデル, 推論強度) と要求の契約を使う。過去の (モデル, 推論強度) の組はどれも残し、公開済みの結果の表示と再利用は変わらない。
- Anthropic は output_config.format（type json_schema）、OpenAI は text.format（type json_schema、strict true、ローカルのスキーマ名）で送る。スキーマの変換は cloud_client.structured_schema の1か所で行い、文字数・数値の範囲・正規表現・形式・件数の上限・uniqueItems を除く。任意の項目、additionalProperties: false のないobject、oneOf などの複合、union型が16を超えるスキーマは変換せず、スキーマなしで送る。抽出のスキーマ（任意項目54・union型23）はこれに当たるため送らない。
- 要求の検証（request_contract_error）は、-s のprofileだけが変換済みのスキーマを持つ本文を通し、スキーマのない本文も従来どおり通す。-s のないprofileや profile のない契約がスキーマを持つ本文は cloud_profile_invalid で止める。
- 同じ要求の二重購入の判定（logical_request_fp はシステム文とプロンプトだけ、_answer_stale はモデルと推論強度）は変えない。-s への切替えで成功済みの回答を買い直さない。送信前の予約の入力見積もりにはスキーマの分を足す。
- 意味解析の要約を回に分けて依頼するときは、クラウドにもその回のスキーマ（ローカルと同じもの）を送ります。要約全体のスキーマを送ることはありません。
- 根拠: mcs/llm/transport/cloud_client.py、mcs/llm/providers/anthropic_client.py、mcs/llm/providers/openai_client.py、mcs/llm/providers/provider_registry.py、mcs/llm/cloud_inference.py、mcs/llm/cloud_usage_accounting.py、mcs/patients/patient_context_quality_controller.py、mcs/semantic/semantic_transport.py、mcs/core/error_codes.py、tests/llm/test_cloud_structured_output.py、docs/guides/CLOUD_LLM.md

#### 操作者の切り替え時に前の職員の検索条件と通知を消去

- メッセージとタスクの下書きは職員ごとに残ります。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/notifications.js

#### 事業所内の連絡では確認と返信を先に表示

- 確認者が0名のときは行を省き、確認した人がいるときは人数と氏名を表示します。確認状況を取得できなかった場合は明示します。
- 追加の操作はキーボードでも開閉できます。編集できる人とアーカイブできる人の範囲は変わりません。
- 根拠: mcs/views/local_chat/collab.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 「連絡・タスク」の通知一覧で検索中の一括既読を防止

- 操作者を切り替えると、通知一覧の検索語を消します。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/notifications.js

#### 画面を切り替えても送信中の返信を二重に送れないようにする

- 職員と元の投稿ごとに、送信中の状態と結果を確認できなかった返信の再送キーを保持します。
- 背景更新の途中で別の連絡を選んだ場合は、最新の選択を維持します。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_feed.js、tests/views/local_chat_dom_checks.js

#### 事業所連絡の再送後も、書き換えた下書きを保持

- 再送期限を過ぎたときはタブを移動して戻っても送信を止めたままにし、重複を防ぎます。登録状況を確認し、不要な下書きは破棄してください。
- 根拠: mcs/views/local_chat/collab_composer.js

#### タスクを更新した後の未完了件数と検索結果を修正

- 編集後も項目ごとに検索語を照合します。件名の末尾と本文の先頭など、異なる欄をつなぐと検索語になるものは検索結果から外れます。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_feed.js

#### ケアボードの連絡・タスクで二重に登録されることがある問題と、確認画面の入力を守る仕組みのずれを修正

- 返信・経過メモ・タスク作成の送信ボタンは、応答が戻るまで押せません。通信が途切れて結果が不明なときは、同じ内容を同じキーで送り直せる形だけ残し、新しい内容の入力はできません。
- 結果不明のまま24時間を過ぎた送り直しは、サーバーが最初の回答を覚えていないため行いません。画面を読み直して確かめるよう案内します。
- タスクの手順チェックは1件ずつ順番に保存します。保存できなかったことがはっきりした場合だけ元に戻して再試行でき、結果が不明な場合は読み直して状態が分かるまでチェックと項目の追加を止めます。
- タスクの完了や編集は、手順チェックの保存中と結果不明のあいだは行えません。保存の基になった版と画面の版がずれたまま上書きすることはありません。
- タスクの既定の期限は設定の読み込みを待ってから入力に反映します。設定が読める前に作成を始めた場合でも、既定の日付が無効な値のまま保存されることはありません。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_composer.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/record_forms.js、tests/views/local_chat_dom_checks.js

#### スマホでその日の訪問を見比べやすくしました

- 日付欄の近くにある「7日分」を押すと、一覧を開いたまま日付を切り替えられます。画面が広い場合はこれまでどおり初めから表示します。
- 件数を取得できなかった場合には自動で一覧を開き、再度読み込めるようにします。表示対象の患者と職員、訪問日時や担当を変更する手順、印刷の内容は変わりません。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/schedule.js、docs/guides/LOCAL_CHAT.md、docs/screenshots/visit-pharmacy/04-visits.png、docs/screenshots/visit-pharmacy/05-mobile-visits.png

#### 患者一覧や訪問予定で、一度に見渡せる内容が増えます

- ブラウザの標準が16pxの場合、本文は15px、見出しは16〜18pxが目安です。スマートフォンの主な操作は高さ44px以上を保ちます。印刷には従来の文字サイズを使います。
- 訪問記録と処方歴は表示できる幅に合わせて並びを変えます。文字を大きくしても月次の出力や統計の切り替えボタンは画面の端で折り返します。
- データの取得や保存、通知、既読の条件、閲覧と編集の権限は変わりません。
- 根拠: mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/mcs.css、mcs/views/local_chat/app.js、mcs/views/local_chat/enroll.html、docs/specs/interaction-model.md、tests/views/local_chat_dom_checks.js

#### 患者シートと台帳で処方履歴を見比べやすくしました

- 処方元、薬剤の件数、服用期間の確認状況や取消しの理由を省かずに表示します。
- 処方を開く範囲は見出し全体です。表示する処方の範囲、登録や確定の手順、権限に変更はありません。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy.js

#### 投稿の要約と原文をスマートフォンで読みやすくしました

- 画面の下で「原文」を開くと、本文の先頭が見える位置までスクロールします。要約の項目を押すと、これまでどおり原文の該当箇所に移ります。
- 横向きのスマートフォンやタブレットでも、指で「詳細・返信」や短い要約項目を押しやすくしました。
- 原文の文字サイズ、要約の有無による初期表示、取得範囲、通知、既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js、docs/specs/interaction-model.md

#### UTF-16の台帳で圧縮済みの解析結果と通常の文字列を正しく判定

- 圧縮結果のヘッダーを台帳の文字コードと区別して読みます。サイズ上限、壊れたヘッダーや文字列中のNULを拒否する検査は維持します。
- 根拠: mcs/core/ledger/artifact_content.py、mcs/patients/care_event_sources.py、mcs/patients/measurement_reader.py

#### 記録集中の判定で兼職を職種ごとに数える

- 空白と同じ職種の重複を除きます。平常時の職種が分からない場合は、従来どおり投稿数だけで判定します。
- 根拠: mcs/signals/signal_detectors.py、tests/signals/test_mcs_signals.py、docs/development/DEVELOPMENT.md

#### 投稿ごとの確認記録で、確認済みのカードが多いと読み取りが失敗する問題を修正

- カードの確認の照会を、同じ処理のほかの照会と同じく400件ずつに分けて行うようにしました。これまではこの照会だけが有効なカードの ID をすべて1つの条件に並べていました。
- 根拠: mcs/views/confirmation_view.py、tests/views/test_confirmation_view.py

#### 同じ会話の別の返信を担当や対応済みとして扱わない

- 担当登録時に表示されていた投稿と、確認時の表示履歴を個別に照合します。
- 電話などでの対応は対象の投稿にだけ反映し、その投稿の再通知を止めます。
- 根拠: mcs/notify/notify_urgent.py、mcs/views/confirmation_view.py、tests/notify/test_notify_urgent.py、tests/views/test_confirmation_view.py

#### 患者コンテキストの更新診断に旧形式の要約も反映

- 新旧の記録のうち最後に保存した時刻を使って、未更新の人数と待機時間を集計します。患者の更新順や要約の公開条件は変わりません。
- 根拠: mcs/ops/diagnostics/pipeline_doctor.py、tests/ops/test_pipeline_doctor.py

#### 長い投稿の別の箇所に既知の事実を重ねて記録する問題を修正

- 引用が分割位置をまたぐ場合は、引用の開始位置で元の事実を一度だけ記録します。原文から引用元を一つに絞れない場合は、分割後の文章だけを使って位置を決めません。
- 分割後の文章で新たに見つかった項目は、引き続き原文と照合します。利用モデル、処理の上限、走査の世代は変わりません。
- 根拠: mcs/patients/patient_context_plan.py、mcs/patients/patient_context_scan.py、tests/patients/test_context_scan_wire.py、tests/patients/test_context_contract_split.py

#### 患者の背景情報で、未確認の件数と0件を区別します

- 過去の履歴取得の記録と、返信を含む全履歴の取得を確認できたかを区別します。
- シグナルの判定が終わったか分からない場合や、一部の状態を読み取れない場合は、確認できた範囲を明示します。取得や解析の範囲、通知先、判定条件は変わりません。
- 根拠: mcs/notify/notify_views.py、mcs/patients/patient_context_status.py、mcs/views/patient_brief.py、tests/notify/test_patient_context_refresh_ui.py、tests/views/test_patient_brief.py、tests/views/local_chat_dom_checks.js、tests/views/test_local_chat.py

#### 患者コンテキストの再確認で対象のページと項目番号を維持

- 最後まで読み取れなかった範囲を記録し、その前のページで原文と照合できた項目は残します。
- 再確認には該当する範囲の補助要約だけを使います。原文との照合条件、利用モデル、費用の上限は変わりません。
- 根拠: mcs/patients/patient_context_scan.py、tests/patients/test_context_scan_wire.py

#### 確認項目や履歴の続きを読みながら、前の記録に戻れます

- 「今日」で種類を変えた後も絞り込み欄を操作できます。確認記録を読み取れない場合は取得失敗を示します。巡回対象の算出条件や、確認済みの記録の扱いは変わりません。
- 投稿・投稿者名の検索、依頼一覧、確認項目、履歴で続きを読み込む間はボタンに「読み込み中…」と表示します。連打による重複取得を防ぎ、権限や記録の取得範囲、通知、既読化は変更しません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/today.js、tests/views/local_chat_dom_checks.js

#### 連携薬局の台帳の既定値から特定の薬局名を外す

- SQLite は列の既定値を変更できないため、表を作り直して全行をそのまま写しています（migration 0023）。
- 利用者が付けた名前か既定値かの区別がつかないため、すでに入っている行の値は変更しません。
- 根拠: mcs/homecare/pharmacy/migrations/0023_backup_pharmacy_default.sql

#### 協力薬局名の設定を変更した後に、制度利用の新規登録で旧名が入る問題を修正

- 既定の協力薬局名を取得できなかった場合は、空欄で登録すると事業所の既定値が使われることを入力欄に表示します。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js

#### 事故報告で生年月日と似た別の日付をそのまま表示

- 日付の後ろに数字が続く場合は、一桁の日付の末尾かどうかを確認してから置き換えます。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation.py、tests/homecare/test_pharmacy_cooperation.py

#### 在宅協力薬局の文面の取り違えを防ぎ、事故報告はコピー前に確認

- 氏名や住所の空白・全角と半角の違い、生年月日の区切りや月日の先頭のゼロなど、表記が異なる場合も管理番号に置き換えます。管理番号がない場合は「対象患者」と表示します。元の記録は変わりません。
- 事故の記録を編集するときに別の患者へ付け替えることはできません。確認中に報告文が変わった場合はコピーを止めます。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_cooperation.py

#### 患者未確定のMCS投稿は種類を示し、原文の抜粋を折りたたんで表示

- 一覧で取得する抜粋はこれまでどおり先頭160文字までです。抜粋がない場合はその旨を表示します。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js

#### 協力薬局の記録を読み直す間も編集中の内容を保持

- 読み込み中に別の編集を始めた場合は、入力を残して再表示を保留します。直接連絡や事故・苦情の記録を続けて入力した場合も、前の保存結果で新しい入力欄を閉じません。
- 連携終了後は新しい代行案件の登録ボタンを無効にします。入力中に別の担当者が連携を終了した場合も、登録前に利用状態を確認して入力を残します。既存案件の編集は引き続きできます。
- 連携を再開するときは、連携終了日と終了理由が残っていれば、内容を確認して両方を空欄にするよう案内します。自動では消しません。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/homecare.js

#### 月次精算の一括確認中に操作者や対象月が変わったら停止

- 更新結果の案件番号と精算状態を照合します。精算済みの案件には、反映できない確認・請求ボタンを表示しません。
- 根拠: mcs/views/local_chat/pharmacy_cooperation.js

#### 協力薬局の精算と訪問実績から辞退・取消の案件を除外

- 支払後に取り消した案件も集計対象から外します。患者ごとの履歴には金額と支払済みの記録が残ります。精算済みのままの案件は引き続き集計します。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation.py

#### 開始手続きの取り込みで既定の協力薬局名を反映

- 後から協力薬局名を消した場合、次の取り込みで再入力しません。終了連絡だけを取り込む場合の扱いは変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation_import.py、mcs/homecare/pharmacy/pharmacy_cooperation.py

#### 協力薬局への返信で受諾の誤記を防ぎ、精算照合文の訪問日を修正

- 報告日や依頼日の日にちと精算月を組み合わせて、実際とは異なる日付を記載する問題を修正しました。訪問日時の欄に書かれた氏名や補足は照合文に写しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation_templates.py

#### 在宅台帳のバックアップ検査と患者の照合保留を整合

- 更新履歴に欠落や不一致がある台帳は日次バックアップに採用しません。
- スタンプの確定状態をスナップショットに反映する処理を共通化しました。
- 根拠: mcs/homecare/core/homecare_tables.py、mcs/homecare/core/homecare_store.py、mcs/core/local_backup.py、mcs/core/ledger/stamp_instance.py

#### ブラウザ版のSlackなど別のサイトのリンクから開いても白紙にならないようにします

- 別のサイトからの画面の移動（トップページと登録画面への通常のリンク）だけが対象です。データの読み取り、保存、画面の埋め込みなど、ほかの別サイトからの要求は従来どおり拒否します。
- この移動ではログイン中かどうかを調べず、セッションの延長もしません。端末の承認とTailscaleのアカウントの確認は従来どおり行います。
- Tailscaleの名前で開く常駐のケアボードだけが対象で、このMac上の一時URLの画面は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、tests/ops/test_tailnet_https.py、tests/views/test_local_chat.py

#### 一部の部屋だけを締め直してもほかの未確認を翌日に引き継ぐ

- 対象範囲を記録していない旧版では、最新の旧記録に残った未確認を使います。すでに確認した投稿を古い版から復活させません。
- 根拠: mcs/core/ledger_table_ddl.py、mcs/ops/commands/mcs_operations.py、mcs/ops/local_chat/local_chat_closing.py、mcs/views/closing_view.py、tests/views/test_closing_carryover.py

#### 訪問一覧の表示後に予定や担当が変わったら出力を中止

- 選択した日付、患者の範囲、担当の条件に合う訪問について、実施済みと中止を含めて訪問番号と版を照合します。件数が同じでも別の訪問に変わった場合は出力せず、出力記録も残しません。
- 訪問が多く照合内容が送信上限を超える場合は、担当か患者の範囲を絞ってください。患者名や連絡先など、訪問の版とは別に更新される項目は出力時点の台帳を使います。
- 根拠: mcs/homecare/core/homecare_outputs.py、mcs/views/local_chat/schedule.js

#### 患者の範囲を絞った横断新着集計から台帳全体の件数を除外

- 範囲を指定していない場合の台帳のお知らせや、日次の自動配信の対象は変わりません。
- 根拠: mcs/notify/notify_digest.py、tests/notify/test_notify_digest.py

#### 関係機関の登録結果を入力を残したまま確認できます

- 入力内容と一致する登録を選ぶと、元の患者の関係・期間・メモを残して紐付けの入力欄に戻ります。同じ内容が複数あるときはIDを選びます。患者への紐付けは別に確認します。
- 確認中に別の端末で同じ期間を登録した場合は、最新の機関と期間を読み直せます。紐付けと終了日の保存結果を確認できないときにも、台帳で確かめられます。
- 根拠: mcs/views/local_chat/organizations.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 在宅文書の種別・項目の共通契約の基盤を追加

- 文書の種別は モジュール名.文書名 の名前空間つきの符号で、項目はID・型（text/multiline/date/integer/number/boolean/choice/lines）・必須かどうかを持つ。重複した種別+版や項目ID、不正な型、未知の版・生成方式・項目は定義時・読取り時に拒む。
- 確定した文書は種別と版を記録し、読むときはその版の定義で読む約束事。項目の追加や型の変更は新しい版として登録し、登録済みの版は変えないため、雛形を直しても過去の確定文書の読み方は変わらない。
- 文書の対象は patient/encounter/period/facility/office の語彙を持つ型付き識別子で表し、初期は単一患者の文書だけを許可する。生成方式は rule（規則）・manual（人手）・llm_candidate（推論の候補）の3種類で、候補は永続化せず確定は人の操作という従来の区別を維持する。
- 職種モジュールの宣言への搭載（A03）と既存の薬局文書の移行（A04）は後続の課題で、この変更には含まない。
- 根拠: #1100、#1098

#### 文書の共通契約の検査を厳密化

- 患者識別子と版の検査を type() is int に統一し、True が患者IDや版1として通ることを防ぎます。
- 項目ID・種別・確認条件の符号は fullmatch で検査し、末尾の改行を含む識別子を拒否します。
- 日付は YYYY-MM-DD の形だけを受け付け、数値は nan・無限大を拒否します。read_instance の lines は複製を返し、呼出し元と参照を共有しません。
- 文書対象の検査で誤って渡された患者名などが例外の文に出ないようにし、subject 検査の段階と bundled 省略時の解約範囲を仕様文書に明記しました。
- 根拠: mcs/homecare/core/homecare_document_contract.py、tests/homecare/test_homecare_document_contract.py、docs/specs/homecare-document-contract.md、docs/specs/homecare-module-contract.md

#### 在宅文書の登録後に版や項目の定義が変わる問題を修正

- 種別、項目、選択肢、対象の宣言を登録時に固定します。版や患者IDの代わりに真偽値を指定した場合は受け付けません。
- 共通の文書契約に従い、日付はYYYY-MM-DD形式の実在する日付だけを受け付け、1行の項目には改行を許可しません。
- 根拠: mcs/homecare/core/homecare_document_contract.py、mcs/homecare/core/homecare_modules.py

#### 計画書や報告書で長い本文が次のページから始まる問題を修正

- 文字のある欄では、字下げと改行を保ちます。
- 単独のHTMLでも、印刷時の本文の幅と下書きの透かしの濃さを画面からの印刷に合わせました。
- 根拠: mcs/homecare/core/homecare_document_render.py、mcs/views/local_chat/homecare.css

#### 文書種別を職種モジュールの宣言に載せ、Registry で登録と解決を統一

- 職種モジュールは文書種別を homecare_document_contract.Schema の並び（documents）で宣言する。種別は モジュール名.文書名 の名前空間が強制され、スキーマでない値・名前空間の外の種別は宣言時に拒む。
- Registry は同梱の全モジュールの文書スキーマを1つの契約に載せて解決する。モジュールを無効にしても確定済み文書の種別と版の読み方は残り（データは消えない）、新しく書ける種別の一覧（describe）には有効なモジュールの種別だけが出る。
- 確定の条件（confirmation）が名指せる資格・役割は同梱モジュールの宣言にあるものだけで、未知のものを名指す宣言は登録時に拒む。未登録の種別・版の解決、重複した種別+版、構造の不正なスキーマはいずれも拒む。
- 文書の生成・確定・出力の経路（B系列）と既存の薬局文書の移行（A04・C01）は後続の課題で、この変更には含まない。
- 根拠: #1101、#1098

#### 文書の印刷レンダラを職種共通の core へ移動

- 本体は mcs/homecare/core/homecare_document_render.py。薬局の pharmacy_document.py は薄い re-export の互換経路になり、既存の呼出元は変えずに動く。
- レンダラの振る舞いは移動前後で同一: HTMLエスケープ・欠損の表示（未登録）・下書きの透かし・改行の保持・長文の扱いを試験で固定した。
- 確定版の表示値を現在設定で再計算しない契約（報告の凍結写し・計画書の digest 照合）は呼出側にあり、この移動では触れていない。
- 印刷の経路（画面内の印刷プレビュー）は JavaScript 側が fields の行から DOM を組み立てる従来どおりの形で、Python が生成する standalone HTML は別の利用者向け。両者の一本化は後続の課題の候補。
- 根拠: #1102、#1098

#### 書面の数値がゼロのときに未登録と表示する問題を修正

- 下書きと確定済みのどちらにも適用します。
- 根拠: mcs/homecare/core/homecare_document_render.py

#### 別の版のカナや薬価基準コードで異なる規格の薬が候補に出る問題を修正

- 版が異なっても医薬品コードが一致する品目の後発品の印は、従来どおり表示します。
- 根拠: mcs/medications/drug_catalog.py、tests/ops/test_drug_search_file.py

#### 薬剤の検索結果と投稿の薬剤候補からレセ電番号を削除

- 番号検索と照合、別の辞書の識別子は維持します。
- 根拠: mcs/views/local_chat/summary.js、mcs/notify/notify_drug_views.py

#### 処方入力で薬品候補を早く表示

- 日本語の変換中は検索しません。変換確定後に同じ入力が届いても、検索中や表示中の候補を破棄しません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、tests/views/local_chat_dom_checks.js

#### 薬品検索で括弧や空白を挟む数字を別の規格として扱う

- 全角表記、小数、3桁ごとの区切りも考慮します。品名の完全一致を優先し、その後の採用薬と使用履歴の順位は維持します。
- 根拠: mcs/medications/drug_catalog.py、tests/medications/test_drug_catalog.py

#### 処方入力で薬品名を検索するときの負荷を軽減

- 薬品名の照合と並べ替えを簡略化し、同名判定で表示文字列の正規化結果を再利用します。表示件数を超えた候補も同名判定に含めます。
- 根拠: mcs/medications/drug_catalog.py、mcs/homecare/pharmacy/pharmacy_drug_search.py

#### 薬の検索の「最近使った薬」に未来日の処方が数えられる問題を修正しました

- 90日の窓の下げる側（きょうを90日目とする開始日）は変わりません。
- 用法の候補側では同じ規則がすでに入っています（#1136）。採用薬の扱い・件数の数え方（処方単位・有効なものだけ）に変更はありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_drug_search.py、tests/homecare/test_pharmacy_drug_search.py

#### 以前の投稿や返信を冒頭から読めます

- 投稿の詳細と「今日」の巡回で以前の返信を表示するときも、読み込みを待つ間に移動した先を保ちます。取得に失敗し、そのまま待っていた場合は「もう一度読み込む」に移ります。
- 高さの限られた小さな画面でも、巡回の操作欄と表示した返信の先頭が重ならないようにしました。
- 投稿や返信の取得範囲、確認を記録できる条件、通知や既読の扱いは変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 緊急連絡先の同時編集で氏名と電話番号が混ざる問題を修正

- 片方の端末だけで変更した場合は、その内容を自動で入力欄に反映します。
- 根拠: mcs/views/local_chat/patient_profile.js、mcs/views/local_chat/homecare.js

#### 更新前に中断した空要約の修復結果を新しい世代で再利用する問題を修正

- 空要約の修復予約と候補の意味世代を照合し、両方が同じ旧世代なら通常の生成処理に戻します。世代が一致しない場合は再利用を保留します。
- 根拠: mcs/semantic/semantic_summary_stages.py、tests/semantic/test_empty_repair_generation.py

#### 端末を登録した直後に職員のログインを確かめます

- 同じ登録タブで新しいリンクを開くと、前の氏名とコードを消します。複数のコードや余分な指定を含むリンクは読み込みません。
- 登録を受け付けた後は入力したコードと氏名を消し、通信が途中で切れても登録を自動で繰り返しません。
- 登録コードは従来どおり発行から30分以内に1回だけ使えます。Tailscaleの本人確認、職員の権限、ほかの端末のログインに変更はありません。
- 根拠: mcs/views/local_chat/enroll.html、docs/guides/LOCAL_CHAT.md、tests/views/local_chat_dom_checks.js、tests/ingest/test_no_auto_write_path.py

#### 訪問エピソードの患者指定を照合し、作業期限の誤消去を防止

- 訪問だけを指定する検索と、空文字またはnullで期限を外す操作は引き続き利用できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 取り消した訪問への作業項目の追加や変更を防止

- 登録済みの作業項目と履歴はそのままです。訪問を元の予定に戻すと再び編集できます。訪問の完了後も、引き続き報告などの作業を記録できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_episodes.py、tests/homecare/test_pharmacy_episodes.py

#### 訪問エピソードの作業項目で意図しない担当変更を防止

- エピソードの更新、作業項目の更新と担当変更では、保存前に対象のIDが正の整数か確かめます。
- 根拠: mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 閲覧権限を失った部屋を搬出する統計からも除外する

- 患者ごとに分けられない日次締めの集計は、除外対象がいる場合は取得不可とします。元の台帳と通常の画面集計は変更しません。
- 根拠: mcs/ops/brain_export.py、mcs/views/mcs_stats.py、tests/ops/test_brain_export.py

#### 薬局の一覧で薬剤師が直した見込み日と計算日を区別

- 薬が切れる見込みを薬剤師が直した場合は、元の計算に使った薬の名前を補正日に結び付けません。
- 次回処方の見込み日を直した理由は一覧に追加しません。日付の計算と一覧の対象は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/views/local_chat/pharmacy.js

#### 搬出記録と保存先の種類が一致しなければ照合や撤回を止める

- 初回の搬出前に保存先の種類とパスを記録し、再送・照合・撤回・受領証の取込前に両方を確認します。
- 根拠: mcs/export/export_delivery.py、tests/export/test_c1_delivery.py

#### 旧形式の外部出力で受領確認待ちの状態を維持

- 出力先が異なる場合や、明示した送信方式が記録と異なる場合は引き続き拒否します。
- 根拠: mcs/ops/ext_contract.py、mcs/export/export_delivery.py

#### 複数の抽出処理が同じ投稿を確認するときの書き込み競合を減らす

- 本文が変わった場合や入力条件に結び付いた予約がある場合は、引き続き書き込み時に再判定します。期限が近づいた予約の延長には担当、期限、投稿、本文の一致が必要です。
- 競合を特定できた処理だけ、決められた工程名をエラーに添えます。投稿、ファイル名、SQL、例外本文は記録しません。
- 外部送信、取得範囲、通知、既読化、承認条件、モデル、費用上限は変わりません。
- 根拠: mcs/extract/llm/extract_llm_errors.py、mcs/llm/cloud_backlog_codes.py、tests/extract/llm/test_lane_slot_and_lock.py

#### 抽出段のスキーマ・プロンプト例・複数ターン修復・引用正規化・監視集計を世代 12 へ更新

- extract_schema.py / extract_validation_vocab.py / extract_field_validator.py / extract_evidence_checks.py: meds/symptoms/labs の subject/status に unknown（meds status に conditional）、meds/symptoms の negated に null を許可し、meds/symptoms/labs/requests で evidence を必須化。未確定属性は unverified=True のまま安全側で保持する。
- extract_evidence_checks.py / extract_field_validator.py / patient_context.py: 波ダッシュ・マイナス記号の畳み込み（dashes=True）と patient_context の表記正規化照合を有効化。
- extract_llm_prompts.py: 仕様文と例 1〜10 を検証器と完全整合させ、複数ターン修復用の _repair_followup() を追加。
- extract_llm_call_context.py / extract_llm_provider.py / extract_llm_engine.py: ローカル抽出の固定先頭を system メッセージに分離し、修復は同一スロット上で history=[初回user, 初回assistant] に続けて送信。
- extract_quality.py / extract_llm_engine.py: _ISSUE_KEYS と repair_issues 集計に ev_ambiguous・conflict・attr を独立キーとして追加。
- inference_version.py / extract_llm_source_contract.py / attachment_extraction.py / semantic_candidate.py: LLM_EXTRACT_VERSION=12、HOLD_EPOCH=3、GENERATION=2、MEANING_CONTRACT_VERSION=2 へ更新。
- 根拠: mcs/core/inference_version.py、mcs/extract/attachment_extraction.py、mcs/extract/llm/extract_evidence_checks.py、mcs/extract/llm/extract_field_validator.py、mcs/extract/llm/extract_llm_call_context.py、mcs/extract/llm/extract_llm_engine.py、mcs/extract/llm/extract_llm_prompts.py、mcs/extract/llm/extract_llm_provider.py、mcs/extract/llm/extract_llm_source_contract.py、mcs/extract/llm/extract_quality.py、mcs/extract/llm/extract_schema.py、mcs/extract/llm/extract_validation_vocab.py、mcs/patients/patient_context.py、mcs/semantic/semantic_candidate.py

#### 抽出で、直しようのない属性の不一致に修復の再問合せをしないように修正

- 検証器は、本文に無い引用、複数箇所に一致する引用、本文が明示する否定との矛盾、本文では確かめられない属性値を分けて記録します。属性値は従来と同じく保存結果の引用落ちの件数に数えます。
- 修復の起動条件から、本文で確かめられない属性値（主体・時期・状態・用量など、依頼の言い換えた内容や引用に無い宛先）だけの不一致を外しました。本文が明示する否定との矛盾と、言い換えた条件・期限は、これまでどおり修復を求めます。初回の出力で採用する内容、項目の未確認の印、件数は変わりません。
- 薬剤の主体が未記載のときの修復の指示から、選べない値 unknown を外しました。
- 修復の件数の集計で、複数箇所に一致する引用と否定の矛盾は、これまでどおり引用の不一致に数えます。
- 複数の投稿をまとめて抽出する経路でも同じ判定を使い、属性の不一致だけの項目はまとめて抽出した結果のまま採用し、1件ずつの抽出へ回しません。
- 引用の照合に、波ダッシュ「〜」とマイナス・ハイフン類の揺れを吸収する指定を用意しました。保存結果が変わるため既定では使わず、次の抽出世代で有効にします。
- 根拠: mcs/extract/llm/extract_evidence_checks.py、mcs/extract/llm/extract_field_validator.py、mcs/extract/llm/extract_quality.py、mcs/extract/llm/extract_llm_engine.py、mcs/extract/llm/extract_llm_runner.py、mcs/core/mcs_util.py、tests/extract/llm/test_repair_issue_classes.py

#### 長文の再分割後に抽出が失敗した位置を診断記録に残す

- 既存の failed_chunk 欄に半角数字の番号か、抽出処理が使うコロン区切りの番号を16文字以内で記録します。本文やモデルの応答はこの欄に保存しません。
- 根拠: mcs/extract/llm/extract_llm_errors.py、tests/extract/llm/test_extract_llm_storage.py

#### 抽出の修復が不要な場合も未確定の属性を監視集計に反映

- 既存の repair_issues 集計だけを修正します。抽出内容、保存形式、抽出世代、再問い合わせの条件は変わりません。
- 根拠: mcs/extract/llm/extract_llm_engine.py、mcs/extract/llm/extract_llm_runner.py、mcs/extract/llm/extract_quality.py

#### 一括抽出で回答の形式に問題があった件数を正しく集計

- 検証で回答を採用できず、項目ごとのエラーがない場合も repair_issues の structure に数えます。再試行の条件や保存する抽出内容は変わりません。
- 根拠: mcs/extract/llm/extract_llm_runner.py、tests/extract/llm/test_current_response_contract.py

#### アレルギー・状態の確認文言を職種に依存しない表現に変更

- 多職種展開に向けた core の職種中立性の監査（F1）で見つかった文言の修正。処方の画面を持たない職種でも正しい表現になります。
- 根拠: mcs/views/local_chat/clinical.js

#### 施設一覧を患者台帳の読み込み前に表示

- 入居者の画面を開いたときに台帳を読み込み、選択範囲内の患者を確認できた場合だけ新規の入居登録を有効にします。
- 根拠: mcs/views/local_chat/facilities.js、mcs/views/local_chat/facility_residents.js

#### 施設ボードで同名・同室の入居者を見分けやすく変更

- MCSの未連携や取得不足、未集計の表示は残しています。複数の投稿から選ぶときにも、同名・同室の場合は患者IDを確認できます。
- 根拠: mcs/views/local_chat/facilities.js

#### 施設ごとのボードと、施設一覧の確認項目・次の施設訪問を表示します

- 確認項目の件数は、入居者本人のMCSの部屋の未完了の項目から数えます。施設全体で使うグループの部屋の投稿は入居者の件数に含めません。
- 本人のMCSの部屋が2つある入居者で、一方の部屋を確認中か読み込めないときは、もう一方が0件でも「確認項目なし」とせず「未確定」と表示し、施設の未集計の人数に含めます。
- MCSの部屋が表示範囲の外にある入居者は、ボードに氏名を出さず人数だけを表示します。患者の範囲の絞り込みにも従います。
- 次の施設訪問は、今日以降で最も早い予定中の巡回です。巡回が登録されていなければ「予定なし」と表示します。ボードの上の次の施設訪問を押すと、その日の訪問の画面が開きます。
- ボードでは「確認項目あり」「緊急あり」とユニットで絞り込めます。絞り込みの人数は選んだユニットに合わせて変わり、件数を数えられない方は人数だけを示します。未集計の方がいるユニットには「確認項目なし」と表示しません。
- ボードから入居者の患者情報を開くと「（施設名）のボードへ戻る」ボタンが出て、戻ると施設・パネル・ユニット・絞り込み・スクロール位置が元に戻ります。URLには患者名も絞り込みも入れません。
- MCSの部屋が未連携の入居者の行には、患者情報の「登録内容」で対応付けると数えられることと、そこを開くボタンを表示します。日付の範囲の横にはMCSの集計時点を表示し、「取得不足」「未確認」の説明は該当する日があるときだけ出します。
- 確認項目の種類の名前を「今日の対応」・患者一覧の直近7日の変化・施設のボードでそろえました（宛先確認、依頼、処方期限、自分の投稿の反応、通知レベルの見直し、未完了のやり取り候補）。「今日の対応」の種類の絞り込みと項目名も、この名前に変わります。
- 統計の「開いているシグナル」は「見直しの候補（シグナル）」になり、行の名前は「開いている候補」になります。読めない記録があるときの「集計不可（読めない記録あり）」と、取得していないときの「未取得」の区別は変わりません。
- ボードは読み取り専用です。台帳・既読・通知・承認条件に変更はありません。施設のない事業所の画面は変わりません。
- 根拠: mcs/views/facility_board.py、mcs/views/patient_board.py、mcs/ops/mcs_local_chat.py、mcs/homecare/core/homecare_facilities.py、mcs/views/local_chat/facilities.js、mcs/views/local_chat/homecare.css、tests/views/test_facility_board.py、tests/homecare/test_homecare_facilities.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md、mcs/views/local_chat_vocabulary.py、mcs/views/followup_items.py、mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/statistics.js、docs/specs/local-chat-vocabulary.md、tests/views/test_followup_items.py

#### 施設の入居者数と今後の入居予定を分けて表示

- 退去の確認画面では、入居予定の居室と現在の居室を区別します。
- 最終日を登録済みの入居情報を変更するときは、確認画面にその日付も表示します。
- 根拠: mcs/views/local_chat/facilities.js、mcs/views/local_chat/facility_residents.js

#### 施設ボードで取得を確認できない日付を表示

- 確認項目が未集計で投稿の取得も不完全な場合は、取得不足も表示します。
- 根拠: mcs/views/local_chat/facilities.js、mcs/views/local_chat/homecare.js

#### MCSの部屋が未連携でも施設ボードに次回訪問日を表示

- 当日以降の予定から最も早い日を表示します。過去の予定や中止済みの訪問は除きます。未連携の部屋の確認項目は引き続き未集計です。
- 根拠: mcs/views/facility_board.py、mcs/views/patient_board.py

#### 施設ボードで複数の個人用の部屋と訪問予定を区別

- 別々の部屋の投稿を選ぶときはMCS IDを表示します。閲覧範囲外や保留中の部屋、施設全体の共有ルームは個人の集計に加えません。
- 根拠: mcs/views/facility_board.py、mcs/views/patient_board.py、mcs/views/local_chat/homecare.js

#### 転居当日に旧施設とユニットの利用を終了できるように修正

- 転居先と、現在または将来の入居がある施設やユニットは引き続き利用を終了できません。
- 根拠: mcs/homecare/core/homecare_facilities.py

#### 転居日の訪問を新しい入居先の予定表だけに掲載

- 施設・ユニットの絞り込み、入居者数、巡回候補、訪問先、施設別の集計にも同じ規則を使います。次の入居が始まっていない場合、退居日は従来どおり入居期間に含みます。
- 根拠: mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_recipient_schedules.py、mcs/homecare/core/homecare_rounds.py、mcs/views/office_report_homecare.py

#### 添付が多い投稿でも一覧をまとめて保存

- 一覧が空の場合と投稿が削除された場合には、すべての添付を取り下げます。通知と既読化の条件は変わりません。
- 根拠: mcs/core/ledger/ledger_capture.py

#### ケアボードの1日締めで送り先の受付フォルダーがないときは操作を受け付けない

- 締めの依頼（ops.daily_close）は data/cmd の処理でだけ実行され、data/cmd_int の処理は受け付けません。締めの確認・確定の事前検査を、依頼の受付と通知の取消と同じ data/cmd の検査にそろえました。
- 巡回の確認記録の送り先（data/cmd_int があればそこ、なければ data/cmd）と、締めの履歴・前日の持ち越しの読取りの検査は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_closing.py、mcs/ops/local_chat/local_chat_rounds.py

#### 患者概要の過去の送信先を確認できない場合は処理を保留

- 初回の解析と品質修正で送信先が一致することを、復旧時にも確認します。
- 通常の解析でも復旧時でも、確認できない送信先の情報をエラーの詳細に含めません。
- 根拠: mcs/llm/cloud_inference.py、mcs/patients/patient_context_refresh_work.py

#### 操作受付や復元同意の中断時にも実行ロックを解放

- 復元同意の待機中に受け付ける操作、承認条件、通知の順序は変わりません。定期収集にロックを譲った後は、従来どおりプログラムや台帳の入れ替え、復元の保留状態を確認します。
- 根拠: mcs/ingest/run_command_modes.py

#### 動作診断がゲートウェイ再起動の記録を UTF-8 の JSON としてだけ読む

- 読取りを共通の safe_io.read_json_nofollow にそろえました。リンクを辿らない読取りと 8192 バイトの上限、読めないときに「不明」とする扱いは変わりません。先頭に BOM の付いた UTF-8 の記録も「不明」になります。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py

#### 閲覧できないスレッドの返信を返信先に指定したときの応答を統一

- 返信を返信先に指定した場合、その返信が属するスレッドを閲覧できる職員には、従来どおり返信先の入力エラーを返します。
- スレッドを閲覧できない職員には、存在しない投稿やアーカイブ済みの投稿と同じ応答を返します。
- 返信が属するスレッドの親投稿がアーカイブ済みの場合も、閲覧できる職員を含めて「見つからない」を返します。更新・スタンプ・詳細表示など、既存の返信の参照と同じ扱いです。
- 根拠: mcs/homecare/core/homecare_messages.py

#### 親投稿と公開範囲が一致する返信だけを表示

- 投稿を参照・更新するときは、親投稿の現在の宛先とプロジェクトの範囲を確認します。親投稿と返信のチャンネルまたはプロジェクトが違う場合は、その返信を除外します。
- 一覧では投稿と返信の関連情報をまとめて取得し、表示する返信から件数と自分宛てのメンションを集計します。
- 返信や通知先、閲覧できるプロジェクトが多い場合も、一覧の表示や通知の一括既読でデータベースの引数上限を超えないようにしました。表示件数や一括既読の上限は変わりません。
- タスク一覧の参照元は、一覧で必要な投稿IDから直接検索します。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_tasks.py、mcs/homecare/core/homecare_store.py

#### 在宅業務の権限確認と保存失敗時の取り消しを修正

- 職員の有効状態と管理者権限の確認を共通化しました。設定更新、メッセージのアーカイブとも、職員IDが不正な場合はデータを変更する前に操作を止めます。
- 設定ごとの権限、常駐環境での操作条件、変更理由と監査記録の要件は変わりません。
- 保存の確定時に制約違反などが起きても未確定の更新を取り消し、次の操作に持ち越さないようにしました。データベースがすでに取り消した場合は、元のエラーを保ちます。
- メッセージ、タスク、通知、薬局連携などの参照IDが台帳の整数範囲を超える場合は、入力エラーとして扱います。
- メッセージとタスクの更新では、公開範囲や操作ごとの権限を確認した後で、保存済みの版とのずれを伝える順序を統一しました。
- メッセージとタスクのページ送りで、続きの位置を示すIDが台帳の範囲を超える場合は入力エラーとして扱います。従来のID指定と表示順は維持しています。
- 根拠: mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_tasks.py

#### 一度に多くの投稿を取り込んだときの保存エラーを修正

- 投稿IDをまとめて渡し、投稿とその直接の返信を既存の索引で読み取ります。初回取り込みと新着の境界、通知の期限、同じ投稿への重複通知を防ぐ条件は維持しています。
- 根拠: mcs/core/ledger/ledger_capture.py、mcs/core/ledger/ledger_semantic_sources.py、mcs/core/initial_import_state.py

#### 通知の送信処理が重なっても新しい送信記録を保持

- 保留と再登録のどちらかでエラーが起きた場合は、両方を取り消し、それ以前の更新を残します。
- 最新の送信記録を確認してから保留理由を書き込みます。送信済みの通知や送信結果が不明な通知は再登録しません。
- 分割した本文の送信前後と受理の確定時、再試行や延期を記録するときに、本文、対象、送信経路、試行回数、進捗が同じかを確認します。進捗の保存形式、送信先、再試行の間隔は変わりません。
- 定期要約からアーカイブ済みの対象を除くとき、通知を停止するとき、カードとテキストの送信を切り替えるときにも、ほかの処理が更新した通知を保護します。
- カード送信の準備に失敗した場合は、受理済みの通知や別の処理で送信内容を確定した通知を再試行待ちに戻しません。単独の通知と複数件の通知で同じ条件を使います。
- 根拠: mcs/notify/notify_flush.py、mcs/notify/notify_flush_progress.py、mcs/core/notify_outbox_contract.py、mcs/core/ledger/ledger_outbox.py、mcs/notify/notify_cards.py、mcs/notify/notify_event_format.py

#### 自動更新のバックアップ確認記録の作成に失敗したときにファイルを開いたまま残さない

- 記録ファイルを開いた直後の書込み準備が失敗した場合に、ファイル記述子が閉じられずに残っていました。共通の safe_io.fdopen_owned を使い、失敗時は必ず閉じるようにしました。
- 根拠: mcs/ops/update/release_auto_backup.py

#### 常駐の抽出処理が異常終了したときも台帳を閉じる

- 解放に失敗したロックのファイル番号を再利用して、別のファイルを閉じることを防ぎます。
- 新着、承認済みの過去分、意味解析、患者概況の更新に時間を割り当てる処理を整理しました。処理の優先順、抽出する範囲、モデル、同時実行数、保存条件は変わりません。
- 根拠: mcs/extract/llm/extract_llm_resident.py

#### 自動更新の待機中に対象や同意が変わった場合は処理を保留

- ほかの処理が更新を完了した場合も、同じ処理を繰り返さずに終了します。自動更新を有効にする条件は変わりません。
- 確認中に必要なサービスが増減したり、種類や常駐プロセスが変わったりした場合は、更新の完了を保留します。起動時のプログラムや動作環境も照合し、起動記録の形式が不正な場合は保留の理由を返します。
- 根拠: mcs/ops/update/release_runtime_proof.py

#### 対象や作成時刻を確認できない解析ジョブを退役候補から除外

- 保存内容がテキスト以外の形式や容量上限を超える場合も、実行時の条件に合わせて一覧から外します。表示件数を超える候補があるか分かった時点で、一覧の読み取りを止めます。
- 解析の進捗は対象の投稿をまとめて照合します。人による確認、理由、対象の照合、経過日数、実行回数の条件は維持しています。
- 根拠: mcs/ops/commands/job_cli.py、mcs/ops/commands/operation_contract.py、mcs/ops/commands/mcs_operations.py

#### 同時編集時も本文と更新履歴を同じ時点で照合

- 1件の投稿を照合する場合も、一括照合と同じ方法で本文と履歴番号を一緒に取得します。更新履歴の表がない古いデータでは、投稿が見つからない場合と履歴を確認できない場合を引き続き区別します。
- 根拠: mcs/core/inference_dependency_loss.py

#### 台帳や訪問予定の入力欄をキーボードで移るときも見える位置に保つ

- 文字の大きさや画面の向きで見出しや下部メニューの高さが変わると、移動先が見えるようスクロール位置を調整します。
- 横に広い画面で台帳を開いたときは、目次の高さも考慮します。選択中の患者、入力内容、保存条件は変わりません。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/mcs.css、docs/specs/interaction-model.md

#### 一覧にないルームで404が約1日続いたら、人の確認待ちとして巡回から外す

- ルームのアーカイブ、患者のアーカイブ、過去の投稿やファイルの削除は行いません。取得済みの範囲（カバレッジ）も進めません。
- 確認待ちの間はそのルームへの取得要求を送らないため、404 の取得エラーも記録されません。未取得であることは frontier_review で確認できます。
- 確認待ちを人が手動で解除する操作はありません。MCSでルームを見られる状態に戻すと、一覧への再表示で自動的に解除されます。
- 障害からの復帰直後など、MCSの一覧を正しく取れなかった回は途中の回数だけを数え直し、すでに確認待ちに入ったルームはそのまま確認待ちに残します。
- 根拠: mcs/ingest/frontier_retry.py、mcs/ingest/health_report.py、tests/ingest/test_walk_tick_cap.py

#### 一覧にないルームで二つの取得先が404を返し続けるときの巡回間隔を調整

- 過去の投稿やファイルは削除せず、患者をアーカイブしません。未読取得、停止後の取り戻し、別途進む履歴の取込や再照合、通知と既読化の条件は変わりません。
- 一覧全体が空の場合、片方だけの失敗、途中のページの失敗、403や429など別の応答では待機を開始しません。前の観測から12時間以上空いた場合も回数を引き継ぎません。
- 根拠: mcs/ingest/frontier_retry.py、mcs/ingest/collection_stages.py、mcs/ingest/run_check.py、mcs/ingest/health_report.py、tests/ingest/test_walk_tick_cap.py

#### 一覧に戻った部屋の確認待ちをその場で解除する

- 通常の未読一覧と部屋一覧のどちらで復帰しても対象の部屋だけを解除します。人による確認が必要なほかの部屋はそのまま残します。
- 根拠: mcs/ingest/frontier_retry.py、mcs/ingest/collection_stages.py、mcs/ingest/job_ops.py、tests/ingest/test_walk_tick_cap.py

#### 巡回の対象が切り替わっても再試行待ちのルームを未完了として表示

- 人の確認待ちは、ルームが一覧や未読に戻るか、患者がアーカイブされるまで保持します。再試行の間隔と回数は変わりません。
- 根拠: mcs/ingest/frontier_retry.py、tests/ingest/test_walk_tick_cap.py

#### 障害復旧時に一覧へ戻ったルームの巡回を再開

- 新着確認と履歴補完の片方だけを行う回でも、一覧に戻ったルームの確認待ちを解除します。一覧を確認できないときや、一覧に戻っていないルームの確認待ちは維持します。
- 根拠: mcs/ingest/frontier_retry.py、tests/ingest/test_walk_tick_cap.py

#### 復旧時も確認待ちの部屋を稼働状況に表示

- 一覧に戻った部屋とアーカイブされた患者を除いて、確認待ちを frontier_review に引き継ぎます。取得対象や既読化の条件は変わりません。
- 根拠: mcs/ingest/frontier_retry.py、mcs/ingest/run_check.py

#### gatewayの再起動試行記録を30日で整理する

- 削除は再起動の補助処理が排他ロックを持っている間だけ行い、シンボリックリンクや他の名前のファイルは対象にしません。
- 根拠: deployment/recovery/mcs_recovery_gateway.py

#### 時間切れで取得を始められなかった回は前回の未読収集時刻を維持

- 取得を終えた後に別の処理が時間切れになった場合は、従来どおり今回の未読収集時刻を記録します。
- 根拠: mcs/ingest/health_report.py、tests/ingest/test_run_check_health.py

#### 人の判断を1日以上待っている通知を、新しい不具合と分けて稼働状態に表示

- 経過時間は、パートは最後の更新時刻（無ければ送信の作成時刻）、保留中の送信は保留した時刻から数えます。時刻が読めないものは新しい不具合として扱います。
- notify.held、notify.incomplete_parts の件数は従来どおりすべてを数えます。notification_held と notification_parts_incomplete の理由コードは、24時間未満のものがあるときだけ付きます。
- 健全性の監視（health_watch）も同じ規則で、24時間以上の人の判断待ちだけでは劣化にしません。
- 根拠: mcs/notify/notify_delivery_health.py、mcs/ingest/health_report.py、mcs/ingest/health_watch.py、mcs/core/runtime/health_policy.py、tests/notify/test_incomplete_part_health.py、tests/ingest/test_run_check_health.py

#### 未読収集に失敗した後も未完了と要確認の一覧を維持

- 今回確認できなかった未完了の一覧、再試行待ち、要確認のルームには前回の記録を使います。未読収集を再開すると新しい結果に更新します。
- 初回に未読を取得しない処理だけを実行した場合も、収集を未完了とします。
- 根拠: mcs/ingest/health_report.py、tests/ingest/test_run_check_health.py

#### 新着確認、取込、再照合でもHTTPエラーの種類を判別

- 履歴補完を含む4経路のエラーにリクエスト先や応答本文を含めません。取得範囲・再試行・通知・既読化の条件は変わりません。
- 根拠: mcs/core/mcs_contract.py、mcs/ingest/collection_stages.py、mcs/ingest/job_ops.py、tests/ingest/test_job_reasons_ingest.py

#### 休日準備の期間を変えると前の一覧が消えるように修正

- 期間を変更する前に始めた読み込みが後から完了しても、その結果やエラーは表示しません。
- 根拠: mcs/views/local_chat/pharmacy.js

#### バックアップの時間切れで在宅台帳の添付一覧の再作成を中断

- 途中まで読み取った一覧で既存の一覧を上書きしません。バックアップの保存形式と保存世代数は変わりません。
- 根拠: mcs/core/local_backup.py、tests/core/test_local_backup_homecare.py

#### 在宅台帳のバックアップで添付一覧が壊れたときに必要なファイルを保護

- 添付一覧の検査用にチェックサムを記録します。台帳本体と添付ファイルの保存形式は変わりません。
- 根拠: mcs/core/local_backup.py

#### 事業所の範囲を絞ったときに患者ごとの処方や記録を照合する

- 処方を新しく入力したとき、訂正するとき、過去の処方を写したときも、確認画面を出す前に対象患者と参照元を照合します。
- MCSの部屋を確認できなかった場合は、投稿と一緒に患者名や生年月日を返しません。添付の読込み中に紐付けが解除された場合は、閲覧記録を残す前に照合し直します。
- 事業所を絞らずに使う場合や、患者の紐付けを確認する操作の権限は変わりません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_files.py、mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_patient_scope_guard.py、tests/homecare/test_pharmacy_episode_assignments.py、tests/views/test_patient_channels.py

#### 在宅文書の版・対象・数値の検査をそろえる

- 整数以外の版と未登録の版を区別します。整数は浮動小数点数へ変換せずに扱います。
- 根拠: mcs/homecare/core/homecare_document_contract.py、tests/homecare/test_homecare_document_contract.py、docs/specs/homecare-document-contract.md

#### ファイル保存の空き容量判定と期限超過タスク集計、関係機関の入力のずれを修正

- ファイルの空き容量確認と実体保存を書込みトランザクション内で行うため、同時登録では後の要求が先の保存で減った空き容量を見て判定します。通常の登録では、入力検査と形式変換は従来どおりロック取得前に行います。
- 統計の期限超過はタスク一覧と同じ条件を使い、事業所の日付と時刻を1回の取得で判定します。時刻指定のない当日期限は従来どおり期限超過に含めません。
- 月の実績では職員名と「未定」の表示が重なったとき職員IDを添え、担当なしと職員の件数を分けて保持します。
- 有効期限またはアイドル期限を過ぎたセッションは、個別失効で対象なしとなり、成功の監査記録を残しません。
- 関係機関の種別に文字列以外を送った場合は、入力エラーとして拒否します。
- 関係機関と担当者の更新では、保存済みの電話番号・FAX番号を変えない限り旧形式のまま保持し、新しく入力した番号だけ現行形式で検査します。
- 適用済み移行SQLの照合は毎回読んだ実際の内容からハッシュを計算します。解析済みSQLは内容のハッシュが同じときだけ再利用し、名前・更新時刻・大きさを揃えた差し替えをキャッシュだけで通しません。
- 関係機関の登録で協力薬局名を空欄にしたまま新しく保存すると、設定の「既定の協力薬局名」が入ります。入力フォームにも既定の名前が最初に表示され、消せば空欄のまま登録できます。
- 根拠: mcs/homecare/core/homecare_devices.py、mcs/homecare/core/homecare_files.py、mcs/homecare/core/homecare_monthly.py、mcs/homecare/core/homecare_organizations.py、mcs/homecare/core/homecare_stats.py、mcs/homecare/core/homecare_store.py、tests/homecare/test_staff_sessions.py、tests/homecare/test_homecare_files.py、tests/homecare/test_homecare_monthly.py、tests/homecare/test_homecare_organizations.py、tests/homecare/test_homecare_stats.py、tests/homecare/test_homecare_store.py、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/notifications.js

#### 日次バックアップで破損した添付を再保存

- 添付機能の導入前の台帳は添付なしとして扱います。添付一覧に不正な値や同じファイルのサイズの食い違いがある場合は、不要になったファイルの削除を保留します。
- 根拠: mcs/core/local_backup.py、mcs/ops/mcs_local_backup.py

#### 添付の登録前にケアボードの定期整理でエラーが出る問題を修正

- 保存先のフォルダがシンボリックリンクの場合は、リンク先のファイルを削除せずに整理を中止します。
- 根拠: mcs/homecare/core/homecare_files.py

#### ケアボードの添付ファイルのバックアップ漏れと破損時の誤表示を修正

- 日次バックアップを作成した際、添付のコピーが失敗したり時間切れになったりした場合は、処理結果に記録します。
- 圧縮バックアップが途中で切れていて添付一覧を再作成できない場合は、添付の削除を見送ります。
- 根拠: mcs/core/local_backup.py、mcs/homecare/core/homecare_files.py、mcs/ops/mcs_local_backup.py

#### 予定の変更履歴の読み込みで、不正な続き位置を他の一覧と同じ入力エラーにする

- 履歴の3つの読取りが、訪問一覧などと同じ続き位置の確認（0以上10億以下の整数）を使うようにしました。応答のキー（items・more・offset）は変わりません。
- 続き位置を省いたときは、これまでどおり先頭から読みます。空の値（offset=）は先頭扱いではなく入力エラーになります。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_records.py、tests/homecare/test_homecare_history.py

#### 移行履歴が欠けた台帳の復元を防止

- 暗号化バックアップと共通の方法で、適用順、ファイル名、内容のハッシュを照合します。この版で扱える古い台帳は引き続き復元できます。
- 根拠: mcs/core/local_backup.py、mcs/homecare/core/homecare_store.py、mcs/ops/backup/backup_evidence.py

#### 在宅業務の内部処理で、整数範囲を超える ID が例外で止まる問題を修正

- ID の確認を、型だけを見る判定から、入口の ID 確認と同じ共通の判定（1以上で SQLite の整数範囲内）にそろえました。対象は訪問・訪問の繰り返し予定・予定表の受け渡し・訪問メモ・お知らせの確認取消・担当者会議・部屋の紐づけ・担当範囲・職員の端末登録・提案・病名とアレルギーと居住先の一覧・処方・薬の出所・薬歴・ケアプラン・回数の例外と集計・連携先・保険の各処理です。
- API の入力の values に入れて送る ID では、0 や負の値の扱いが変わります。訪問の繰り返し予定の患者と担当者、処方の複製元、予定表の受け渡しの宛先は not_found ではなく invalid_fields になります。ケアプランの作成で患者 ID が 0 や負の値のときは、保存失敗（storage_unavailable）ではなく invalid_fields になります。
- 内部の関数を直接呼んだ場合は、さらに次の扱いが変わります。訪問メモの追加・お知らせの確認取消・処方の取消の置き換え先・薬の出所の統合は not_found ではなく invalid_fields、提案の作成はデータベースの制約エラーではなく invalid_fields、訪問回数の集計は0件の結果ではなく invalid_fields になります。
- 関係機関の担当者の登録と患者との紐づけ、ファイル、訪問ルートの担当者、キーパーソンの並べ替え、タスクのチェック項目の ID も同じ判定にそろえました。0 や負の値は入力エラーになります。
- 応答のキーとエラーコードの種類、権限の確認の順序は変わりません。
- 根拠: mcs/homecare/core/、mcs/homecare/pharmacy/、tests/homecare/test_homecare_id_range.py

#### 在宅協力薬局のMCS取込を、有効なモジュールの取込みの宣言から起動するように整理

- 取込み（importers）を宣言したモジュールは api.run_importer を持つ。持たない宣言は登録時に拒む。薬局は pharmacy.cooperation_import を在宅協力薬局のMCS取込へ渡す。
- この段階（#1019 段階1）では、有効なモジュール全体で取込みは1つまでとし、2つ目は登録時に拒む。複数の取込みの結果の形と件数の配分は次の段階で決める。
- 取込みを宣言したモジュールが有効でない構成では何も呼ばず、従来の理由 pharmacy_module_disabled で飛ばす。
- 根拠: #1019、mcs/ingest/run_derive.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 不正な事業所設定を見分けて個別に修正

- 設定をまだ保存していない場合は従来どおり空き容量500 MB、保持期間30日です。設定ごとに項目名と入力欄をまとめ、無効な値からの変更を確認画面と履歴で区別します。
- 根拠: mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_files.py、mcs/views/local_chat/settings.js

#### 在宅台帳のバックアップで移行履歴と照合対象の表の有無を確認

- 照合対象の各表について、作成時の移行番号と台帳の移行履歴を照らし合わせます。目録の行数や移行番号に真偽値や小数が記録されている場合も照合に失敗します。
- 根拠: mcs/ops/backup/backup_evidence.py

#### 在宅ケアの設定に誤りがあるときに薬局の機能が有効になる問題を修正

- 手動起動時に --homecare-module で指定したモジュールは、その起動に限り設定ファイルより優先されます。保存済みの台帳には変更を加えません。
- 根拠: mcs/core/mcs_config.py、mcs/homecare/homecare_catalog.py、tests/homecare/test_homecare_modules.py

#### 統計と予定チェックの薬局部分を薬局モジュールの宣言から読むように整理

- モジュールの宣言に統計の寄与（statistics）の口を追加した。薬局は pharmacy_statistics.py に、事業所の件数（協力薬局の登録と依頼）、台帳の統計の保険未登録と記録・報告書・計画書の下書き、事業所レポートの処方箋・訪問記録と報告書・協力薬局の節と、患者・予定・職員別の節の薬局部分を置く。
- 統計は従来どおり台帳にある表で答えるため、有効・無効を問わず同梱の全モジュールに尋ねる。統計のキーは従来の名前のままで、共通部分や別のモジュールと同じキーを出すと集約が拒む。
- モジュールの宣言に予定チェックの種別の表示名（check_rules）の口を追加した。種別は従来の綴り（pharmacy_ で始まる）のまま変えず、モジュール名と下線で始まらない宣言を登録時に拒む。画面はこの宣言から表示名を、薬局の画面スクリプトから説明文と注記を出す。
- 事業所レポートの訪問の節の定期・緊急の数え方と、記録の対象にする訪問の種類の絞り込みは、まだ共通部分に薬局の種類名を直接持つ（#1025 の残り）。
- 根拠: #1025、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_statistics.py、mcs/homecare/core/homecare_stats.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/homecare/pharmacy/pharmacy_statistics.py、mcs/views/office_report_homecare.py、mcs/ops/local_chat/local_chat_system.py、mcs/views/local_chat/schedule_checks.js、mcs/views/local_chat/pharmacy.js

#### 通知の再通知・スヌーズ・監査ログと照合スコープの境界を修正

- 通知の検索は入力文字をそのままの意味で扱います。`%`・`_`・`\` を含む語で探しても、それらが特別なワイルドカードとして働くことはありません。
- 後で再通知の配信は、まだ一度も届いていない世代を再送中の世代より先に届けます。再通知の確認（到着確認）は、実際に画面へ届いた世代だけを消費します。別の画面で再スヌーズされた直後に古い確認が届いても、新しい世代は消えずに予定どおり再通知されます。
- 緊急投稿・依頼の再通知は、配信のトランザクションの中で受取人ごとに未開封・未非表示・未スヌーズを確かめ直します。対象の選定後に開封・非表示・スヌーズされた職員には届きません。
- システム通知の配信先となる管理者の一覧は、配信と同じ書込みトランザクションの中で読み取ります。
- アーカイブされた連絡（スレッドの親・返信のどちらでも）に紐づく通知は、手動で一覧に戻せなくなりました。連絡が画面から外れたあと通知だけが復活することはありません。
- 監査ログの期間指定は、終了日にカレンダー上の最大日付（9999-12-31）を指定しても正しく動きます。種類の前方一致（末尾が `.`）は文字どおりの一致となり、`%` や `_` を含む指定で意図しない種類が混ざることはありません。
- 監査・出力・端末の各タブの続きのページは、最初のページを開いた時点の行で区切られます。ページをめくっている間に新しい行が記録されても、同じ行が二度出たり行が抜けたりしません。
- 患者の画面は、起動スコープに入っていないグループ部屋の入居者数を返しません。ほかの入居者に関する集計がスコープ外の部屋から漏れることはありません。スコープ内の部屋は従来どおり表示されます。
- 職員の退職準備（残っている訪問・タスク等の集計）は管理者だけが読めます。
- 保存済みの回答（二重登録防止の仕組み）が再生されるのは、画面の起動スコープが登録時のスコープを覆っている間だけです。スコープが縮んだあとの再生は拒否され、登録がもう一度実行されることもありません。
- シグナル却下の下書きで、キーに文字列以外の値が渡された場合は不正な入力として400で案内されます。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_write_requests.py、mcs/ops/local_chat/local_chat_notifications.py、tests/homecare/test_homecare_notifications.py、tests/homecare/test_homecare_history.py、tests/homecare/test_homecare_write_requests.py、tests/homecare/test_patient_channel_scope.py、tests/ops/test_local_chat_notification_feedback.py

#### 訪問の予定案で、見送った訪問先を次の出発点にする問題を修正

- 出発地を指定しない場合は、これまでどおり患者を追加した順に予定を組みます。
- 根拠: mcs/homecare/core/homecare_proposals.py、tests/homecare/test_homecare_proposals.py

#### 共有PCの利用時刻とタスクの締切判定・一覧ページングのずれを修正

- 共有PC・個人の両方で、最終利用時刻は保存済みの値より前に戻りません。操作が重なったときは、保存された新しい方のアイドル期限が回答に使われます。
- タスクの日付と時刻は1回の時刻取得から作られるため、期限時刻の前後の判定がずれません。
- 期限超過（未割当）の通知は、通知を保存するのと同じトランザクションで対象を選び直すため、直前に割り当てられたり完了したタスクを対応待ちとして知らせません。なお通知がないときは、ほかの書込みを待たずに処理を終える従来の動作を保っています。
- タスク一覧の続きを読む位置には最初のページの基準時刻が記録され、ページをまたいで同じ順位づけで読み進められます。
- 設定の変更で値のキーを省略した要求は不正な入力として拒否され、保存済みの値が消えることはありません。値を null にした明示の消去は従来どおり使えます。整数の上限を超える巨大な値は、画面のエラーではなく不正な入力として案内されます。
- 根拠: mcs/homecare/core/homecare_sessions.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_tasks.py、tests/homecare/test_staff_sessions.py、tests/homecare/test_homecare_settings.py、tests/homecare/test_homecare_notifications.py

#### 在宅ケアの設定更新で版番号と設定名の検証を修正

- 設定の初期値は版番号0として扱い、保存済みの設定と同様に整数の版番号が一致する場合だけ更新します。
- 根拠: mcs/homecare/core/homecare_settings.py、tests/homecare/test_homecare_settings.py

#### 保存済みの事業所設定が不正なときに予定表へ職員名が出る問題を修正

- 保存済みの値を読み出すときも、書き込み時と同じ型・範囲の条件を確認します。条件に合わない値は未取得として扱い、保存データは書き換えません。設定を修正したときは変更前の値を監査記録に残します。
- 根拠: mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_series.py、tests/homecare/test_homecare_settings.py

#### 在宅台帳の設定とエラーコードを各モジュールの宣言から読むように整理

- モジュールの宣言に設定（settings）とエラーコード（errors）の口を追加した。設定のキーはモジュール名とピリオドで始まらないと登録時に拒む。エラーコードは従来の文字列のまま宣言し、2つのモジュールが同じコードを宣言すると拒む。
- 無効にしたモジュールの設定キーは従来どおり module_disabled で拒み、その過去の変更履歴には従来どおり日本語の項目名が出る（同梱の全モジュールの宣言を registry が持つ）。
- 共通部分は homecare_catalog を import しない。
- 根拠: #1017、#1025、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_api.py、mcs/homecare/homecare_catalog.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/homecare/pharmacy/pharmacy_settings.py

#### 事業所の無効な設定を未設定に戻せるように修正

- 未設定に戻す操作にも管理者権限、変更内容の確認、理由の入力が必要です。
- 根拠: mcs/views/local_chat/settings.js、tests/views/local_chat_dom_checks.js

#### 訪問の実際の開始・終了時刻を画面で入れて表示できるようにする

- 欄は状態が「実施」のときだけ出ます。空欄のままでも保存でき、予定の開始時刻は変わりません。実施以外の状態で保存するときは実際の時刻を送りません（サーバーが消します）。
- 終了だけを入れたとき、印がないのに終了が開始と同じか前のとき、印があるのに終了が開始より後のときは送らずに、欄の横に理由を出します。
- 確認の画面では、実施として記録するときに実際の時刻を出し、空欄なら「未入力」と出します。実施から予定・中止に戻すときは、入れてある実際の時刻も消えることを出します。
- 一覧とカードには入力があるときだけ出します。終了が空欄なら「実際 23:40〜（終了は未入力）」、終了が翌日なら終了の前に「翌」を付けます。印刷・CSV・月次の出力には出しません。
- 薬局の訪問記録では、実施済みの訪問にだけ欄を出します。その種類の訪問の実施を記録できる資格のない職員には欄を出さず、下書きは時刻なしで保存できます。保存先は訪問で、記録に写しは作りません。既存の記録を開いたときは訪問を1件読み直して、保存済みの時刻を出します。
- 薬局の訪問記録で時刻を変えて保存すると、訪問の更新を先に送り、応答の新しい版で記録を保存します。記録の保存だけが失敗したときは「実際の時刻は保存しました」と出し、入力を残します。もう一度保存すると記録だけを送ります。記録の保存の応答が届かなかったときや、版違いなどで確認中に内容が変わったときは、再送の操作を出さず「画面を読み直す」だけを出します。時刻だけを変えたときは記録を書き換えません。
- 確定済みの記録で時刻だけを変えるときは、訂正の理由は要りません。理由を入力していたときは、確認の画面に使わないことを出します。
- 月次の実績を確認済みにした後で実際の時刻を入れると、訪問の版が変わるため、その月は「確認後に訪問の記録が変わりました」になります。
- チャットの訪問メモから患者の訪問の一覧を開いたとき、同じ訪問番号の行が重なって返っても、最初の行を開きます（通常は起きません）。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 訪問に実際の開始・終了時刻を保存できるようにする（保存形式の変更）

- 欄は actual_start_time（HH:MM か未入力）、actual_end_time（HH:MM か未入力）、actual_end_next_day（0 か 1。終了が未入力のときは未入力）です。未入力を予定時刻で埋めることはありません。
- 時刻は予定時刻と同じく現地の時計の時刻で、実際の開始は visit_date の時刻として読みます。
- 実際の時刻を持てるのは実施済みの訪問だけです。予定・中止に戻すと3欄が消え、消す前の値は既存の変更の記録（監査）に残ります。実施済みでない訪問へ実際の時刻を送ると invalid_fields で拒否します。
- 終了には開始が必要です。同じ日の終了は開始より後、「終了は翌日」の印があるときは開始より前の時刻でなければなりません（訪問は24時間未満）。印がなく終了が開始以前のときは actual_end_time の invalid_fields で拒否します。
- 月・週の回数、月次の実績、その日の訪問の一覧（帳票）、巡回、予定の点検の日付は開始日（visit_date）のままで、終了日の側には出しません。帳票と月次の出力の列は増えません。
- 巡回の一括実施では実際の時刻は未入力のままで、後から各訪問の編集で入れます。まとめての操作の取り消しで実施済みに戻る訪問は、操作の前に入っていた実際の時刻も戻ります（現在のまとめての操作は予定の訪問だけを対象にするため、通常は該当しません。この版より前に行ったまとめての操作では、前の値に実際の時刻が無いため未入力で戻ります）。
- 実際の時刻の変更は既存の版つき更新（version）と監査の経路を通ります。変更の履歴には「実際の開始」「実際の終了」「終了は翌日」の名前で出ます。
- 月次の実績を確認済みにした後で実際の時刻を入れると、訪問の版が変わるため、その月は「確認後に訪問の記録が変わりました」になります。
- 所要時間はどこにも集計・表示しません。
- 根拠: mcs/homecare/core/migrations/0049_visit_actual_times.sql、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_visit_batches.py、tests/homecare/test_homecare_visit_actual_times.py

#### 患者の解析完了の確認で、作られなくなった表を読みにいかない

- 残っていた表の行を、入力との対応を確かめずに完了の証明として返す経路がなくなります。
- 意味解析の解釈は変えていません。
- 根拠: mcs/patients/patient_context_refresh_readiness.py、tests/patients/test_context_empty_overview.py、tests/views/test_local_chat_mcs_coverage.py

#### 既読化の応答が途切れたときは再送せず新着を確認する

- 既読化には引き続き収集時刻と保存の確認が必要です。結果不明を既読確定にしません。通常の読み取りの再試行は維持します。
- 未読件数の上限に達した部屋で、全件の保存を照合済みかつ通常経路が明示的に拒否された場合だけ、既存の別経路を使います。
- 根拠: mcs/ingest/mcs_adapter.py、mcs/ingest/collection_stages.py、tests/ingest/test_adapter_wire.py、tests/ingest/test_audit_ingest_fixes.py、tests/ingest/test_no_auto_write_path.py、tests/ingest/test_run_check_stages.py

#### 既読化の結果が不明なときの再送を防止

- 未読件数が上限を超えた場合も、必要な履歴の保存を確認し、未読指定の既読化が HTTP 400 で拒否されたときに限り、同じスナップショットの時刻で未読指定を外して既読化します。
- 根拠: mcs/ingest/mcs_adapter.py、mcs/ingest/collection_stages.py

#### ケアボードだけで使う初期設定でも外部AIキーの任意確認を表示する

- 変更があるのは対話的な `mcs setup init` です（初回・再実行のどちらにも適用されます）。Slack・Discord・LINE WORKSを使う場合の確認はこれまでどおりです。
- キーを登録すると、送信条件がそろったときに投稿や患者の情報が外部サービスへ送信され、費用がかかる場合があります。対象範囲と上限は設定で確認できます。
- 根拠: mcs/ops/mcs_setup.py

#### MacでローカルAIをQwenとInklingの間で切替

- 元の起動設定を維持し、Inklingへの切替失敗時にQwenの復旧を試みます。
- 事前確認・自動比較・中止・復帰確認・最近の操作表示を追加。終了時に開始モデルへ復帰し、復帰未確認時は通常送信を保留します。
- 事業所単位で時間別の呼出結果、メモリ負荷、待ち件数、評価履歴を記録。比較先の選択とQwen復帰提案に対応。
- 操作者と設定メニュー・事業所の設定からローカルAI管理画面を直接開けます。
- 根拠: mcs/llm/transport/llm_switch.py

#### モデル選択の判定表を install.sh に一本化し更新見積もりの食い違いを防ぐ

- install.sh に MODEL_LADDER（必要メモリGiB・チップのglob・プロファイルの表）と MODEL_FALLBACK_FIRST_FILES（完全なモデルセットの走査順）をデータ表として定義し、シェル側の選択ロジックはこの表を読んで動きます。
- 更新の事前確認は同じ表を install.sh から解析して使います。以前は段階表と走査順を Python 側に複写していました。
- 表を解析できない異常時は、見積もりが実際より小さくならないよう最大プロファイルのバイト数で見積もります。
- テストで表の行と走査順の内容を固定し、形式が変わったときに CI で検出できるようにしました。
- 根拠: install.sh、mcs/ops/update/update_preflight.py、tests/ops/test_update_backup_capacity.py

#### Jev の既定モデルは jev-1.14.0 のままとし、jev-1.16.0 は切り替えて使う版とする

- 既定を jev-1.16.0 に上げると、semantic.model を設定していない環境（本番を含む）の方針の識別子（policy_fingerprint）が変わり、jev-1.14.0 で確認済みの患者概況と意味解析の結果が現行として使えなくなる。所有者方針（新しい結果ができるまで過去の結果を使う）に反するため、既定は上げず、確認に合格したときだけ設定を書く jev-model の切替で移る形にした。
- コードの既定は semantic_jev.default_model() に移し、semantic_jev.JEV_MODEL は jev-1.14.0 の固定ラベルとした。入力の指紋（bundle_fingerprint）・患者資料の質問キー（形式1・形式2）・品質確認コード・候補の意味の証跡はこの名前を入れているため、既定を変えても変わらない。使うモデルの違いは policy_fingerprint と semantic.model が区別する。
- 今後既定を上げるときは、既存の環境を更新前の既定に固定する移行と一緒に行う（default_model の説明に記載）。
- Jev が 402 を返す間、意味解析の回はその時点で打ち切られ（semantic: jev_payment_required）、この間に処理された投稿の確認省略の記録は完了として扱われ、Jev が使えるようになっても自動ではやり直されない（semantic_reprocess の _REPAIR_REPLAY_STATES）。患者コンテキストの投稿ごとの品質確認の省略は、Jev が使えるようになると自動で確認し直される。この扱いは今回変えていない。
- 公式資料（docs.typesafe.ai の models・changelog、typesafe.ai/blog/jev-1-16、2026-12-16 公開）では、jev-1.16.0 の通常料金は jev-1.14.0 と同じ入力 100万トークンあたり 0.042 USD・出力無料で、2026-12-31 までは入力が半額（0.021 USD）。文脈上限も同じ要求ごと 64k・質問ごと 32k（長文脈の任意ヘッダで 262k）。質問の型は Choice・Score・Noul・Box で、新しい必須ヘッダや破壊的変更の記載はない。jev-1.16.0 は少なくとも 2028-12-16 まで提供され、終了の12か月前に通知される。changelog は jev-1.14.0 と jev-1.13.0 を今回は非推奨にしないとし、blog は翌月中に両版の非推奨を通知する見込みとしている。別名 jev-preview は jev-1.16.0 を、jev-latest は jev-1.14.0 を指す。新機能の workspaces は組織ごとの利用上限の設定で、この版の要求には関係しない。
- 応答の model が使用中のモデルと一致しない応答は従来どおり拒否する。jev-1.16.0 で応答の model がそのまま返ることは、支払い未了で実要求を送っていないため確認していない。判定のしきい値（MATCH 0.70・NOMATCH 0.30）は変えていない。公式資料は、しきい値を調整している場合は移行前に新しい版で評価するよう勧めているため、Jev が使えるようになった後で完全合成の検出プローブ（semantic_bench.py detect）で新旧を比べる。
- 意味の解釈（質問・判定規則・しきい値）は変えないため、MEANING_CONTRACT_VERSION は上げない。
- 根拠: mcs/semantic/semantic_jev.py、mcs/semantic/semantic_store.py、mcs/semantic/semantic_policy.py、mcs/semantic/semantic_candidate.py、mcs/semantic/semantic_usage_receipts.py、mcs/ops/setup/jev_model_setup.py、docs/development/LLM_RUNTIME.md、docs/guides/CLOUD_LLM.md

#### 失敗ジョブの試行上限と、操作結果の確かめ方を表示

- mcs jobs retirable で日数や件数が範囲外の場合、設定や台帳を開く前に、該当する引数と指定できる範囲を案内します。
- 個別の診断で、同じ試行回数でも過去の追加回数に応じて案内を分けます。診断のハッシュとJSONの項目は変わりません。
- 結果の照合には初回と同じ内容・操作IDが必要です。受領記録がなければ実行される可能性も示します。空の操作IDを明示した場合は新しいIDを発行せず、入力の確認を求めます。
- 対象と理由の確認、追加回数や予算の上限、既定値、予約と退役の条件は変わりません。
- 根拠: mcs/ops/commands/job_cli.py、mcs/ops/commands/job_diagnostics.py、tests/ops/test_job_retry_cli.py、docs/guides/FAILED_JOBS.md

#### 検査値の直後の採血日も確認

- 引用を含む一文で採血日を確認します。「前日より低下」「前日と同じ」などの比較や、次の文で前日に触れた場合は、明記された測定日を残します。
- 根拠: mcs/patients/measurement_timeline.py、mcs/views/project_metadata_view.py、tests/patients/test_measurement_sources.py

#### 受診日の前日・翌日の検査で受診日を測定日として表示する誤りを修正

- 保存済みの検査値や日付は変更しません。「先月」などの時期は従来どおり表示します。
- 根拠: mcs/views/post_summary.py、mcs/views/structured_view.py、mcs/views/project_metadata_view.py

#### スマートフォンで患者情報のタブを切り替えやすくしました

- 文字を拡大しても、選んだタブを横に移動して表示します。固定されたタブの間を矢印キーで移動しても、本文の位置は変わりません。
- 患者情報から「登録内容」の項目を開くと、見出しがタブの下に見えるようにします。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### 患者一覧で検索に使えるIDを表示

- 検索語が上限を超えたときは、短くして再検索するか、検索を解除できます。検索語を途中で切ったり、上限を超えたままリクエストを送ったりしません。
- 検索語の上限は患者一覧とMCSで200字、ほかの業務画面の患者選択欄では100字です。閲覧範囲とIDの完全一致の既定は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/boot.js

#### 患者情報の「MCS投稿」で50件を超えて過去の投稿を読めます

- 日付ごとに区切り、読み込んだ投稿のうち直前の範囲に最も近い投稿に移動します。「最新の投稿へ」で新しい投稿に戻れます。
- 続きを読み込むたびに、台帳の患者とMCSの紐付けを照合します。投稿を取得できなかったときは、表示中の投稿を残して同じボタンから再試行できます。
- 元の投稿の取得範囲や既読、返信の扱いは変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 古い訪問の繰り返し設定に誤りがあっても個別に中止できるように修正

- 保存済みの紐づけは変更しません。別の患者の繰り返し予定を新たに指定する操作は引き続き拒否します。
- 根拠: mcs/homecare/core/homecare_visits.py

#### ローカルLLMの出力打切りとスロット長の食い違いを health で見えるようにします

- 打切り率の基準は 2026-12-09〜12-17 の本番ログの実測です（抽出 1.3%、抽出の修復 0.9%、OCR 0.7%、患者の概況の scan 9.2%、概況の要約 0%、意味解析の facts 0.2%、要約 9.8%）。24時間に50回以上呼ばれ、打切り率が「基準の2倍」と「基準＋2ポイント」の大きい方を超えた処理を挙げます。修正後7日間の実測で基準を見直す前提の暫定値です。
- スロット長は、各処理が LLM サーバの /slots を読んだときの n_ctx を呼出し記録に残したものを使います。観測がなければ不明のままにします。
- 集計に使うのは件数・割合・固定の処理名だけで、本文や患者情報は読み出しません。
- 根拠: mcs/ops/llm_call_report.py、mcs/ingest/health_report.py、mcs/ingest/health_watch.py、mcs/ingest/health_alert_text.py、tests/ops/test_llm_call_report.py、tests/ingest/test_llm_calls_health.py

#### 24時間のLLM呼び出し集計で読み取り範囲の先頭にある記録を保持

- ログの途中から読む場合、先頭で切れた行は従来どおり数えません。警報の条件は変わりません。
- 根拠: mcs/ops/llm_call_report.py

#### ローカルモデルの切替警告に別の接続先の結果が混ざる問題を修正

- 切替機能が管理する接続先への呼び出しだけを監視に集計します。通常の呼び出しログはすべての接続先で従来どおり記録し、接続先のURLは保存しません。
- 根拠: mcs/llm/transport/local_llm.py、mcs/llm/transport/llm_monitor.py、tests/llm/test_llm_monitor.py

#### ローカルLLMの呼出し記録に出力上限と形式を加え、固定の指示文を分けて送れるようにします

- 呼出し記録の追加項目は cap（出力上限）・fmt（schema / object / plain / other）・schema（コード定数の形をした名前だけ、それ以外は other）・prompt_chars（全メッセージの文字数。画像など文字でない部分を含む要求は記録しない）・slot・slot_ctx（サーバが /slots で返したスロット長）です。出力が上限で止まったときだけ、同じ断片の繰返しの割合 repeat_ratio（0〜1 の数値）を加えます。
- 出力に使える token 数を計算する共通関数 output_room と、スロット長の定数 SLOT_CTX_TOKENS（16384）を送信層に置きました。サーバが返したスロット長が小さいときだけ上限を下げ、入力の分割や上限は変えません。今はどの段もまだ使っていません。
- 固定の指示文を system メッセージとして先頭に置ける引数 system と、会話の続き（直前の依頼と回答を前に置いた要求）を送れる引数 history を追加しました。どちらも既存の要求は使わず、送る内容は今までどおり1件の依頼文です。system を使うと、サーバが固定部分の計算結果を使い回せる形になります（各段での切替えは別の作業です）。送信の待ち時間の見積りと記録の文字数には system と history も含めます。
- 繰返し抑制（presence_penalty など）を要求ごとに 0 で明示する変更は、今回は入れていません。Qwen4 の構成では起動設定の presence_penalty 1.5 がこれまでの要求に効いており、上書きすると保存結果が変わるため、各段が世代を上げる変更と一緒に入れます。
- 根拠: mcs/llm/transport/local_llm.py、tests/llm/test_local_llm.py、tests/extract/test_attachment_contract_generation.py

#### Macの初回設定で固定URLとテナント管理者の登録まで進めます

- 初めてMacにMCS単独で導入するときは、固定URLを使うか選べます。推奨の1を選ぶと、未導入のTailscaleをHomebrewでインストールします。2で後回しにできます。固定URLの有効化には別途本人の同意が必要です。
- 初期設定では、ケアボードだけで始める方法と、後から外部通知を追加できることを案内します。管理者の登録では自分専用のMacかiPhoneを選び、パスキーを作成します。Enterだけで固定URLが有効になることはありません。
- 設定済みのMacで再インストールするときは、Tailscaleを導入するかどうかについて保存した選択を引き継ぎます。
- LINE WORKSを使う場合は、導入後の動作確認より先に認証情報の登録と接続確認を案内します。文字だけの通知やMCS単独の構成では、専用サービスの登録を案内しません。
- 訪問前の個別通知が有効で承認済みの場合は、通常の患者通知を止めてもLINE WORKSの個別通知が続くことを初期設定、設定一覧、動作診断に表示します。承認と配信の条件は変わりません。
- 文字だけの通知を選び、患者情報の送り先に off と入力すると、エラーや稼働状況の通知先だけを設定できます。朝のまとめ通知は配信せず、以前の設定を保持します。専用の送り先がある「まとめ配信」は別に確認してください。
- mcs setup remote --off で固定URLを停止すると、導入後の確認で再設定を求められなくなります。mcs settings list に再開用のコマンドを表示します。
- 固定URLはTailscale専用IPのHTTPS（8443番）を使います。証明書を発行すると、端末名とtailnetのDNS名が公開の証明書台帳に載ります。
- 標準構成では、職員台帳で有効なテナント管理者と個人端末、パスキーを確認してから登録を完了します。既存の職員を自動で管理者にはしません。
- 外部AIのキーは mcs setup api-keys で別に設定できます。保存済みのキーの利用条件、MCSの取得範囲、既読やスタンプ送信の承認条件は変わりません。
- 根拠: install.sh、mcs/ops/setup/account_setup.py、mcs/ops/settings_cli.py、mcs/ops/setup/setup_doctor.py、mcs/ops/setup/setup_wizard.py、docs/guides/EASY_SETUP.md

#### 添付ファイルの一覧が読めない台帳の復元を中止

- 添付ファイルの一覧を読める場合は、個々のファイルが見つからなくても台帳は復元し、不足数を報告します。保存形式と稼働中の台帳は変更しません。
- 根拠: mcs/core/local_backup.py、mcs/ops/mcs_local_backup.py

#### 患者情報を開けなかったとき、その場で読み直せます

- 患者を切り替えた後に、前の患者の読込結果やエラーが画面に戻ることはありません。
- タイムラインの再試行時にも患者とMCSの紐付けを確認します。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 投稿と添付の検索結果から、該当する箇所を開けます

- 同じ投稿に同名の添付が複数あっても、検索した資料とページを照合します。照合できないときは別の箇所を強調せず、添付の取得状況や続きの読み方を案内します。
- 添付を待つ間に移動したときは、読み込んだ後に「添付の一致箇所へ」を押せます。検索範囲、閲覧権限、取得する添付、通知、既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、mcs/views/local_chat_view.py、mcs/notify/notify_task_views.py、docs/guides/LOCAL_CHAT.md

#### ケアボードで送ったスタンプの確定後に表示を更新

- 送信結果の再確認で確定した場合も、結果と一緒に表示の更新待ちを記録します。表示用データの作成に失敗しても、スタンプを再送せずに更新を再試行できます。
- 送信の権限と承認条件、アカウントの照合、外部通知からの操作は変わりません。
- 根拠: mcs/core/maintenance.py、mcs/stamps/stamp_read.py、mcs/stamps/stamp_write.py

#### ローカル運用向けのテナント内通知・テナント内連絡・タスク割り当て・引き継ぎ機能と読込高速化を追加

- 在宅ケア台帳に通知（スヌーズ対応）・しおり・個人別通知設定（当番時間帯オーバーライド・静音時間）・MCS同期カーソル・テナント内メッセージ（編集・解決管理・確認済み・5種リアクションスタンプ）・タスク（手順チェックリスト・元連絡リンク・経過メモ）および複合フィード索引を追加（core 移行 0038）。
- スナップショット更新時のMCS新着投稿検知（ページング継続、後追い緊急昇格通知、初回ベースライン、本人投稿の抑止、未割当共通患者と当番職員の考慮、本文未取得の明示、起動時の閲覧許可範囲の厳守）と期限超過タスクの1日1回自動通知を実装。
- ヘッダーの通知ベル・未読バッジ・通知ドロワー・ホバー一時停止対応トースト・スヌーズ再通知・BroadcastChannel タブ間同期・PHIを含まないOS通知を実装。
- 連絡・タスク画面（通知・テナント内連絡・タスク・引き継ぎの4タブ）に、単一カードのインプレース部分更新、@入力オートコンプリート、引用返信、メンションピルと引用ブロックの構造化表示、下書き保持、デバウンス付きライブ検索、キーセットカーソルによる追加読込、スケルトン・再検証プログレスバー・ボタンスピナー（prefers-reduced-motion 対応）を追加。
- 台帳マイグレーションのSHA-256ダイジェストキャッシュ・ファイル検証キャッシュ、スナップショット世代・患者一覧キャッシュ、データ API の gzip 圧縮、notifications.poll の ETag / 304 応答、適応型ポーリング間隔（アイドル・リモートオフライン・データ節約・タブ間共有）と進行中リクエスト中断により、動作速度・通信効率・モバイルバッテリー消費・安定性を改善。
- 根拠: mcs/homecare/core/migrations/0038_tenant_notifications.sql、mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_tasks.py、mcs/homecare/core/homecare_api.py、mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_assets.py、mcs/views/local_chat/app.js、mcs/views/local_chat/notifications.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.css

#### 外部チャットに通知せず、ケアボードで新着を確認できます

- 送信を始めた可能性がある記録や、カード配信の処理中の記録を残します。
- 別に設定した運用通知とまとめ配信はそれぞれの設定に従います。
- 根拠: mcs/core/ledger/ledger_capture.py、mcs/notify/notify_flush.py

#### ログインのどの段階で確認が止まったかを閲覧記録で区別

- 認証データやエラーの内容は記録しません。端末に本人確認画面が表示されたかどうかは記録の対象外です。
- 個人端末で有効なログインに戻る案内は認証失敗に数えません。
- 根拠: mcs/ops/local_chat/local_chat_passkeys.py、tests/ops/test_local_chat_passkeys.py

#### 同梱の医薬品マスターを2026年12月14日版に更新

- 処方候補から除く患者希望用のコードは、前の版と同じ776件です。
- 根拠: resources/drug-master/20261214/manifest.json、docs/specs/official-drug-master.md、mcs/ops/import_drug_master.py、resources/rx-products/exclusions.json

#### 別のカルテや確認前の部屋の投稿を在宅協力の案件に反映しない

- 医療者側と患者側の氏名が異なるときは、未登録でも該当するカルテと部屋のIDだけを保留用に記録します。片方だけを閲覧する状態で、自動登録や単件・一括の対応付けが進むのを防ぎます。
- 職員が確認した部屋のカルテIDと種類を記録し、変わった部屋だけを保留します。後で増えた部屋は別途確認が必要です。既存の対応付けと投稿履歴は残します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_mcs_import.py、mcs/homecare/core/migrations/0050_mcs_chart_reviews.sql、mcs/homecare/pharmacy/pharmacy_cooperation_import.py、tests/homecare/test_homecare.py、tests/homecare/test_homecare_visit_actual_times.py、tests/homecare/test_mcs_chart_reviews.py、tests/homecare/test_mcs_cooperation_channels.py、tests/homecare/test_mcs_patient_import.py

#### MCSの個人の部屋と施設グループの種類が変わったときに連携を保留

- カルテIDがない部屋も、現在の種類と対応付けたときの種類が異なる間は、施設別の患者の絞り込みや在宅協力の案件への自動反映に使いません。
- 連携を保留している間も対応付けを解除できます。施設グループの入居者のうち1人の対応付けを解除しても、ほかの入居者の対応付けは残ります。
- 根拠: mcs/homecare/core/homecare_links.py、tests/homecare/test_mcs_patient_import.py、tests/homecare/test_mcs_cooperation_channels.py

#### 患者一覧の続きを追加した位置から読めます

- 検索中に前の結果を表示しているときは、そのことを一覧に示します。検索結果が0件なら、一覧から「検索を解除」できます。
- 検索や続きの取得に失敗しても、患者一覧から読み直せます。続きの取得をやり直すときは、前のページの患者と検索条件を保ちます。
- 保存データを読めないときと閲覧記録を保存できないときの案内を分けました。閲覧範囲、通知、既読化は変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/style.css、mcs/views/local_chat/index.html、tests/views/local_chat_dom_checks.js

#### MCSの検索で候補が複数あるときは、患者を選んでから投稿を開く

- 検索結果が1人に確定したときだけ自動で開きます。次のページがある場合や、検索の解除、並べ替えだけでは先頭の患者を選びません。
- 検索中に入力を変えたり一覧を閉じたりした場合も、前の条件で患者を開きません。すでに表示している患者と、通知から指定された投稿の選び方は変わりません。
- 検索結果が0件でも「直近7日の変化」を残します。MCSのみの画面を条件なしで起動する場合は、従来どおり先頭の患者が開きます。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、docs/guides/LOCAL_CHAT.md

#### MCS投稿から連絡やタスクを作る画面でも原文を折りたたんで表示

- 原文を開いても、件名や本文には自動で転記しません。患者の部屋と投稿への参照は引き続き残ります。
- 根拠: mcs/views/local_chat/notifications.js、mcs/views/local_chat/collab_composer.js

#### MCSとの対応付けを解除した後も同名の患者の自動登録を保留

- 氏名やフリガナが一致する患者は、対応付けの候補に残ります。患者IDとMCS IDを確認してから対応付けてください。
- 職員が解除した対応付けを自動で戻すことはありません。過去の履歴も残ります。
- 根拠: mcs/homecare/core/homecare_mcs_import.py、tests/homecare/test_mcs_patient_import.py

#### 直後の文で訂正された測定値の表示を修正

- 訂正文から新しい値を自動で補うことはありません。
- 根拠: mcs/patients/measurement_sources.py、tests/patients/test_measurement_sources.py

#### 単位を省いた訂正と同じ投稿の別の測定値を区別

- 要約、詳細、測定表、検査値の比較と患者の集計で共通の判定を使います。訂正後の値を自動で補ったり、原文を書き換えたりはしません。
- 時刻の修正と別の項目に対する訂正を区別します。測定日や本人の値であることを確認する条件は変わりません。
- 根拠: mcs/patients/measurement_sources.py、mcs/patients/rollup_builder.py、mcs/patients/rollup_vitals.py

#### 原文にある単位から測定値の訂正を確認

- 「正しくは」に続く数値や単位、時刻を読み分け、測定値を訂正する文と時刻だけを訂正する文を区別します。
- 根拠: mcs/patients/measurement_sources.py、tests/patients/test_measurement_sources.py、tests/patients/test_rollup_measurement_time.py

#### 測定表で血圧の上下や出典の部屋を確認

- 測定日がない場合に投稿日時を代用しません。単位がない場合は未確認と表示し、測定条件があるときだけ条件欄を表示します。
- 出典を開く際には従来どおり部屋と投稿の対応を確認します。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat_view.py、mcs/notify/notify_views.py、docs/guides/LOCAL_CHAT.md

#### 血圧の上下に共通の単位を表示

- 同じ血圧の組に続く mmHg だけを照合し、単位の記載がない場合や別の文だけにある場合は補いません。
- 根拠: mcs/patients/measurement_timeline.py、mcs/patients/measurement_sources.py、tests/patients/test_measurement_sources.py

#### 受診日の前日や翌日の測定値を受診日と区別

- 前日・翌日から測定日を推定しません。年月日に「昨日」などを併記した場合は、従来どおり投稿日時との整合を確認します。
- 根拠: mcs/patients/observation_series.py、mcs/patients/measurement_timeline.py、mcs/patients/rollup_builder.py、mcs/patients/rollup_vitals.py、mcs/semantic/semantic_candidate.py

#### 測定値の推移の保存確認を投稿ごとの照会と同じ一致の仕方に戻す

- _analyses と _stored_records は照会の行を投稿番号ではなく渡された番号の位置（json_each.key）で呼出し側の番号へ戻します。番号の比較は SQLite が1件ずつの照会と同じ型変換で行います。
- 番号の一覧を外側のループに固定し（CROSS JOIN）、投稿ごとに索引で引きます。
- 根拠: mcs/patients/measurement_trend.py

#### ローカルAIの比較結果を測定時のモデルに紐づける

- 2種類の合成データで測定したモデルと比較先を照合します。設定を変更した場合は、モデルの組み合わせが一致する集計だけを表示します。
- 根拠: scripts/evaluation/compare_local_backends.py

#### 確認したモデルと切替先が異なる場合は切替を見送る

- 自動比較でも開始直前に比較先を照合します。復旧が必要なときには、以前の成功表示より復旧案内を優先します。
- 操作履歴にはその時点で選んだ比較先を表示します。記録がない場合は、現在の比較先を当てはめません。
- 根拠: mcs/llm/transport/llm_switch.py、mcs/ops/local_chat/local_chat_models.py、mcs/views/local_chat/office_status.js

#### 在宅機能へ操作者と閲覧範囲を引き継ぐ

- 入力した担当者とログイン中の職員を分けて扱います。
- 根拠: mcs/homecare/core/homecare_api.py、tests/homecare/test_homecare_composition.py

#### モデル切替前の処理時間を待ち時間の推定から除外

- 観測時刻と待ち件数の記録時刻がともに直近1時間に入る履歴を使います。最新の観測または記録が10分を超えて古い場合は推定を見送ります。
- 根拠: mcs/llm/transport/llm_monitor.py、tests/llm/test_llm_monitor.py

#### 職員を交代するときに通知の絞り込みを解除

- 職員の交代時に検索語、種別、重要度、表示対象、並び順を初期状態に戻し、開いていた通知設定を閉じます。同じ職員のまま自動更新が再開したときは、選択を保ちます。通知の既読状態や配信設定は変わりません。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/notifications.js、tests/views/local_chat_dom_checks.js

#### 通知カードが増えると巡回や配達状況の確認が遅くなる問題を修正

- 後続の配達がない場合は、未完了の本文や添付をそのまま残します。確認の制限時間、配達先や本文を照合する条件、再送の扱いは変わりません。
- 根拠: mcs/ingest/backlog_health.py、mcs/notify/notify_delivery_health.py、mcs/notify/notify_body_coverage.py、mcs/notify/notify_card_state.py、tests/notify/test_notification_health_indexes.py、tests/notify/test_incomplete_part_health.py

#### 通知の検索中に前の一覧を一括既読にできる問題を修正

- 未読の合計が変わらなくても、未読の緊急通知の件数やしおりの件数が変わると通知一覧を更新します。
- 操作者を切り替えたときは、前の操作者の検索語、当番と静音の表示、ブラウザー通知の設定を引き継ぎません。
- 根拠: mcs/views/local_chat/notifications.js

#### 通知カードの確認記録をまとめて取得

- 表示する投稿ごとに撤回時刻やアラートの却下を確認します。表示順や送信先、既読の扱いは変わりません。
- 根拠: mcs/notify/notify_card_footer.py、mcs/views/confirmation_view.py、tests/notify/test_notify_card_footer.py

#### 狭い画面で通知の絞り込み条件を判別しやすく

- 初期表示を「全種別」「全重要度」とし、「事業所内の連絡」も読めるように種別欄を広げました。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.css

#### 通知の更新履歴が長いときに送信状況の集計が時間切れになる問題を改善

- 集計の制限時間は変わりません。時間内に確認できなかった件数は、引き続き未確認または前回の測定値として扱います。
- 根拠: mcs/notify/notify_delivery_health.py

#### 通知一覧の更新中に既読ボタンが再び押せる問題を修正

- 通知ベルの検索欄で日本語を変換している間は、自動更新が入っても未確定の語句で検索しません。
- 「連絡・タスク」の通知一覧では、更新が始まると前の一覧の「過去の通知をさらに表示」が消えます。
- 通知一覧の検索欄に入力した語句が見えるようにし、通知ベルから開いた一覧でも検索欄に通知が重ならないようにしました。
- 根拠: mcs/views/local_chat/notifications.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.css

#### 同じタブで通知を開いたときに患者と投稿を照合

- 入力を続けるときは移動前の確認で「戻る」を選べます。現在の表示範囲に含まれない投稿は開きません。
- 投稿の詳細、元の投稿、返信の背景情報、確認前の本文に同じ照合を使います。後から届いた古い通知の結果で、今の患者を切り替えません。
- 通知リンクの形式、通知を付ける条件、既定値、閲覧権限、既読や確認を記録する条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/today.js、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 通知の取消と控えの保存状況を分けて確認

- 通知の取消はDBへ記録済みで退避未確認なら outcome=applied、receipt_state=pending を返します。結果が不明なら outcome=unknown を返し、いずれも終了コード2で停止します。通常の成功結果と保存済みの計画の形式は変わりません。
- 同じ操作で退避を再開するときは受領記録と対象を照合します。内容が食い違う記録からは再開しません。キーの重複などで計画を一意に読めない場合も操作を止めます。
- 引数のエラーに入力値を表示しません。OCR警報の一覧では、次ページの番号と受付対象のIDを区別し、受付後も本文未回収であることを示します。
- 送信先、配送の停止確認、承認、原本の取得・既読化やOCRの再試行条件は変わりません。
- 根拠: mcs/ops/notification_cancel.py、mcs/ops/ocr_failure_ack.py、mcs/ops/commands/notification_plan_cli.py、mcs/ops/commands/cli_args.py、mcs/ops/commands/job_cli.py、docs/guides/NOTIFICATION_RECOVERY.md

#### 外部通知のスタンプ表示とカード発行件数を修正

- 押した人が一部だけ判明した場合は、判明した氏名を残します。表示上限で省略した人数も照合に含めます。
- カードの送達処理や通知の抑止条件は変わりません。
- 根拠: mcs/stamps/stamp_format.py、mcs/notify/notify_render.py、mcs/notify/notify_flush.py

#### Discord・LINE WORKSのカード通知を非推奨と表示する

- 初期設定の選択肢では「Discord のカード通知（非推奨。既存の接続はそのまま使えます）」「LINE WORKS のカード通知（非推奨。既存の接続はそのまま使えます）」と表示します。
- 認証情報メニューと導入ガイド・READMEの案内にも同じ非推奨の表示を加えました。
- 根拠: mcs/ops/setup/setup_wizard.py、mcs/ops/setup/credential_setup_menu.py

#### 通知の未完了パートの確認で取り消し済みの送信を読まないようにした

- 未完了パートの候補を、送信済みと確認できた送信の配下だけから読みます。取り消し済みの送信の配下に残ったパートは、これまでどおり数えません。
- 人の承認が必要な操作、通知の再送、既読化の条件は変わりません。
- 根拠: mcs/notify/notify_delivery_health.py、mcs/core/ledger_schema.py、tests/notify/test_notification_health_indexes.py

#### 同じ文にある別の測定の日付や条件を引き継がないように修正

- 同じ測定日の体温、酸素飽和度、脈拍など、項目と値の対応が明確な一覧は引き続き推移に表示します。
- 根拠: mcs/patients/observation_series.py

#### 本人の測定値として確定できない記録を未確認に残す

- 複数の測定値を併記した文でも、後続の項目に訂正や範囲の記載がある場合は先頭の値も未確認に残します。
- 採血日のハイフンを数値の範囲と区別し、看護師などからの報告でも本人の測定日と値が明確なら推移に表示します。
- 原文と抽出結果の保存内容や抽出世代は変わりません。
- 根拠: mcs/patients/observation_series.py

#### 再取得した添付を前回の文字認識の失敗と区別

- 取得時点と親投稿の版を照合できる失敗記録が対象です。原本、失敗履歴、過去の受付記録は削除しません。
- 再処理の条件や、同じ取得分で上限による失敗が続く場合の自動再試行の停止条件は変わりません。
- 根拠: mcs/extract/attachment_ocr.py、mcs/extract/attachment_ocr_ack.py、tests/extract/test_attachment_ocr_rejection.py

#### 壊れた文字認識の記録があっても患者別の検索を続けられるように修正

- 添付の識別番号が整数でない場合も、保存した認識結果をその添付のものとして扱いません。
- 根拠: mcs/extract/attachment_ocr.py、tests/views/test_patient_search_pages.py

#### 添付の文字認識で出力上限を3回続けて超えたら自動再処理を止める

- 別の失敗が挟まると連続回数を数え直します。タイムアウト、読み込みや実行環境のエラーは日次の再処理を続けます。
- 再取得や親投稿の変更を確認した場合、同じファイルでも前の上限による停止を引き継ぎません。モデル、取得範囲、既読化、通知の受付条件、原本の保持期間は変わりません。
- 根拠: mcs/extract/attachment_ocr.py、tests/extract/test_attachment_ocr_rejection.py、docs/guides/ATTACHMENT_OCR.md、docs/guides/NOTIFICATION_RECOVERY.md

#### 不正な座標で距離を範囲内と表示しない

- 緯度と経度の片方だけを指定した場合や範囲外の値を指定した場合は入力エラーになります。両方とも指定しないときの扱いは従来どおりです。
- 根拠: mcs/homecare/core/homecare_locations.py、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/homecare/core/homecare_proposals.py

#### 職員一覧の更新後も検索条件を保ち、設定の読み直し前に未保存の入力を確認

- 職員一覧の更新結果を読み取れなかったときは、同じ検索条件で再読み込みできます。
- 事業所の設定で変更が競合した場合も、画面を読み直す前に未保存の入力を破棄するか選べます。
- 狭い画面では設定履歴の日時や変更前後の値に見出しを付けて縦に並べます。
- 根拠: mcs/views/local_chat/staff.js、mcs/views/local_chat/settings.js

#### 統計画面に開いているシグナルの件数を表示します

- 件数はシグナルごとの最新の状態が「開いている」ものだけを数えます。職員別の件数は出しません。
- 閲覧範囲を限った起動では、これまでどおり事業所の統計を表示しません。通知・既読・承認条件・モデルに変更はありません。
- 根拠: mcs/views/mcs_stats.py、mcs/ops/local_chat/local_chat_system.py、mcs/views/local_chat/statistics.js、tests/views/test_mcs_stats.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 事業所名と営業時間の設定が反映される範囲を明示

- 事業所名、営業開始時刻、営業終了時刻の説明を更新しました。保存、履歴の閲覧、設定の書き出しは従来どおりです。
- 根拠: mcs/homecare/core/homecare_settings.py

#### 事業所設定の入力を直した後に保存できない問題を修正

- 「入力を元に戻す」を押した後は、次の変更まで保存とリセットを無効にします。
- 保存後に変更した全項目の名前と版を応答で確認できない場合は、保存済みと表示せず、入力を残します。
- 根拠: mcs/views/local_chat/settings.js

#### ローカルAIの状態表示が古い内容に戻る問題を修正

- パネルごとに最後に開始した更新だけを表示に反映します。
- 根拠: mcs/views/local_chat/office_status.js

#### ケアボード常駐画面の停止処理・患者登録・添付の公開範囲と監視のずれを修正

- 停止信号の受付は1バイトの書込みだけを行い、実際の停止処理は別のスレッドで行います。待機中に信号が届いても停止処理が進まなくなることはありません。
- 患者の自動登録では、登録の最終確認を同じ書込みトランザクションの内側で行います。公開中のスナップショットが登録の途中で新しい世代に入れ替わった場合、その登録は取り消されて次の周期でやり直されるため、古い世代に基づく患者と部屋の対応が残りません。
- 患者登録の失敗回数は取込みの成否が決まったときだけ数えられます。状態ファイルの書出しや証明書の更新で同じ失敗が二度数えられることはなく、初回公開前の未取得は失敗に数えません。
- 保管期限を過ぎた添付原本は、ファイルの削除に失敗して本体が残っていても画面から開けません。取得済み（downloaded）の原本だけが開けます。
- content-length が矛盾して重複した要求は400で拒否します。304（未変更）の応答には content-length を付けません。
- 一覧の問合せで問合せ欄が上限を超えた要求は400で拒否します。担当者で絞り込んだ依頼一覧は、ページの件数に達した時点で読み止めるため、範囲内の全行を一度に読み込みません。
- Tailscale の状態が読めない形式だった場合は、確認不能として扱います。登録済みの端末の確認が誤って外れたり、保守の処理が例外で止まることはありません。
- 常駐画面の状態ファイルは、書出しの時刻が新しい場合だけ現在の状態として読みます。remote --off で停止したあとの古いファイルで通知が続くことはありません。設定された常駐画面が書き続けない場合は、画面そのものの停止として利用者に知らせます。
- 両室（医療者側・患者側）をまたぐ検索では、履歴の取得状況を室ごとに示します。片方の室の取得完了がもう片方の未取得を隠すことはありません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_files.py、mcs/ops/local_chat/local_chat_requests.py、mcs/ops/local_chat/tailnet_client.py、mcs/ingest/health_watch.py、mcs/notify/notify_task_views.py、tests/ops/test_ops_review_fixes.py、tests/ingest/test_health_watch_local_chat_stale.py、tests/notify/test_search_channel_coverage.py

#### 患者と機関の紐付け前に担当者の変更を検出する

- 保存時に画面に表示した機関と担当者の版・所属を照合し、応答でも担当者の一致を確認します。
- 根拠: mcs/homecare/core/homecare_organizations.py、mcs/views/local_chat/organizations.js、tests/homecare/test_homecare_organizations.py

#### 患者の関係機関で、同じ担当者を指す関係どうしが担当者の情報を共有しないようにする

- 担当者はこれまでどおり1回の照会でまとめて読みます。応答のキーと値は変わりません。
- 根拠: mcs/homecare/core/homecare_organizations.py、tests/homecare/test_homecare_organizations.py

#### 関係機関の登録後に登録フォームが残る問題を修正

- 登録済みの機関を新規登録用のフォームから再保存してエラーになるのを防ぎます。
- 根拠: mcs/views/local_chat/organizations.js

#### 関係機関や担当者を保存しても別の入力を保持

- 担当者の保存や読み込みの再試行では担当者一覧だけを更新します。更新範囲に未保存の入力がある場合は再表示を保留し、読み直す前に破棄の確認を求めます。
- 担当者一覧と選択画面では、取得した担当者と機関の対応を確認できない場合に再読み込みを案内します。
- 根拠: mcs/views/local_chat/organizations.js

#### 訪問一覧の日付や範囲が不正なときは出力を中止

- 日付の省略時は従来どおり当日を使います。出力項目や文字コードに不正な型の値が届いた場合も、既定値に置き換えて出力しません。
- 患者、施設、ユニットの範囲指定では、台帳で扱える上限を超えた番号を共通の処理で除外します。
- 根拠: mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_scope.py

#### 別のタブでログアウトしたときに進行中のパスキー認証を中止

- 自動復帰の対象だった場合だけログイン状態を再確認します。本人確認や結果の送信は自動で繰り返しません。
- 根拠: mcs/views/local_chat/enroll.html

#### 患者一覧の読み込み失敗と0件を区別

- 確認項目が未集計のときは、その旨を日ごとの変化と一緒に表示します。
- 訪問前に確認するMCSの記録に、連携先以外の部屋の記録が含まれる場合や、指定したページと違う場合は、内容を表示せずに再読み込みを案内します。
- 根拠: mcs/views/local_chat/homecare.js

#### 患者詳細と連絡・タスクを並行して取得

- 患者を切り替えると前の患者の連絡・タスクの取得も中止します。
- 詳細の照合後に連絡・タスクを表示します。連絡・タスクの取得に失敗しても、訪問などの詳細は確認できます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/collab.js、tests/views/local_chat_dom_checks.js

#### 優先連絡先の保存時にキーパーソンの変更を確認

- 患者情報の保存時に、画面で確認したキーパーソンの順序と各人の版を照合します。
- 根拠: mcs/homecare/core/homecare_records.py、mcs/views/local_chat/patient_profile.js

#### 時計を戻した後も患者コンテキストの作業待ち件数を更新できるように修正

- 集計中に時計が戻り、開始時刻が許容範囲を外れた場合は、次の処理で集計をやり直します。
- 別の処理が後から開始した集計をすでに保存し、診断で読み取れる場合は、その結果を残します。
- 根拠: mcs/patients/patient_context_refresh.py、mcs/patients/patient_context_status.py、tests/ops/test_patient_context_refresh_setup.py

#### 患者コンテキストの入力上限を出力上限から切り離す

- 1枠の大きさは送信層の共有値 local_llm.SLOT_CTX_TOKENS（16384）を使う。
- 要約の詰め込み量は要約側の自前の値になり、走査の入力上限を変えても要約の入力は変わらない。
- 根拠: mcs/patients/patient_context_plan.py、mcs/patients/patient_context_selection.py、tests/patients/test_patient_context_selection.py

#### 日付が変わるときの患者コンテキストの優先順と次回予定を修正

- 23時に4回目を作成した場合、次の作成予定は翌日の午前2時以降と表示します。作成上限、作成間隔、患者コンテキストの内容と保存形式は変わりません。
- 根拠: mcs/patients/patient_context_quota.py、mcs/patients/patient_context_refresh_selection.py

#### 時計が戻ったときの患者コンテキストの次回予定を修正

- 作成記録の時刻に時計が追いつくと、通常の予定表示に戻ります。作成上限、作成間隔、保存形式は変わりません。
- 根拠: mcs/patients/patient_context_quota.py、tests/patients/test_context_next_run_line.py

#### 患者コンテキストの次の作成予定が早まる場合を案内

- 全資料がそろった後の初回更新は、通常の3時間の間隔を待たずに進むことがあります。1日4回の上限は変わりません。
- 同じ内容で作成を再開するときは、前回と合わせて1回と数えるため、1日の上限に達していても再開できます。実際の作成条件や通知の文面は変わりません。
- 根拠: mcs/notify/notify_views.py、tests/patients/test_context_next_run_line.py

#### ケアボードの患者コンテキストに次の作成予定を出す

- 表示する時刻は、作成の上限と間隔の記録から分かる「作れるようになる最も早い時刻」です。その時刻に必ず作成されるとは限りません（ほかの患者の順番や、新しい記録の有無によります）。
- 作成の上限・間隔・順番そのものは変わりません。記録は読み取るだけで、予約や書き込みはしません。
- 画面の部品は変えていません。状態の欄に行が1つ増えるだけです。
- 根拠: mcs/patients/patient_context_quota.py、mcs/notify/notify_views.py、mcs/views/local_chat_view.py、tests/patients/test_context_next_run_line.py

#### 患者コンテキストを作成できる時刻と予定の有無を正しく表示

- 作成回数の上限や作成間隔、実際に作成できる時刻は変わりません。
- 根拠: mcs/notify/notify_views.py、tests/patients/test_context_next_run_line.py

#### 走査の世代を上げても患者の概況を表示し続ける

- 表示の読取り（context_view_input）は、走査契約が scan_code だけ前の世代と違う公開済みの概況を、その概況を作った走査で照合して表示する。新しい処理の再利用には使わない。
- 現在の世代の概況が公開されていない間は、新しい概況を保存しても公開済みの旧い概況を残し、公開された時点で置き換える。
- plan・chunks・facts・context の版が変わった概況と、要約の世代が変わった概況は、これまでどおり作り直すまで表示しない。
- 新しい世代の走査が済んでいない資料（未走査・走査中・失敗）は、前の世代の完了した走査の事実を概況と表示に使い続ける。失敗した資料は一部未反映として数える。監査で拒否された走査は前の世代で置き換えない。クラウドで作った前の世代の走査も、使う前に既存の課金の照合を通す。
- 根拠: mcs/patients/patient_context_refresh_readiness.py、mcs/patients/patient_context_refresh_save.py、mcs/patients/patient_context_refresh_state.py、docs/specs/patient-context.md、tests/patients/test_context_scan_generation_display.py、mcs/patients/patient_context_refresh_sources.py

#### 患者コンテキストの解析状況に以前の要約の保留や失敗が残る問題を修正

- 現在の資料に対する保留や失敗は引き続き表示します。再試行の記録と公開条件は変わりません。
- 根拠: mcs/patients/patient_context_refresh_readiness.py、tests/patients/test_context_retry_scope.py

#### 患者概況の品質確認やり直し判定に Jev 方針指紋を含める

- patient_context_refresh_state に _quality_assessment_for_config() と _quality_schedule_key() を追加し、quality_schedule_key のハッシュ対象を [cfg, code] から [cfg, code, policy] に拡張しました。
- patient_context_refresh_readiness._pending と patient_context_refresh_work._work_overview の双方が同じ _quality_schedule_key() を使うように統一しました。
- ソース品質の保留鍵（_source_quality_hold_key）と概況品質の待機鍵（_summary_quality_state_key）にも policy を含め、既定 Jev 方針が変わったときに古い保留で止まらないようにしました。
- 根拠: mcs/patients/patient_context_refresh_state.py、mcs/patients/patient_context_refresh_readiness.py、mcs/patients/patient_context_refresh_work.py、mcs/patients/patient_context_refresh_sources.py

#### 患者コンテキストの走査で、文の一部を引用した既知の事実を重ねて保存しない

- 言い直し（echo）は、既知の項目の引用がかかる文の範囲・分類・主体が回答と同じで、新しい属性がなく、既知の引用（空白を除く）が回答の文の範囲の空白を除いた文字数の過半を覆うものとして判定する。既知の項目の引用が文の一部だけでも、その文を範囲とする。範囲の端は引用の前後の空白を除いて決める。
- 1文に同じ分類・主体の事実が2つあり、既知の引用がその片方の短い断片だけのとき（例「独居で、浴室に手すりがない。」で既知が「独居」）、同じ文を返した回答は新しい事実として残す。
- 次の文までかかる回答や主体が異なる回答は、新しい事実として残す。
- この判定の限界: 既知の引用が文の過半を覆い、残りの短い部分に同じ分類・主体の別の事実があるとき、その文を属性なしで返した回答は言い直しとして除かれ、その別の事実は保存されない。文の範囲・分類・主体・属性だけでは同じ文の中の事実を区別できないための割り切りで、重ねて保存する誤りを防ぐ側に倒している。
- 回答の文の範囲の両端にある空白だけの文（末尾の改行など）は、照合の前に範囲から外す。間の文は外さない。
- 既知の限界（修正前から）: ルール抽出の項目は節全体を引用し主体が unspecified のため、モデルが特定の主体で返した回答とは照合されず、言い直しとして除かれない。依頼の形は変えないため走査の世代は据え置く。
- 根拠: mcs/patients/patient_context_plan.py、tests/patients/test_context_scan_wire.py

#### 患者コンテキストの走査で原文を書き写さず文番号で答えるようにする

- 指示・分類・属性キーはsystemのメッセージ、番号付きの文と原文で確認した既知の属性名・値の組はuserのメッセージで送る。固定部分はどの区間でも同じバイト列になる。
- 応答のschemaは文番号を呼出しごとの範囲の列挙にし、項目数・属性数・属性値の長さに上限を付ける。1文で全上限を使った応答でも出力の上限1600 tokensに収まる。
- 既知の事実を言い直した項目と重複は数えて捨てる（echo）。上限ちょうどの長さの属性値は切れた可能性があるので捨てて数える（detail_cut）。どちらも件数だけを記録し、本文は記録しない。
- 1文まで分けても打ち切られた文は dropped.truncated に数え、その資料は一部未反映として表示する。同じ依頼は再送しない。
- 初回の走査などで対象の資料に走査結果がない世代では、分割データの読み込みを省きます。
- 前の世代の形式の回答は再生できないため、前の世代の途中の走査と修復はこの世代で最初からやり直す。
- 根拠: mcs/patients/patient_context_plan.py、mcs/patients/patient_context_scan.py、mcs/patients/patient_context_quality_controller.py、mcs/patients/patient_context_refresh_state.py、mcs/patients/patient_context_refresh_sources.py、mcs/patients/patient_context_refresh_readiness.py、tests/patients/test_context_scan_wire.py

#### 訪問が近い患者と対応待ちがある患者の患者コンテキストを先に更新する

- 先に回す患者の集合は、在宅台帳（data/homecare.db）の予定（planned）の訪問と、原本台帳の閉じていない対応待ちの項目（followup_items）から作ります。在宅台帳は読取り専用で開き、書き込みや移行をせず、読取りは約1秒で打ち切ります。集合は保存せず、各処理が最大5分ごとに読み直します。
- 在宅台帳で保留中・未連携の患者は、訪問予定があっても集合に入りません。対応待ちの項目だけを理由に先に回すのは、在宅台帳がある環境だけです。
- 対応待ちは受信箱と同じ条件（種類を問わず閉じていない項目）です。対応待ちの患者が多いと、先に回す効果は小さくなります。通常の患者が後回しのまま止まることはなく、毎周すべての患者を1度ずつ見ます。
- 集合が途中で変わったときは、その周の中で1人を飛ばすか、もう一度見ることがあります。次の周からは新しい集合で回ります。
- 患者コンテキストの内容・指紋・プロンプト・保存形式は変わりません（meaning_contract は unchanged）。変わるのは更新の順番だけです。
- 根拠: mcs/patients/patient_context_schedule.py、mcs/patients/patient_context_refresh_selection.py、mcs/homecare/core/homecare_visit_priority.py、tests/patients/test_context_schedule.py

#### 患者一覧の検索後に集計する部屋と訪問予定を絞り込み

- 統合した部屋は両方の情報を集計します。閲覧範囲、検索条件、並び順は変わりません。
- 次回訪問日は当日以降の予定から取得します。開始時刻も表示する画面の処理は変わりません。
- 根拠: mcs/views/patient_directory.py、mcs/homecare/core/homecare_visits.py、tests/views/test_patient_directory.py

#### 取り下げた患者ファイルの削除直前に保存期間を確認

- 保存期間とファイルの参照を同じトランザクションで確認します。設定を読み取れないときは従来どおり削除しません。
- 根拠: mcs/homecare/core/homecare_files.py

#### 氏名のないMCSの部屋をIDの一部だけで拾う問題を修正

- 入力中の絞り込みと検索確定後の一覧で、表示用のMCS IDを氏名から区別します。閲覧範囲や「ID部分一致」の設定は変わりません。
- 根拠: mcs/views/patient_directory.py、mcs/views/local_chat/homecare.js、tests/views/test_patient_channels.py

#### 患者の新規登録時に病名と既往歴を入力する

- 登録画面で生年月日から年齢を表示し、連絡先や訪問先の入力欄を画面幅に合わせて並べます。
- 登録できない項目があれば、患者情報やキーパーソンだけを保存せず、入力欄に戻って修正できます。登録後の病名・既往歴の更新方法は変わりません。
- 根拠: mcs/homecare/core/homecare_conditions.py、mcs/views/local_chat/clinical.js、tests/homecare/test_homecare_conditions.py

#### MCSの患者名をひらがなでもカタカナでも探せます

- 最新の投稿順、確認項目の多い順、名前順のいずれでも、検索条件に合う患者を絞ってからページに分けます。
- IDの照合には引き続き全桁が必要です。氏名の漢字から読みを推測する機能はありません。
- 選べる患者の範囲、患者とMCSの連携候補、投稿本文と投稿者の検索条件、通知、既読化は変わりません。
- 根拠: mcs/core/patient_name_search.py、mcs/homecare/core/homecare_records.py、mcs/core/mcs_queries.py、mcs/views/local_chat_view.py、tests/views/test_patient_directory.py、tests/core/test_llm_availability.py、docs/guides/LOCAL_CHAT.md

#### 測定値を表示できない理由を区別

- 部屋を統合した場合も、それぞれで発生した理由を残します。
- 根拠: mcs/views/patient_review_view.py、tests/views/test_patient_review_view.py

#### 患者の経過から添付原本を開くときに担当範囲と部屋を再確認

- 原本を開く直前に患者と部屋の紐付け、元の投稿と添付の一致を確認します。通常のMCSの部屋から原本を開く操作は変わりません。
- 原本を開けない閲覧専用モードでは、ケアボード内の原本へのリンクを表示しません。
- 原文からMCSの詳細に移るときも、経過を表示した患者を引き継ぎます。別の列を最大化しても、原文を閉じれば確認していた項目に戻れます。
- 根拠: mcs/ops/local_chat/local_chat_files.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/app.js、mcs/views/local_chat/chat_patient.js

#### 患者の確認事項で記載対象と返信の根拠を保持

- 返信の評価状況と各返信の投稿番号、同時刻の順序が不明な場合の印を保持します。
- 根拠: mcs/views/patient_review_view.py

#### 閲覧範囲が変わった患者の投稿や処方を画面に残さない

- 事業所を絞った場合、未連携や紐付け保留中の患者には対応付けに必要な情報だけを返し、処方、訪問、アレルギー、添付などの臨床情報は開きません。
- 休日準備などで非表示にした患者名は、手元に残っていた一覧から補いません。単なる通信失敗では過去の投稿を再取得できます。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/relationships.js、mcs/views/local_chat/pharmacy.js、tests/homecare/test_patient_scope_guard.py、tests/homecare/test_pharmacy_holiday_prep.py、tests/views/local_chat_dom_checks.js

#### 事業所を絞った画面から、範囲外の患者の臨床記録が読めないようにします

- 拒否されるのは、処方・処方の写しの比較・服用の候補・カバレッジ・訪問前の情報・訪問記録とその履歴・報告書・計画書・連携の案件と文書の雛形・添付ファイル・訪問や欠席に紐づく履歴と予定など、患者ごとの臨床記録を返す読取りです。患者の登録情報・患者の一覧・連絡やタスクの一覧は、これまでどおり範囲に応じて内容が削られた状態で返ります。
- 処方や訪問・計画書の番号から患者をたどる読取りも同じ規則で拒否されます。まだ事業所の部屋に結び付いていない患者は、事業所を絞った画面では範囲外として扱われます。
- 書込みの経路にはこの変更による拒否を追加していません。書込みは従来どおり端末と職員の確認・書き込める範囲の規則が適用されます。
- 複数の患者にまたがる作業の記録（訪問の一括処理とその履歴）は、行ごとの絞り込みの設計が別途必要なため、今回の拒否の対象外です。新しい読取りが記録 id だけで患者を引く場合に検査を強制する仕組みは、後続の作業で扱います。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_patient_scope_guard.py

#### 担当解除の結果が不明なときも患者の表示範囲を再確認

- 「自分の担当」を再確認できなかった場合は前の範囲を引き継ぎません。
- 職員を変更すると患者詳細と連絡・タスクの処理を中止し、新しい職員の情報を取得します。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 患者一覧の読み込みに失敗した後もキーボードで選択できるように修正

- 患者をまだ開いていない閲覧専用画面では、確定した検索の結果が1人なら再試行後もその患者を開きます。検索語を変更した場合やID部分一致の検索では自動で開きません。
- 根拠: mcs/views/local_chat/app.js

#### 患者シート右上の「編集」から患者情報を変更

- 画面幅や氏名の長さに合わせて編集ボタンの位置を保ちます。氏名が省略されたときも、見出しを押すと氏名と台帳IDを確認できます。
- 申告のあったアレルギー・副作用はシート上部に明示します。記録のある項目を分類別に表示し、電話番号から発信できます。
- 病名の入れ替えも一度に保存できます。追加した病名を「主な病名」に選んでから外すと、直前の指定に戻ります。別の職員の更新と重なって比較画面で選び直した指定も残ります。終了日を入れた病名は選び直しません。
- 入力途中での患者の切り替え、職員の交代、再読み込みでは破棄を確認します。競合した場合は保存済みの記録と入力内容を比べ、反映後に改めて保存できます。
- 閲覧専用のときは編集ボタンを表示しません。メッセージ送信や既読化の条件は変わりません。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/patient_profile.js、mcs/views/local_chat/patient_profile.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/clinical.js、tests/views/local_chat_dom_checks.js

#### 患者の注意事項を読みながら訪問予定を待てます

- 申告の詳細は「申告・病状経過」を開くと引き続き確認できます。
- 端末で動きを減らす設定を選んでいる場合は、読み込み表示のアニメーションを止めます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/patient_profile.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 患者の時系列から取消済みの処方を除外

- 比較に使う処方をまとめて読み込みます。別の処方元の記録や臨時処方を前回分として扱いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 患者別画面と添付の閲覧範囲を統一

- 患者別画面を追加し、旧用法の経路を廃止したため、対象を宣言する読取りは共通機能69経路、薬局機能48経路です。
- 用法検索では患者の処方履歴を参照しません。患者を指定しない用法検索には引き続き対応します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_patient_scope_guard.py

#### チャットで患者情報を開くときに部屋の対応を再確認

- 統合した部屋の片方が保留になっても、有効な部屋からは引き続き患者情報を確認できます。
- 患者IDだけで開いた場合、共有部屋の投稿は個人の確認事項に含めません。
- 根拠: mcs/homecare/core/homecare_api.py、tests/views/test_patient_workspace.py

#### 施設回診の一覧・急ぎの訪問の提案・関係機関の一覧で読み直しを減らす

- その日のすべての回診の訪問を一度に読み、入居者の不在も一度にまとめて確かめます。
- 合成データで同じ日に回診が11件ある場合、問い合わせは23回から3回になりました。
- 急ぎの訪問の提案は、空きのある職員の当日の訪問件数（取りやめを除く）と氏名をそれぞれ1回の問い合わせで読みます。
- 患者の関係機関の一覧は、関係ごとに担当者を読み直さず、指定された担当者を1回の問い合わせで読みます。
- 根拠: mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_urgent.py、mcs/homecare/core/homecare_organizations.py

#### あとから未配送が確定した定期まとめの投稿を次回に引き継ぐ

- 一部でも送ったものや配送結果が不明なものは自動で送り直しません。後のまとめですでに取り上げた投稿も除きます。
- 配送結果はまとめて照会します。通知の時間と宛先は変わりません。
- 根拠: mcs/notify/notify_periodic_summary.py、tests/notify/test_notify_periodic_summary.py

#### 個人用HTTPSで台帳を編集できる場合も、自分の端末を追加する手順を確認できます

- 閲覧専用の画面では従来どおり上部の「端末を追加」を使います。接続条件、職員の権限、登録コードの有効期間、既存のセッションは変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat/staff.js、tests/ops/test_tailnet_https.py、tests/views/local_chat_dom_checks.js

#### ログイン中に別タブでログアウトしたときの画面を修正

- 別タブからのログアウト通知とログアウト先への移動を優先し、取り消した操作からの本人確認や次のリクエストを止めます。共用PCと登録コードの扱いは変わりません。
- 根拠: mcs/views/local_chat/enroll.html、tests/views/local_chat_dom_checks.js

#### 個人端末でログイン中にパスキーのエラーが出る問題を修正

- 通信が戻ったときと、ブラウザが休止したログイン画面を復元したときに、サーバーでログイン状態を再確認します。
- パスキーの確認が始まる前にエラーが出た場合も、同じサイトで有効な個人ログインを確認できた場合だけ再開します。共用PCと、本人確認の結果が不正な場合は対象外です。
- 本人確認の開始前に応答が途中で途切れた場合も、再接続後はログイン状態だけを照会します。パスキーの操作は繰り返しません。
- ログアウト時は再開を中止します。ログイン期限や端末の承認条件は変わりません。
- 根拠: mcs/views/local_chat/enroll.html、tests/views/local_chat_dom_checks.js、mcs/ops/local_chat/local_chat_passkeys.py

#### 外部アプリのリンクや更新後の再読み込みでログイン画面が出る問題を修正

- 個人端末で、サインアウト直後・登録コード付き・パスキー登録の画面を除き、同じサイト内の確認でサーバーがログインを認めた場合だけ戻ります。
- 元の画面への自動の戻りはサーバーがセッションごとに1分に1回まで認め、戻れない場合は通常のログイン画面を表示します。リダイレクトが往復し続ける状態でも、ログイン画面に留まって操作できます。制限の判定はサーバーの起動中の記憶だけで行い、ログイン画面はブラウザに情報を保存しません。
- 根拠: mcs/views/local_chat/enroll.html、mcs/ops/mcs_local_chat.py

#### ログイン済みの個人端末でパスキーのエラーが出る問題を修正

- 承認済みの個人端末で、ログイン中の職員と登録先が一致するときだけ固定URLを開き直します。本人確認の結果が不正な場合はログインを拒否します。
- 根拠: mcs/ops/local_chat/local_chat_passkeys.py、mcs/views/local_chat/enroll.html

#### 採用薬CSVの備考の改行を別の薬として扱わない

- 見返すときに元の行をたどれるように、空行や備考の改行を含む行番号を表示します。引用符の不備や先頭列の改行は取り込む前に知らせます。
- 根拠: mcs/homecare/pharmacy/pharmacy_adopted.py、tests/homecare/test_pharmacy_adopted.py、mcs/views/local_chat/pharmacy_drugs.js、tests/views/local_chat_dom_checks.js

#### 休日準備と週の訪問集計で日付を検査

- 服用開始日を1日目として数える計算方法は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 退職前に薬局の訪問作業の残件を確認

- 訪問エピソードと作業項目のAPIは、保存済みの進捗や作業の状態と併せて、現在の訪問番号・状態・種別を返します。訪問を中止しても作業を自動で完了扱いにしたり、削除したりしません。
- 患者IDを指定せずに訪問エピソードや作業項目を取得するときは、薬局の他の横断一覧と同じく、起動時の閲覧範囲外やMCS未連携の患者の氏名を伏せます。患者IDを指定して開く個別の台帳は従来どおりです。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/views/local_chat/staff.js

#### 訪問エピソードの登録・編集で未対応の指示を含む依頼を拒否

- valuesの内側と外側のどちらに未対応の項目があっても、invalid_fieldsを返します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_episodes.py

#### 一包化から外す理由の補足も前回の処方と比較

- 処方を写すときと同じ形式で理由と補足を表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 同日処方をまとめて過去の見込み日との差を計算し、日付の範囲外でも一覧を表示

- 同じ日に複数の処方があるときは、現在の見込み日と同じく対象薬のうち最後の服用終了日の翌日を基準にします。比較できる期間が2つ未満なら傾向は表示しません。
- 過去の傾向を加えた日付だけが扱える範囲を超えたときは、補正前の見込み日を残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py

#### 処方元ごとの見込み日で医院名と診療科を区別

- 処方元を区別する方法を、薬剤師が見込み日を補正するときとそろえました。台帳にひも付いていない処方元では、APIが返す識別子の形式が変わります。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py

#### 範囲を絞った起動で、薬局の確認一覧に範囲外の患者の名前を返さない

- 核の読取りから薬局モジュールの読取りへ、起動時に許可された部屋の集合を渡す。
- 範囲外の行は patient_id を残し、name を null にする。拒否はしない。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/core/homecare_api.py

#### 見込み日を過ぎた患者の一覧で、見込み日を計算できない患者を黙って除かない

- expected-overdue の応答に uncomputable（patient_id と name）を足す。
- 画面は uncomputable が無い応答を読込みの失敗として扱う。
- 根拠: mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/views/local_chat/pharmacy.js

#### 月末に確定した薬学的管理指導計画の見直し期限を修正

- 期限まで7日以内または期限を過ぎた計画を「確認が必要」とする条件は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_care_plans.py

#### 処方の保存前にアレルギー・副作用歴の変更を検出

- 患者画面で確認した情報を保存時に照合します。照合情報を送らない旧版の操作は従来どおりです。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_conditions.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_voids.py

#### 処方の明細で不正な値を空欄として保存する問題を修正

- 従来どおり空欄と未設定の値は受け付けます。処方の取消区分に一覧やオブジェクトが指定された場合も入力エラーとして返します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_rp.py、tests/homecare/test_pharmacy_voids.py

#### 処方の取消しを戻した理由を監査履歴に記録

- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_voids.py

#### 処方の訂正・取消し・復元・服用期間の確定で患者を再確認

- 患者IDと患者情報の版を受け取った場合、処方の版と同じ書き込み処理の中で照合します。従来の呼び出し方法と操作権限は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_voids.py

#### 一時台帳ごとに薬の使用回数を集計

- ファイルに保存した台帳の90日間の集計と5分間の保持期間は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_drug_search.py

#### 薬歴の訂正履歴の取得で記録を指さない ID を入力エラーにする

- 数字でない id は従来も 400 bad_request でした。
- ID の読み取りは同じ API のほかの経路と同じ homecare_records.record_id を使います。
- 次回の予定日の取得（expected-next）も、患者 ID が 0 や負の値のときは空の結果ではなく同じ入力エラーを返します。数字でない値は、これまでどおり入力エラーです。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py

#### 報告の確認中に患者名や事業所の注記が変わった場合は確定を停止

- 確認画面から受け取った照合値を確定処理の中で検査します。確定後の報告を開いたときに患者名と注記を台帳から読む仕組みは変わりません。
- 根拠: mcs/homecare/core/homecare_document_render.py、mcs/homecare/pharmacy/pharmacy_records_reports.py

#### 同じ訪問記録から同時に報告の下書きを作ったときの重複を防止

- 作成済みの件数を確認したうえで、同じ宛先の区分に別の報告を追加できます。医師宛とケアマネジャー宛は別々に数えます。
- 根拠: mcs/views/local_chat/pharmacy_reports.js、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_records_reports.py

#### 報告の患者名と事業所の注記がいつの情報かを明記

- 確定時に患者名や事業所の注記の変更が見つかったときは、別の報告で入力中の宛先を残したまま、該当する報告を読み直せます。
- 読み直した後は確定画面の見出しにも更新後の患者名を表示します。
- 根拠: mcs/views/local_chat/pharmacy_reports.js

#### 患者一覧を絞り込み直しても、開いている台帳の氏名とIDを薬局の入力に残す

- 取消し理由は見出しにまとめ、詳細にはメモと記録者を表示します。閲覧範囲、職員と登録の確認、保存時の版の照合は変わりません。
- 処方を別の患者へ写す操作は同じ版でなくなりました（changes/1084-rx-cross-patient-copy-removed.json）。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、docs/guides/LOCAL_CHAT.md

#### 共有室で受け取った連携薬局の依頼を個人の案件に転記しないよう修正

- 本文が届く前に共有室で確認した投稿も、取得後に自動で個人に割り当てません。共有室の本文取得待ちで、その後の個人室の別の依頼を止めません。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation_import.py、mcs/homecare/pharmacy/migrations/0026_cooperation_shared_source.sql

#### 処方元の統合を解除した後も別の医院の処方と比較される問題を修正

- 統合中は、患者が過去に利用した処方元の候補に統合先を表示します。
- 入力中の比較と保存時の照合で、従来の処方元台帳も医院名と診療科の両方で確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_copy.py

#### 見込み日を計算できない処方の補正が別の処方に反映される問題を修正

- 処方の編集で見込み日を計算できなくなった間は、その処方の補正を使いません。ほかの処方元の有効な補正は引き続き反映します。
- 同じ処方元の最新の定期処方で日数を再入力し、見込み日を計算できるようになると、取り消していない補正が再び反映されます。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_supply.py

#### 見込み日の補正に古い処方を指定したときの誤登録を防止

- 同日に複数の処方がある場合は、見込み日の補正を読み取るときと同じく登録順で最新の処方を判定します。複数患者をまとめて読み取る際に患者IDを一度しか列挙できない場合でも補正を反映します。
- 根拠: mcs/homecare/pharmacy/pharmacy_supply.py、mcs/homecare/pharmacy/pharmacy_expected.py

#### 用法の候補を取り込むときにファイルごとの結果と編集中の下書きを確認

- CSVの取り込みや別の画面で編集中の用法が変わったときは、入力を残して最新の内容を表示します。最新の内容を確認してから「保存する」を押すと、下書きで上書きできます。編集中に候補から外された用法には、その下書きを保存できません。
- 根拠: mcs/views/local_chat/pharmacy_usage_presets.js

#### 処方の訪問候補から過去と不在日を除き最初の空きを示す

- 開始日が空欄なら交付翌日を検索期限にしたことを表示します。不在日にかかる場合は、その日を除外したことを示します。
- 有効な担当薬剤師の割り当てがあれば担当内で、なければ薬剤師全体から探します。候補を開いても予定は登録されません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_visit_candidates.py、mcs/views/local_chat/pharmacy_history.js、tests/homecare/test_pharmacy_visit_candidates.py、tests/views/local_chat_dom_checks.js

#### 担当別の作業一覧でページをまたぐ見落としや重複を防止

- beforeとoffsetは同時に指定できません。途中で追加された作業を確認するには、最初のページから再取得が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_episodes.py、tests/homecare/test_pharmacy_episodes.py

#### 処理の診断に、患者コンテキストの処理時間と更新の遅れを出す

- 処理時間は既存のログ（患者コンテキストの pass 記録の scan_ms・work_ms・save_ms・scan_interrupts・wait_* の値）を読むだけで、新しい記録は増えません。p95 は近い順位の値です。
- 未更新は「保存済みの最新の患者コンテキストより新しい投稿がある」患者です。待機はそのうち最も古い投稿からの経過時間で、一度も作成されていない患者は最初の投稿から数えます。投稿のない患者とアーカイブ済みの患者は数えません。既存の行から出す近似で、投稿が使える入力にならない（削除済みなど）患者は未更新のまま数えます。抽出待ちかどうかは分けていません（待機理由ごとの延べは処理時間の欄に出ます）。
- 訪問・対応待ちの群は、在宅台帳で予定（planned）の訪問が今日から2日後（現場の日付）までにある患者の MCS の部屋と、閉じていない対応待ちの項目がある部屋です。在宅台帳は読取り専用で開き、書き込みや移行をしません。先に回す患者の集合（患者コンテキストの更新順）と同じ読み方を共有します。
- 閾値による判定や通知はしません。表示先は診断出力だけです。原文の到着から公開までの時間は、既存の記録だけでは出せないため含めていません。
- 根拠: mcs/ops/diagnostics/pipeline_doctor.py、mcs/homecare/core/homecare_visit_priority.py、tests/ops/test_pipeline_doctor.py

#### 投稿詳細で根拠の原文やスタンプを押した人の一覧を折りたたむ

- 投稿の比較で本文未取得の表示が重複する問題を直し、原文がない場合のボタンを「詳細を開く」にしました。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### 投稿検索でタブを切り替えても直前の検索条件を保持

- 通信が途切れた後で「もう一度読み込む」を押し、本文・添付と投稿者名のうち片方だけが再び失敗した場合も、失敗した方の案内と再試行ボタンが残ります。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/panels.js

#### 全患者検索・2部屋の測定値・職種の絞込み・古い台帳の変化ボードの表示を正しくします

- 横断検索の添付本文は、添付を開いたときに表示されるのと同じ条件（添付が保存中か本文保持中、その添付の最新の読取り結果、読取り完了）で探します。各検索語は同じページの本文に含まれる必要があります。
- 2部屋の測定値の表には、どちらの部屋の記録かを保ったまま両方の行を並べます。
- 通知・既読化・承認条件・取得範囲・既定値に変更はありません。
- 根拠: mcs/views/local_chat_view.py、mcs/views/patient_channel_view.py、mcs/views/office_report.py、mcs/views/patient_board.py、mcs/core/patient_channels.py

#### 更新前の台帳から添付ファイルも復元できるようにする

- 日次の整理と更新前の台帳コピーを同時に実行しません。利用中の添付を保管できなければ更新を中止します。取り下げ済みの参照しかない添付の欠落は更新を止めません。
- 更新後に残す世代数と手動での復元手順は変わりません。
- 根拠: mcs/core/local_backup.py、mcs/ops/update/update_apply.py、tests/ops/test_mcs_update_apply.py、tests/core/test_local_backup_homecare.py、docs/guides/BACKUP.md

#### チャットの起動と画面の切替を改善

- 範囲を指定したリンクでは引き続き対象を照合してから表示します。端末で動きを減らしている場合は回転させません。
- 患者を切り替えたときは前の患者の保存通知を消し、移動前に始めた保存の結果で現在の画面を上書きしません。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js、mcs/views/local_chat/chat.js

#### 文字を拡大しても、患者IDの末尾や投稿を閉じるボタンを確認できます

- 投稿、投稿の詳細、患者情報で同じ操作を使えます。画面の向きや文字サイズを変えると、表示できる範囲を計算し直します。
- 横向きで高さが足りないときは、下のメニューを文字中心にし、項目名と件数が重ならないようにします。表示対象、権限、登録済みのデータは変わりません。
- 根拠: mcs/views/local_chat/boot.js、mcs/views/local_chat/style.css、mcs/views/local_chat/mcs.css、mcs/views/local_chat/app.js

#### 記録や薬剤のページを送り、続きの先頭から読めます

- MCS登録データの再試行も見出しに戻ります。読み込み中にほかの操作に移ったときや詳細を閉じたときは、届いた結果へ移動しません。
- 「投稿者名の一致へ」で移動した先の見出しと最初の投稿が、横向きや文字を拡大した画面で見切れにくくなりました。検索対象、記録内容、権限、通知、既読化は変わりません。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 通知アダプターの重複した処理経路を整理

- Hermes の Slack・Discord カード処理で、停止理由のログと診断用の記録、起動の記録を共通の関数にまとめました。記録する理由の文字列と順序は同じです。
- LINE WORKS の本文・添付の分割送信で、送信ロックと429の待機を伴う呼出しを1つの関数にまとめました。待機の条件と回数は同じです。
- LINE WORKS の個別トークで、入力中フォームの保存キー、操作者の識別子、10個ずつのボタン送信を共通の関数にまとめました。保存キーとボタンの順序は同じです。
- LINE WORKS アダプターの常駐処理で、受け取った操作の処理と status の件数集計を別の関数に分けました。処理の順序と表示する JSON は同じです。
- LINE WORKS の認証情報の初回登録で、保存先フォルダと設定が途中で変わっていないかの確認を1つの関数にまとめました。確認する時点と、変わっていたときに保存しないことは同じです。
- Discord を MCS 単体で動かすときの /mcs・/mcs-summary で、接続が変わったときの案内と、更新中に受付を止めたときの案内を共通の関数にまとめました。文言と送り先は同じです。
- Slack と Discord の遅れて届く応答で、結果が揃ったかどうかの判定を共通の関数にまとめました。判定の条件は同じです。
- MCS 単体動作の常駐処理で、定期実行の記録と状態ファイルの書込み・失敗時のログを1つの関数にまとめました。書き込む内容と権限（0600）は同じです。
- Slack の遅れて届く応答を送る処理を、送ってよいかの確認、スタンプ押下の結果、入力フォーム、計測表示の確認、表示の送信という段階ごとの関数に分けました。確認の条件、送る文言と順序、記録の消し込みの時点は同じです。
- MCS 単体動作の常駐処理の起動と停止で、データフォルダの確認、単一起動のロック、接続処理の終了記録と起動、終了時の予約解除とシグナルの復元を別の関数に分けました。確認の順序、エラーの種類、停止時の待機と後始末の順序は同じです。
- Slack・Discord・LINE WORKS 共通の本文・添付の送信で、別のカードが持つ過去の投稿の判定、Discord のファイルのまとまり、送信済みの部分の記録を別の関数に分けました。送る部分と順序、再送しない条件は同じです。
- 根拠: hermes_plugin/card_workers.py、adapters/lineworks/delivery.py、adapters/lineworks/actions.py、adapters/lineworks/__main__.py、adapters/discord/standalone.py、adapters/common/text.py、adapters/slack/actions.py、adapters/discord/actions.py、mcs_standalone/runtime.py、adapters/common/worker_parts.py

#### 通知の送信前チェックを整理

- 入力形式、解析状況、表示できる分量、投稿ごとの送信計画を順に検証します。
- 通知を作る側と受け取る側で解析状況の集計と表示名をそろえ、旧版の表記も作成時の条件で検証します。
- カードをページに分ける処理と送信前の検証で、引用、区切り線、原文、注記の文字数を同じ方法で数えます。
- SlackとDiscordで添付の識別情報を照合する項目を共通化し、Slackの旧形式の検証も残しました。Discordの受領記録は送信時と同じファイル数と1ファイルあたりの容量の上限で検証します。
- 通知カードの文字数計算は、mcs側だけを取り出す更新経路でも読み込めるよう、mcs側の契約として置きます。
- 根拠: adapters/common/spec.py、adapters/common/provider_spec.py、adapters/common/card_budget.py、adapters/discord/cards.py、mcs/notify/notify_card_budget.py、mcs/notify/processing_route.py、mcs/notify/notify_render.py、mcs/notify/notify_render_layout.py、mcs/notify/presentation/present_discord.py、mcs/notify/notify_parts.py、mcs/notify/notify_part_order.py、mcs/notify/notify_transport_settle.py

#### SlackとDiscordの通知処理の起動と停止を整理

- 起動時の記録の照合、送信許可の確認、処理中のキャンセルとロックの解放を共通化しました。
- Slackの接続先を確認し直すときは、完了済みの記録の照合を繰り返しません。Discordの接続が閉じたときは後継に引き継ぎます。
- 根拠: adapters/common/worker.py、adapters/discord/tasks.py、adapters/slack/tasks.py

#### クラウド解析の送信と記録の手順を整理

- 1回の送信、応答の検証、再試行までの待ち時間の計算を分けました。
- 予算の確保中に送信条件が変わった場合と期限が切れた場合は、同じ手順でその回の未送信を記録します。
- 処理ごとの用途を一か所で定義し、通常の振り分けと障害時の切り替えで同じ送信条件を確認します。過去の契約に基づく回答の復旧条件は維持しています。
- 未送信と課金前の拒否を判定するとき、同じ予約の結果と破棄記録をまとめて確認します。記録の欠落、重複、破損がある場合の再送制限は変わりません。
- 過去の契約を復元する処理と、復元した契約が元の入力に対応するかを照合する処理を分けました。添付の文字認識についても、以前の形式の記録を引き続き照合します。
- 解析の開始時に使う契約の決定と、送信を止めた理由の判定を分けました。送信先を固定した処理は、その送信先の最新の設定で送信可否を確認します。
- 回答を受け取った時点と、その記録を保存し終えた時点を区別しました。保存に失敗した場合は送信済みの可能性を残し、引き続き二重送信を防ぎます。
- 新しい送信でだけ必要な期限や予算の確認を、保存時にも行う利用範囲や入力の確認と分けました。回答の受信後に送信期限が切れても、それだけで回答を破棄することはありません。
- 保存した回答の復旧、新しい送信の可否の判定、送信を分けました。履歴を読むときに一時的にDBがロックされていた場合は、時間に余裕があれば同じ接続で一度だけ読み直します。
- メッセージと添付ページのどちらも、ローカル処理に切り替えた記録が元の予約と対応するかを同じ手順で確認します。対応が不明な場合は引き続き保留します。
- 重複送信を防ぐ判定の中で、同じ予約を二度解析しないようにしました。次の判定では改めて最新の記録を確認します。
- 同じ依頼かどうかの判定と再試行の判定を分けました。未着の回答を待った時間は、ローカル処理への切り替えを調べるときだけ確認します。待ち時間だけを理由に再送することはありません。
- 根拠: mcs/llm/transport/cloud_client.py、mcs/llm/cloud_profile_contract.py、mcs/llm/cloud_inference.py、mcs/llm/cloud_request_guard.py、mcs/llm/cloud_usage_accounting.py、mcs/llm/cloud_usage_record.py

#### 台帳まわりの共通処理を整理

- 日本時間の定数を独自に持つモジュールの説明を、実際に定義しているモジュールの一覧に合わせました。
- 保持期間を過ぎた利用受領を削除するときの JSON の読み取りと、残す受領の種類を1か所にまとめました。残す受領と削除する受領の判定は変わりません。
- 毎日の台帳保守で SQL の実行を期限で止める処理を、ほかの保守処理と同じ共通の手順に揃えました。止める時刻と確認の間隔は変わりません。
- 実行ログの切り替えを途中から再開するとき、退避済みのファイルと現在のファイルを同じ手順で照合します。照合する項目と、食い違ったときに止める動作は変わりません。
- プロバイダー設定の読み取りで、まだ作られていないフォルダーを扱う手順と、保存直後に内容を読み戻して確かめる手順をそれぞれ1か所にまとめました。確認する内容と失敗時に止める動作は変わりません。
- 台帳と在宅記録のバックアップで、ファイルの大きさの読み取り、空き容量が足りるかの確認、日次コピーの種類の決め方をそれぞれ1か所にまとめました。所要時間の見積もりと、空き容量が足りないときに見送る条件は変わりません。
- 表示用スナップショットの公開で、コピーと検証にかかった時間を一度だけ計算し、失敗時の記録と成功時の記録で同じ値を使います。記録される項目と値は変わりません。
- 根拠: mcs/core/site_time.py、mcs/core/history_retention.py、mcs/core/maintenance.py、mcs/core/run_log.py、mcs/core/provider_settings_files.py、mcs/core/provider_settings_read.py、mcs/core/local_backup.py、mcs/core/snapshots.py

#### 外部搬出と薬剤照会の内部処理を整理（動作の変更なし）

- 外部搬出の記録（export_delivery）で、送り先の束縛確認・受け渡し用コピーの片付け・拒否時の監査記録・journal のパスをそれぞれ1か所にまとめ、配送処理から承認との照合と再送しない場合の判定を別の関数に分けました。確認の順序・記録する内容・返す結果は変わりません。
- 参照用の受信側（c1_receiver）で、保存状態の検証と表示用の組み立てを役割ごとの関数に分け、レコード種別ごとの件数の数え方を c1_envelopes の1つの関数にまとめました。受領記録の件数・状態の検証結果・表示内容は変わりません。
- 搬出レコードの選択（c1_records）で、本文とメッセージを対応づけるキー（世代・患者・メッセージ）の作り方を1か所にまとめました。選ばれるレコードと件数は変わりません。
- 薬剤言及履歴（drug_timeline）と患者横断の一覧（drug_patients）で、添付OCRの有効判定・対象者の区分・検索名の長さ上限を共通化し、現行抽出の読取りをLLM抽出と意味解析の分岐ごとの関数に分けました。患者横断の一覧は取得失敗ジョブの件数を患者ごとに数え直さず1回の集計で読みます。表示される項目・件数・説明文は変わりません。
- 薬剤辞書（drug_map）で、承認済みの設定辞書を選ぶ判定を approved_configured にまとめ、照合中の辞書（active_dictionary）と医薬品の共通入口（drug_catalog）が同じ判定を使うようにしました。辞書の要約（識別子・SHA256・承認の有無・出典）と辞書ヒントの束縛情報（drug_mentions）の組み立ても1か所にまとめました。辞書の読込み・承認・有効化の条件、照合結果、意味解析の指紋に入る値は変わりません。
- 根拠: mcs/export/export_delivery.py、mcs/export/c1_receiver.py、mcs/export/c1_envelopes.py、mcs/export/c1_records.py、mcs/medications/drug_timeline.py、mcs/medications/drug_patients.py、mcs/medications/drug_map.py、mcs/medications/drug_catalog.py、mcs/medications/drug_mentions.py

#### 投稿と添付の抽出処理で重複した照会と判定を整理

- 途中結果の品質確認の由来と修復の記録を確かめる処理と、採用した途中結果を集める処理で、同じ投稿の途中結果の行を読む照会、行の形と持ち主の確認、記録された応答の証跡の照合を共通化しました。
- 抽出処理の冒頭で古い抽出結果を掃除する処理から、進み具合の記録を読む部分と、1件の結果について依存の喪失を記録して削除（または無効化）する部分を分けました。掃除する範囲、時間の上限、時間切れのときに巻き戻す範囲は変わりません。
- 添付の有料クラウド結果を受け取り直すときと、以前の形式の予約記録を探すときに、受け入れる入力の結び付け（現在の形式と、ローカルの抽出結果から作る以前の形式）を同じ関数で作るようにしました。受け入れる値は変わりません。
- 抽出結果の保存と、途中結果をまとめて採用する保存で、履歴の変更を記録して保存した行を読み直す処理を共通化しました。
- 抽出の評価ベンチで、正解ラベルが持つ欄の一致と「未確認」の印の一致を調べる判定を共通化しました。採点の結果は変わりません。
- 抽出を並列に始める前の出力形式の確認で、その結果を接続先の状態（到達不能・利用不可・通信の失敗・応答あり）に読み替える判定を独立した関数に分けました。読み替えの規則は変わりません。
- ローカルでの作り直しの対象かを調べるときに、途中結果と保留の記録から作り直しの印を読む処理を共通化しました。
- 根拠: mcs/extract/llm/extract_llm_proofs.py、mcs/extract/llm/extract_llm_selection.py、mcs/extract/attachment_cloud_identity.py、mcs/extract/attachment_paid_results.py、mcs/extract/llm/extract_llm_store.py、mcs/extract/eval/extract_bench.py、mcs/extract/llm/extract_llm_runner.py、mcs/extract/llm/extract_llm_local_rebuild.py

#### 長い投稿を分割して抽出する処理を整理

- 後続の区間に必要な初回処理の時間を確保し、残りの時間内で再確認します。
- 応答を検証する処理と、さらに分割する条件を初回と再確認で共通化しました。別のモデル設定で再確認した結果を採用するときは、引き続き予約と応答の対応を検証します。
- 根拠: mcs/extract/llm/extract_llm_engine.py

#### 投稿抽出の照会と集計の重複を整理

- 抽出対象の選択で、承認済みの再抽出を足したときの新着件数の数え方と、分担の条件を共通化しました。
- 失敗した抽出の再試行回数・混雑による免除回数・定期的な再開回数を読む照会と、再開対象を選ぶ照会と件数の条件を共通化しました。
- 抽出の進み具合を確かめる処理で、修正の適用失敗の判定と、処理待ち・要確認を調べる条件を1件ずつの確認とまとめた確認で共通化しました。
- 1回の抽出処理で、後回しにした件数と理由を数える処理を1か所にまとめました。数える件数と理由の分類は変わりません。
- 抽出結果を保存した直後に、元の投稿が変わっていないことと保存した行を確かめる処理を、規則による抽出・LLM抽出・保留・失敗の記録で同じ関数にまとめました。
- 添付の文字認識で、記録された時刻が0以上の有限な数かどうかの判定と、認識エンジンのプロセスを止める処理を共通化しました。有料の添付結果の識別情報の検証は、既存のハッシュ形式の検証を使います。
- 長い投稿の途中結果のうち、同じ本文・版・文脈に結び付いたものを選ぶ判定を、途中結果の読み込みと削除で共通化しました。
- 根拠: mcs/extract/llm/extract_llm_selection.py、mcs/extract/llm/extract_llm_errors.py、mcs/extract/llm/extract_llm_progress.py、mcs/extract/llm/extract_llm_runner.py、mcs/extract/llm/extract_llm_proofs.py、mcs/extract/llm/extract_llm_store.py、mcs/extract/attachment_ocr.py、mcs/extract/attachment_paid_results.py、mcs/extract/llm/extract_llm_prepare.py

#### タスクの通知と元の連絡を参照する処理を整理

- 個別連絡への返信は、親の連絡の送信者と宛先を確認します。部屋の範囲と、連絡や親の連絡がアーカイブされていないことも照合します。
- タスクの担当割当、メンション、状態変更、コメントの通知に、保存したタスクの情報を使います。担当割当の通知が届いた人には、同じ操作でメンションを重ねて通知しません。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_tasks.py

#### 在宅記録の入力チェックを共通化

- 任意のIDは未入力と不正な値を区別し、数値の文字列や真偽値を引き続き拒否します。
- チェックリストの番号付けと、薬局連携で登録する日付の検証について、重複していた処理をまとめました。
- 根拠: mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_tasks.py、mcs/homecare/pharmacy/pharmacy_cooperation.py

#### 在宅業務の連絡で宛先の確認と保存を共通化

- 本文を編集しても、手動で選んだ職員は宛先に残ります。元の「@当番」を残した場合は、当番が不在だった場合も含め、投稿時の宛先を維持します。
- 個別連絡の返信は、親投稿の送信者と現在の宛先に限定します。
- 新規投稿、返信、編集の通知には、保存した投稿の送信者名と関連先を使います。通知の優先度と重複を防ぐ条件は変わりません。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_notifications.py

#### 在宅記録の薬局連携・病名などの更新処理の重複を整理

- 構造化薬歴の編集・確定・訂正は、訪問の版、記録の版、記録の状態の順に確かめる処理を共有し、本文の書換えも1つの処理で行います。
- 処方の編集・取消し・期間確認は、取消し済みかどうかを版より先に確かめる処理を共有します。
- 病名とアレルギー・副作用歴の編集と終了は、行の読取りと版の確認を共有します。終了済みのアレルギー行を再び終了しようとしたときの応答も従来どおりです。
- 会議・定期訪問・薬学的管理計画・報告・処方の複製・病名の主病名・職員の確認で、画面が示した版を照合する処理を共通化します。版がない、または整数でないときは従来どおり競合として扱います。
- 根拠: mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/core/homecare_conditions.py、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_meetings.py、mcs/homecare/core/homecare_series.py、mcs/homecare/pharmacy/pharmacy_care_plans.py

#### 在宅記録の統計で同じデータの読み直しを削減

- 週と月にまたがる訪問を一度に読み、職員ごとの週間件数と今月の実施件数を各集計で共有します。
- 職員の稼働設定は一括で読み、次の予定がない患者の一覧は前回の訪問から日数がたった患者の集計にも使います。
- 根拠: mcs/homecare/core/homecare_stats.py、mcs/views/office_report_homecare.py

#### 患者概況の作成と通知の送信前に行う取り込み状況の確認を整理

- 本文と添付から読み取った情報について、対象の投稿ごとに保留と保存失敗の記録を確認します。
- 通知の各部分を送信する直前に、関連する会話の保存失敗をまとめて照会します。判定対象が65件以上の場合や会話を特定できない場合は、引き続き患者単位で変更を確認します。
- 根拠: mcs/patients/patient_context_refresh_readiness.py、mcs/patients/patient_context_progress.py、mcs/notify/notify_flush.py、mcs/semantic/semantic_intake_unstored.py

#### 患者一覧と未読メッセージを保存する手順を整理

- 一覧の登録では取得状況を保ち、未読メッセージの取得で再登場した患者はアーカイブから戻す動作を維持しています。
- カルテIDが変わるときは、以前のカルテを参照していた解析結果の記録と患者情報の更新を一緒に保存します。途中で失敗した場合は両方を取り消します。
- 未読投稿に続いて通知する直近の投稿や返信をまとめて確認します。通知の順序や期限、初回取り込みの過去分を通知から除く条件は変わりません。
- 返信本文を取得できたときの完了処理を1回にまとめました。返信の一部しか届かなかったときは、保存済みの本文を確認して再取得の要否を判断します。
- 投稿の更新時に、表示名や時刻の表記だけが変わった場合と、本文や返信先が変わった場合を区別します。取得済みの全文を抜粋で上書きせず、本文を元に戻した編集も履歴に残す動作を維持しています。
- 再登場した添付の保存先をまとめて調べ、ファイルが手元にある場合に限って再利用します。文字認識の結果を照合するときは、原本を保存期限後に削除した添付も引き続き対象に含めます。
- 根拠: mcs/core/ledger.py、mcs/core/ledger/ledger_capture.py、mcs/extract/attachment_ocr.py

#### 投稿の保存前後で再解析の要否をまとめて確認

- 投稿ごとの照合とスレッド全体の照合で、本文、送信者、更新履歴、取り下げられていない添付を同じ手順で読み取ります。返信先が変わった場合は、元のスレッドと新しいスレッドの両方を確認します。
- 解析ジョブを再登録するときの通知対象と再試行の判断を分けました。変更のないスレッドを分割して再解析する場合は、それまでの試行回数と待ち時間を引き継ぎます。
- 一括登録では同じ処理内でデータベースの構造を確認した結果を再利用します。投稿ごとの保留や保存失敗は登録の直前に確認し、保留解除時の照合と承認の条件も維持しています。
- 登録済みジョブを検証した結果をそのまま更新に使います。内容を確認できないジョブには手を加えず、新しい投稿の解析依頼を保留として保存します。
- 根拠: mcs/core/ledger/ledger_capture.py、mcs/core/ledger/ledger_semantic_sources.py、mcs/semantic/semantic_intake_hold.py、mcs/semantic/semantic_intake_unstored.py

#### シグナル・スタンプ・クラウド解析の処理の重複を整理

- スタンプを押した人の氏名を上限付きで並べる処理を、投稿ごとの行とスレッド投稿の行で共通にしました。表示される文字列は変わりません。
- 画面からのスタンプ操作で、待ち行列への登録時と送信直前に行う投稿の状態確認（観測済みか、取り消す自分のスタンプがあるか）を1つの関数にまとめました。返す拒否コードと確認の順序の結果は変わりません。
- 処方期間の終了間近と期間切れの2つのシグナルで、患者本人の期間表現を読む処理を共通にしました。読む順序と照会の回数は変わりません。投稿途絶のシグナルは、いつもの投稿間隔の中央値を既存の共通関数で求めます。
- 却下済みのシグナルが同じ根拠で再び見つかった件数を部屋ごとの日別記録へ足す処理を、シグナル評価の本体から独立した関数に分けました。記録の形式と書き込む時点（評価と同じトランザクションの最後）は変わりません。
- シグナルが解消したときに記録する理由（依頼の状態変化、根拠の投稿の削除や経過、返信の観測など）の判定を、依頼・投稿・応答の種類ごとの関数に分けました。判定の順序、記録される理由、測れなかったときの扱いは変わりません。
- クラウド解析の背景処理が1回ごとに出す実行記録（cloud_backlog_pass）の組立てを、処理の繰り返し本体から独立した関数に分けました。記録の項目、順序、値の範囲の制限は変わりません。抽出・意味解析の解釈は変わらないため、候補の指紋を進めません。
- クラウド利用量の月次集計で、前の期間の予約に結び付く遅れた結果の検証と、検証できないときに返す空の報告を、全件集計と差分集計で共通にしました。集計の照会文、金額、検証の条件は変わりません。
- 承認済みの原文範囲の確認で3か所に書かれていた、投稿からスレッドの根を引く照会を1つの関数にまとめました。照会文は変わりません。
- クラウド解析の対象を選ぶときの原文範囲の確認で、スレッドごとに同じ根の照会を2回行っていたのを1回にしました。同じ読取り時点の中で読んだ値を使い回すため、選ばれる対象は変わりません。
- 根拠: mcs/stamps/stamp_format.py、mcs/stamps/stamp_write.py、mcs/signals/signal_detectors.py、mcs/signals/mcs_signals.py、mcs/llm/cloud_backlog.py、mcs/llm/cloud_usage_tally.py、mcs/llm/cloud_history_scope.py、tests/llm/test_cloud_continuous_scope.py

#### 通知の本文と添付の送信計画を整理

- 通知カードの内容を照合する項目は、送信計画の作成時と送信前の検証時で共通です。
- 本文の分割、送信上限の確認、更新先の選択を分けました。古い本文を差し替えるときは送信履歴を一度だけ振り分け、投稿ごとに確認します。
- DiscordとLINE WORKSで元の投稿と添付の並び順を決める処理を共通化しました。Discordでは送信済みの添付をまとめて照合します。
- Slackの返信では親投稿と返信の履歴をそれぞれ一度だけ読み、どちらの添付を参照するかを統一します。
- 送信済みのファイルと取得失敗を知らせたメッセージを区別し、削除済みのローカルファイルを開かずに再利用できる条件を維持します。
- Slackの添付をまとめる指定が元の通知データに書き戻される問題を修正しました。
- Slackで端末から削除済みの添付を再利用するときも、ファイルをまとめて送る分を含めて上限の256件を確認します。上限を超える通知は送信前に保留します。
- 根拠: mcs/notify/notify_parts.py、mcs/notify/notify_attachment_reuse.py、mcs/notify/notify_part_order.py、mcs/notify/notify_card_notices.py

#### 通知の照会と表示用の補助処理を共通化

- 送信済みの通知とその分割部分を1件読む照会を、復旧・本文照合・追跡確認・カード更新で共通の関数から行います。
- 初回履歴カードの表示状態を保存する処理を一つにまとめ、保存する文字列を一度だけ作ります。
- 複数の投稿をまとめたカードで対象の投稿を指定する条件の組み立てを、依頼・反応・服薬・確認の照会で共通にします。
- 患者情報の一覧で日時を表示する整形を一つの関数にまとめます。表示形式は変わりません。
- 送信状況が確認できない通知の経過時間の計算を、復旧の候補一覧と配送状況の確認で共通にします。
- 送信状況が確認できない通知を確認済みにする操作で、人が承認する操作と自動で閉じる操作の依頼形式の検査を共通にします。人の承認（--confirm-human と理由）の要求と受領記録は変わりません。
- カードの「全文を表示」と「確認」の操作で、押したボタンが指す表示内容の記録を読む処理を共通にします。記録がない場合や無効になった場合は、従来どおり操作を受け付けません。
- 自動確認で使われていなかった内部関数を削除します。
- 根拠: mcs/notify/notify_scope.py、mcs/notify/notify_recovery.py、mcs/notify/notify_body_coverage.py、mcs/notify/notify_tracking_ack.py、mcs/notify/notify_card_renders.py、mcs/notify/notify_history.py、mcs/notify/notify_card_identity.py、mcs/notify/notify_card_footer.py、mcs/notify/notify_action_context.py、mcs/notify/notify_actions.py、mcs/notify/notify_views.py、mcs/notify/notify_values.py、mcs/notify/notify_delivery_health.py、mcs/notify/notify_auto_verify.py

#### 通知の受領処理で呼び出し元の未確定の更新を保護

- 通知本体と同じく、受領処理を開始する前に実行中のトランザクションを検出し、呼び出し元にエラーを返します。
- 次の通知の準備に失敗した場合の処理をまとめました。表示内容の生成に失敗した場合は受領記録を残し、保存先の一時的な障害では受領処理全体を再試行できるようにします。
- スレッドの作成失敗が確定した場合に、未配信の添付を別の通知に回す処理を整理しました。結果が不明な場合や外部共有による保留中は、引き続き添付を送りません。
- Discordの添付をまとめて確認するとき、送信先の投稿と各ファイルの記録を一度に取得します。ファイル名、サイズ、順序、送信先の一致を引き続き確認します。
- 根拠: mcs/notify/notify_transport.py、mcs/notify/notify_transport_settle.py、mcs/notify/notify_part_receipts.py、mcs/notify/notify_cmds.py、mcs/core/ledger/attachment_followups.py

#### 運用通知の集約対象を同じ送信範囲に限定

- 同日の件数、最初に受理した通知、未送信分をまとめて確認します。バックアップは保存日とSHA-256、更新は通知の種類と登録日で引き続き区別します。
- 重複する未送信分をまとめて更新します。途中で保存に失敗した場合は要約の書き換えも取り消します。
- 根拠: mcs/notify/notify_ops_aggregation.py、mcs/core/notify_outbox_contract.py

#### ケアボードの操作受付と運用コマンドの重複した処理の整理

- ケアボードの確定要求で、操作者名（homecare: と職員ID）の作り方と、要求の形・payload_hash・コマンド名・操作者の照合を、依頼・巡回・締め・スタンプ・通知取消で同じ関数にまとめました。各操作に固有の検証と事業所範囲の確認はそれぞれに残しています。
- 巡回と締めで、原本の台帳を読取専用で開く処理と、巡回の確認記録の受付フォルダーの選び方を1か所にまとめました。
- 未完了の対応候補を ID で引く照会を、依頼の追跡と外部対応の記録で同じ関数にまとめました。
- シグナルの却下と外部対応の記録で、最新のシグナルの照会・事業所の照合・表示した行の固定・open 状態の確認を1つの関数にまとめました。
- 設定の適用と Jev モデルの設定で、最新の適用済み受領記録の照会を同じ関数にまとめました。更新の適用の事前の再送確認も、既存の再送照会の関数を使うようにしました。
- クラウド観測（cloud observe）で、実行ログ1行の表示内容の組立てを別の関数に分けました。表示内容と途中で止まったときの扱いは変わりません。
- Slack チャンネル設定の計画ハッシュを共通の mcs_util.payload_hash で計算するようにしました。計算結果は同じで、保存済みの計画とそのまま照合できます。
- 根拠: 24302c8b5、d75fa9474、2439b90db、d4ac67fdb、5c90ece83、9f8b487d9、bc32d5d38、29fca6907、mcs/ops/local_chat/local_chat_requests.py、mcs/ops/local_chat/local_chat_rounds.py、mcs/ops/local_chat/local_chat_closing.py、mcs/ops/local_chat/local_chat_stamps.py、mcs/ops/local_chat/local_chat_notifications.py、mcs/ops/commands/mcs_operations.py、mcs/ops/commands/mcs_requests.py、mcs/ops/commands/request_loops.py、mcs/ops/settings_ops.py、mcs/ops/setup/jev_model_setup.py、mcs/ops/setup/slack_channel_setup.py、mcs/ops/cloud_cli.py

#### 運用コマンドの重複した処理の整理

- 意味解析の観測で、予算がないときに使う何もしない文脈を標準ライブラリのものに置き換えました。
- 更新の復元で、途中で止まった復元の作業用コピーを、自分のものと確かめられたときだけ消す処理を、次の復元の前と復元の後で共通化しました。確かめられないときに残して止める扱いは変わりません。
- 更新の復旧で、止まった更新記録から通知の重複を防ぐ鍵と再起動の鍵を作るハッシュ計算を1つにまとめました。鍵の値は変わらず、復旧ツールと同じ鍵を使い続けます。
- バックアップの記録で、復元訓練の記録名を作る処理と、理由のハッシュ計算・ハッシュ値と保存名の形式の検査を、既存の共通関数にまとめました。記録の内容と受け付ける形式は変わりません。
- 復元の同意待ちの配置で、ledger だけを置く処理を、ledger と在宅業務のデータをまとめて置く処理の1件の場合として扱うようにしました。書き出すファイルと同意待ちの記録の順序は変わりません。
- 常駐サービスの設定で、launchd の処理を止めて停止を確かめる手順を、読み込み直し・不要な処理の停止・以前の実行方式の停止で共通化しました。停止を待つ時間と、確かめられないときに設定を残す扱いは変わりません。
- 認証情報の設定画面で、接続先の入力手順を子プロセスで開く処理と、開いた後に設定が変わっていないかの確認を共通化しました。表示と終了コードは変わりません。
- 暗号化バックアップの検証と復元で、復号から確認レポートを作るまでの共通の前半を1つの関数にまとめました。期限切れの世代を使うときの記録と、添付を含む形式の扱いは変わりません。
- 復元の承認で、私有ファイルを読みながらハッシュを計算し読取り中に変わっていないことを確かめる処理を、記録の読取りとバックアップの構成記録の読取りで共通化しました。大きさの上限と、変わっていたときに止める扱いは変わりません。
- バックアップの準備確認で、ledger と在宅業務のデータの静的コピーを点検する前後の確認（私有の通常ファイルか、点検中に変わっていないか）を共通化しました。
- 根拠: mcs/ops/semantic_observe.py、mcs/ops/update/update_restore.py、mcs/ops/update/update_lifecycle_context.py、mcs/ops/backup/backup_evidence.py、mcs/ops/backup/held_restore.py、mcs/ops/services/service_launchd.py、mcs/ops/services/service_management.py、mcs/ops/setup/credential_setup_menu.py、mcs/ops/mcs_backup.py、mcs/ops/mcs_restore.py

#### 更新・初期設定・診断コマンドの重複した処理の整理

- Slack のまとめ配信チャンネルの作成記録の検査で、接続先・招待する利用者・作成の受領記録の確認を、患者・システムのチャンネルの作成記録と同じ関数で行うようにしました。受け付ける記録は変わりません。
- 更新コマンドの自動更新の撤回・同意の確定・同意内容の取得で、更新の記録がまだ新しい形式へ移っていないときに「利用できない」と表示して止める確認を1つにまとめました。表示と終了コードは変わりません。
- 初期設定・設定編集・意味解析の情報源の切替で、設定ファイルへ書く本文の作成と大きさの上限の確認を1つの関数にまとめました。書く内容と、上限を超えたときのエラーの理由はそれぞれ変わりません。
- 遠隔接続の設定で、旧版が公開していたTCPポートの一覧の作り方と、公開停止後の設定の消去を、既存の保存処理と共通にしました。停止を確かめる手順と、保存できないときの表示は変わりません。
- 初期設定で環境変数から受け取るAPIキーの名前と形式の確認を、APIキーの対話入力と同じ一覧・同じ確認にしました。受け付けるキーと表示は変わりません。
- 環境の診断で、プロセスの開始時刻と親プロセスを ps で調べる手順（期限の確認・英語表記での実行・失敗の判定）を1つにまとめました。結果と期限切れの扱いは変わりません。
- 自動更新の隔離起動で、常駐サービスの一覧ファイルの読取りを、起動記録の読取りと同じ大きさの上限付きの関数で行うようにしました。読めないときに止める扱いとエラーの理由は変わりません。
- 動作診断で、共有用と JSON の出力の切替と、回復用サービスの設定ファイルの場所を、それぞれ1か所で作るようにしました。出力と判定は変わりません。
- 自動更新の準備・開始・実行許可の受取りで、同意が有効期限内かと保守時間帯内かの確認を1つの関数にまとめました。確認の順序、その時点の時刻で確かめること、止めるときのエラーの理由は変わりません。
- 根拠: mcs/ops/setup/slack_channel_setup.py、mcs/ops/setup/slack_summary_channel.py、mcs/ops/update/update_cli.py、mcs/ops/setup/config_edit.py、mcs/ops/setup/setup_config_snapshot.py、mcs/ops/setup/setup_fact_source.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/api_key_setup.py、mcs/ops/setup/setup_integration.py、mcs/ops/diagnostics/environment_diagnostics.py、mcs/ops/update/release_quarantine.py、mcs/ops/setup/setup_doctor.py、mcs/ops/update/release_auto_owner.py

#### 患者の経過まとめと患者情報の読取りの重複処理を整理

- 患者の経過まとめの内容指紋（content_fingerprint）を、保存・更新・最新判定の3か所で同じ関数から計算します。計算方法と保存する値は変わりません。
- ケアの出来事と測定値の読取りで別々に書いていた、承認済み（canonical）の解析結果の検証（方針・原文との結び付き・スレッドの指紋・再投影・原文の版・引用の位置）を一つの関数 measurement_sources.canonical_source_chain にまとめました。検証の順序と、失敗時に結果を使わない扱いは変わりません。
- ケアの出来事の読取りで、確認する投稿（1人あたり最大200件）ごとに行っていた承認済み解析結果の有無の照会を、同じ読取りの中の1回の照会にまとめました。数える件数と表示は変わりません。
- 患者概況の生成枠の読取り（patient_context_quota）で3か所に書いていた列リストを一つにまとめ、OCR 文書の読取り（ocr_document_reader）は患者の読取り範囲の確認を共通モジュールから直接読み込みます。動作は変わりません。
- 通知カードを描くときの測定値の推移の保存確認で、スレッドの投稿ごとに2回ずつ行っていた照会（原文と解析結果の識別、保存済みの推移）を、それぞれ1回の照会にまとめました。保存する推移と再保存の条件は変わりません。
- 根拠: mcs/patients/rollup.py、mcs/patients/rollup_coverage.py、mcs/patients/rollup_scan.py、mcs/patients/measurement_sources.py、mcs/patients/care_event_sources.py、mcs/patients/measurement_trend.py、mcs/patients/patient_context_quota.py、mcs/patients/ocr_document_reader.py

#### 意味解析の実行条件と待ち状況の集計を整理

- 過去分の処理では1日の上限の10％を切り上げて新着用に残します。患者概況の要約確認は引き続き1日の上限まで利用できます。
- 推論やクラウド処理の候補選択で実行ロックを解放する処理をまとめました。再取得できない場合は引き続き書き込みを止めます。
- 実行前の保守処理の順序を保ち、待ち件数と最も古いジョブの待ち時間を同じ時点のデータから集計します。
- 古い入力を修復する前後にジョブを読み直します。修復の判定は引き続き1回の処理につき1件までです。
- ローカルモデルが受け取れる引数を一度に確認します。タイムアウトと出力上限の指定方法や、実行時間の集計方法は変わりません。
- 長い出力を後回しにできる回数の予約と取り消しで、同じ手順で保留状態を確認します。保留中の予約は引き続き残します。
- 処理中に設定を変更した場合、引き続き次のジョブから判定先と実行条件を確認します。
- 経過時間、利用量、保存できた成果の集計をジョブごとにまとめました。利用量の集計対象と試行回数の数え方は変わりません。
- 根拠: mcs/semantic/semantic_policy.py、mcs/semantic/semantic_drain.py、mcs/semantic/semantic_drain_accounting.py、mcs/semantic/semantic_jev_window.py、mcs/semantic/semantic_scheduler_state.py、mcs/semantic/semantic_due_selection.py、mcs/semantic/semantic_reprocess.py、mcs/semantic/semantic_runtime.py、mcs/semantic/semantic_local_jev.py、mcs/semantic/semantic_job_processor.py、mcs/ops/cloud_cli.py

#### 解析ジョブの再試行前と保存時の確認を統一

- 保存先の文字コードに合わせて容量を確認します。解析のバージョンが重複している場合は、従来どおり操作を受け付けません。
- 根拠: mcs/ops/commands/operation_contract.py、mcs/ops/commands/mcs_operations.py、adapters/common/human_commands.py

#### 意味解析の結果の確認と保存の重複を整理

- 要約の確認結果（合格・確認省略）が現行かを調べる処理を一つにまとめました。対象のスレッドを読む手順と失敗時の扱いは変わりません。
- 通知の送信直前の確認で、送信を見送るか処理中の送信を止めるかを選ぶ処理を一つにまとめました。見送り・停止の理由と条件は変わりません。
- 確認省略の要約を公開用に保存するときと、その保存結果を読むときで、最新の記録の読取りと事実確認の判定を同じ処理で行います。読む順序と判定条件は変わりません。
- 保存済みの解析入力と現在の入力が同じ世代かを確かめる処理を一つにまとめました。同じ処理の中で結果を使い回す範囲は変わりません。
- 患者概況の原典確認の記録で、質問の対象の検証、回答の選択肢、記録の封印の更新を共通の処理にまとめました。検証の順序、上限件数、更新の条件は変わりません。
- 要約・事実の確認と修復で、対象の投稿の最新の解析記録を読む照会を一つの関数にまとめました。照会の内容と読む順序は変わりません。
- 事実と要約の内容確認を実行できなかったときの結果（未完了・未評価）を共通の処理で作ります。理由の記録と結果の内容は変わりません。
- 過去の一次判定を再利用できるかの確認で、事前の絞り込みの結果を1回だけ照会して2つの判定に使います。間に書き込みはなく、判定結果は変わりません。確認を省略した網羅性の結果も共通の処理で作ります。
- 処理中の推論の対象と、クラウドへ送る前の送信元の確認で、工程ごとに参照する投稿を選ぶ処理を共通にしました。選ぶ範囲と送信を止める条件は変わりません。
- 根拠: mcs/semantic/semantic_send_gate.py、mcs/semantic/semantic_publication.py、mcs/semantic/semantic_store.py、mcs/semantic/semantic_usage_receipts.py、mcs/semantic/semantic_summary_stages.py、mcs/semantic/semantic_fact_stages.py、mcs/semantic/semantic_audit.py、mcs/semantic/semantic_job_assessment.py、mcs/semantic/semantic_transport.py

#### 依頼と服薬の確認候補を抽出する条件を整理

- 薬剤師宛の依頼と薬局から医師への照会は引き続き応答を待つ期間を設け、他職種宛の処方関連依頼には新しい投稿も含めます。
- 本人の現在の服薬に関する記述を照合し、服薬していない旨の記述と、処方の変更を区別します。
- 根拠: mcs/core/medication_queries.py、mcs/signals/signal_detectors.py、mcs/signals/signal_evidence_queries.py、mcs/notify/notify_urgent.py

#### スタンプ送信の確認と予約を整理

- チャットでは通知カードと操作トークン、ローカル画面では登録済みの職員と最新の投稿状態を引き続き確認します。
- 送信前に最新の投稿を取得する前後で、操作権限、復旧中かどうか、確認の有効時間を再確認します。
- 根拠: mcs/stamps/stamp_write.py

#### 画面の表示と収集処理で、重複していた判定と照会を共通の処理にまとめる（動作は変わりません）

- 対応待ちの一覧・MCS の統計・事業所の報告・カード送信の状態の表示は、テーブルがあるかの確認を snapshot_access.table_exists で行います。照会と判定は同じです。
- 対応待ちの一覧・ローカル画面・患者ボード・反応の観測の表示は、患者の範囲で絞り込む条件を scope_temp.project_filter で組み立てます。作られる SQL の条件は同じです。
- 締め・患者ボード・患者の日ごとの印の表示は、日本時間の定数を site_time から使います。値は同じです。
- 患者情報の取得の前後で行う、関連付けの変化・保管済みかどうか・検査値の定義の変化の確認を関数にまとめました。判定の順序と結果は同じです。取得のたびに行う確認では、判定に使わない保管状態の読み取りをしなくなります。
- 稼働状態の見張りで、収集エラーの区分が一時的なものか、ログインと認証だけかを判定する処理を1つの関数にまとめました。判定の結果は同じです。
- 意味解析ジョブが実行待ちかどうかの照会を1か所にまとめました。照会の回数・条件・引数は同じです。
- 履歴の巡回が最後まで届いたとみなす条件を job_ops.walk_verified にまとめました。初回のデータ取り込みでは、返信の取得待ちの件数を、ほかの条件を満たしたときだけ数えます。判定の結果は同じです。
- シグナル評価の集計で、保存した JSON の読み取りを mcs_util.loads_dict にそろえました。読めない行を数えて読み飛ばす扱いは同じです。
- 抽出チェック画面で、投稿1件の判定一覧・一覧の行への注記・凡例を作る処理を関数に分けました。照会と返す内容と順序は同じです。
- 根拠: 4de6acd85、63326e2ef、b7ed3d67a、90ebe3402、176e2c7c7、ec4ab6e08、da84aefba、a9af20850、fcfbbad62、mcs/views/、mcs/ingest/

#### 画面の集計と収集処理で同じデータの読み直しを削減

- 投稿ごとのスタンプ取得状態は、対象の投稿をまとめて一度だけ読みます。以前は投稿の数だけ全件の読取りを繰り返していました。
- 院外で対応した記録が指すシグナルの最新版は、記録ごとではなくまとめて照会します。確認項目一覧の表示も同じ照会を使います。
- 投稿の流入統計で、スタンプの観測記録を投稿ごとではなく500件ずつまとめて読みます。
- 収集処理で「本文を保存済みの投稿」とみなす条件を一か所にまとめました。照会の内容と結果は変わりません。
- 患者の登録情報の表示で、検査値の定義の照合と担当者名簿の範囲確認を関数に分けました。判定と表示は変わりません。
- 稼働状態の見張りで、状態ファイルを読む処理を一つにまとめました。読めないファイルやシンボリックリンクの扱いは変わりません。
- 根拠: mcs/views/confirmation_view.py、mcs/views/followup_items.py、mcs/views/inflow_stats.py、mcs/ingest/job_ops.py、mcs/ingest/collection_stages.py、mcs/views/project_metadata_view.py、mcs/ingest/health_watch.py

#### MCS登録データで観測値の初回取得に失敗した項目を識別しやすく

- 取得を試みた当時と現在の観測項目の定義が一致すると確認できる場合だけ、項目一覧の情報を使います。同じ番号が別の項目に使われた場合や対応を確認できない場合は、名前を補いません。
- 取得に失敗した理由と試行日時はそのまま表示します。未取得の項目や以前に取得した値の表示、収集の設定や対象は変わりません。
- 根拠: mcs/views/project_metadata_view.py、mcs/views/registered_data.py、tests/views/test_registered_data_projection.py

#### スマートフォンでもMCS登録データの日時と値を一緒に読めます

- 薬剤の期間、観測項目、観測日時を表の行見出しにしました。画面が狭く列を縦に並べるときは、日時のそばにも共通の時差と単位を表示します。
- 時差が異なる場合は行ごとの表記を保ち、記録された時刻や桁数を変えません。取得範囲、元の記録、権限、通知、既読化は変わりません。
- 根拠: mcs/views/local_chat/mcs.css、mcs/views/local_chat/panels.js、mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom_checks.js

#### 登録データの読み取り失敗を未取得の件数から除外

- 未取得の一覧には、取得をまだ試していないと確認できた項目だけをまとめます。データを取得する範囲は変わりません。
- 根拠: mcs/views/local_chat/panels.js

#### 動作を変えずに未使用の内部定義と画像を整理

- 意味解析の候補指紋に含まれる定数（semantic_candidate._constants_witness の値）は変わりません。意味の解釈を変えない変更のため、MEANING_CONTRACT_VERSION は上げていません。
- 抽出の世代番号・プロンプト・fingerprint は変えていません。
- 根拠: mcs/core/history_walk.py、mcs/homecare/core/homecare_memos.py、mcs/homecare/pharmacy/pharmacy_checks.py、mcs/patients/patient_context_reset.py、mcs/semantic/semantic_drain.py、mcs/views/inflow_stats.py、mcs/views/mcs_view.py、scripts/evaluation/post_summary_bench.py、docs/screenshots/slack-thread.svg

#### 患者の原文や確認候補を調べるコマンドと復旧時の案内を修正

- 患者のプロジェクトIDと投稿IDを区別し、特定の投稿の確認と解析の確認候補の絞り込みを分けて案内します。
- 復旧時は入力内容をエラー文に含めず、引数と確認事項を日本語で表示します。端末用の説明は標準エラー出力に分け、既存の計画、照合用の値、結果のJSONや終了コードを維持します。
- Hermesのコマンドが見つからない場合は通知連携の確認方法を案内します。検証済み解析結果の採用には、人が証拠を確認してから専用操作を使うことを示します。
- 閲覧範囲、復旧の実行条件、承認条件、通知設定は変わりません。
- 根拠: mcs/ops/mcs_repair.py、mcs/ops/commands/repair_cli.py、mcs/ops/setup/setup_integration.py、docs/guides/USER_GUIDE.md、docs/guides/CLOUD_LLM.md、docs/development/LLM_RUNTIME.md

#### 修復処理の途中で送信が止まっても送信済みの分を記録

- 形式を変えて再試行する場合や、ローカル処理の応答後に対象が変わった場合も、送信済みの分を区別します。費用上限と承認条件は維持します。
- 根拠: mcs/semantic/semantic_runtime.py、mcs/semantic/semantic_transport.py、tests/semantic/test_semantic_budget_retry.py、tests/semantic/test_semantic_cloud.py

#### 返信の未取得と、総数や時刻が分からない場合を区別

- 未取得の返信があるときは、同じ投稿に重ねて表示していた案内を一つにまとめます。
- 根拠: mcs/views/local_chat/app.js

#### 報告の提供記録でも、開いた書面と同じ患者名を表示

- 書面の読み込み中に報告を閉じたり操作者を変えたりしたときは、あとから印刷画面を開きません。
- 根拠: mcs/views/local_chat/pharmacy_reports.js

#### 薬局の報告を確定する前に、訪問日時と実施状況の変更を確認

- 患者と報告の版を指定して開いた画面に、訪問番号と訪問の版も表示します。日をまたいだ訪問は実際の終了時刻に「翌」を付けます。
- 確認用の訪問情報は報告の本文や印刷物には追加しません。報告の照合値、確定権限、監査記録の形式は従来どおりです。
- 訪問が中止や予定に変わっても、内容を確認し直してから報告を確定したり、提供した事実を記録したりできます。相手への送信は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_reports.js

#### チャットから依頼を作成するときに入力中の下書きを保護

- 在宅台帳を使う画面では、投稿元の部屋を確認できたら、患者一覧の読み込みを待たずに依頼の作成画面を開きます。
- 依頼の入力中は検索語を入力しただけでは画面を切り替えません。検索を実行したときに確認が出ます。「戻る」を押すと入力を続けられます。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/boot.js、tests/views/local_chat_dom_checks.js

#### 依頼一覧で続きを読み込んでいる間に戻った行を保ちます

- 連続して押しても同じページを重複して取得しません。通信に失敗したときは同じボタンで続きを再試行できます。
- 患者や依頼の状態を切り替えた後に届いた結果は追加しません。依頼の編集・承認、職員の権限、通知や既読化は変わりません。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat/ops.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 依頼一覧から通知レベルの変更を確認できるように修正

- 画面や患者、ログイン中の職員が変わった場合は、前の画面からの変更を中止します。通知の既定値や変更時の確認手順は変わりません。
- 根拠: mcs/views/local_chat/ops.js

#### 依頼作成中に起点の投稿が変わったら送信前にお知らせ

- 登録内容は引き続きサーバーが組み立てます。職員の確認や送信後の処理結果の照合手順は変わりません。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/ops.js

#### 常駐の抽出が起動直後の出力に失敗したとき台帳を開いたままにしない

- _open_resident_ledger は開いた台帳を出力の前に後片付けへ登録し、出力が済んだら登録を外して呼出し元へ渡します。
- 根拠: mcs/extract/llm/extract_llm_resident.py

#### 配信元の再起動後も、同じ職員なら入力を続けられます

- 同じ職員の端末でも登録したブラウザごとに画面を照合します。別の職員への切り替えや管理者権限・閲覧範囲の変更を検知すると、以前の患者の画面を閉じます。
- サインアウトの結果が分からないときは「状態を確認」でログイン状態を確かめられます。管理者が全端末をサインアウトした結果も、終了件数を確かめてから表示します。
- 一覧や記録の読み込みは同じ職員と権限を確認できた場合に一度だけやり直します。通常の通信断や個別の操作の拒否では入力中の画面を閉じません。
- 確認画面を開いたまま文字を拡大すると、表示幅に応じて項目名と内容を縦に並べます。高さが足りないときは見出しをスクロールできるようにして、理由の入力欄を表示します。
- ブラウザ登録の有効期間、閲覧できる範囲、操作の承認条件、通知先、既定の設定は変わりません。
- 根拠: mcs/ops/mcs_local_chat.py、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.js、docs/guides/LOCAL_CHAT.md、tests/homecare/test_homecare.py、tests/views/local_chat_dom_checks.js

#### ケアボードのサービスを再起動した直後の最初の保存が拒否されないようにします

- 確認値の元になる鍵を、常駐の接続口と同じ非公開のフォルダに本人だけが読み書きできるファイル（0600）として保存します。鍵そのものは画面にも記録にも出しません。
- ブラウザが受け取る確認値は、従来どおりログイン中のブラウザのCookieと職員の権限に結び付いた値です。別の職員やログインし直したブラウザの確認値は従来どおり使えません。
- 鍵のファイルが安全な形で読めない（他人が読める・別の場所を指している・大きさが違う）か作れないときは、従来どおり起動ごとに確認値を作ります。
- 鍵のファイルを作る途中で止まり、作業用の一時ファイル名が鍵と同じファイルを指したまま残っていたときは、その一時ファイル名だけを消して鍵を使い続けます。消すのは同じフォルダにあるこの処理自身の一時ファイル名で、本人の通常ファイルかつ鍵と同じファイルの場合だけです。それ以外の名前やリンクは消さず、従来どおり起動ごとの確認値に戻ります。同時に起動した場合も同じ鍵を使います。
- このMac上の一時URLで開く画面は、従来どおり起動ごとに確認値が変わります。
- ログイン後の画面状態の応答に、画面の版を表す短い識別値（build）を加えました。開いている画面が更新に気付くために使います。秘密ではなく、患者情報も含みません。
- 根拠: mcs/ops/mcs_local_chat.py、tests/homecare/test_homecare.py、tests/ops/test_resident_csrf_key.py、tests/ops/test_remote_access_setup.py

#### 訪問予定の件数を読み直しても、読んでいる予定が動かないようにしました

- 「もう一度読み込む」と一覧の追加読み込みで、処理中もキーボードの操作位置を保ち、続けて押しても読み込みが重ならないようにしました。
- 過去の返信を読み直したときも、別の場所に移動していなければ追加された返信から読めます。
- 記録の保存や送信の手順、承認条件は変わりません。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/app.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js

#### 後から緊急になった投稿の読み取りに失敗した場合も通知を再試行

- 投稿の取得時刻を読み取れるか確認できなかった場合も同期位置を進めません。初回取り込みと通知対象の条件は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py

#### スマートフォンで理由を入力するときに確認画面をキーボードの上に収める

- 横向きなどで入力欄とボタンを一緒に表示できない場合は、確認画面の中をスクロールして「戻る」や確定のボタンを選べます。
- 指で画面を拡大している間は、キーボードに合わせた位置の調整を止めます。キーボードを閉じると通常の配置に戻ります。
- 入力の検査、保存や取消の条件、承認手順は変わりません。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/style.css、tests/views/local_chat_dom_checks.js

#### 患者ごとの確認事項に測定日順の一覧を追加

- 各部屋で最大50出典を照合し、統合後の件数と照合範囲の不足を示します。投稿日時で測定日を補わず、照合できない記載も従来の「状態・測定」に残します。
- 根拠: mcs/views/patient_review_view.py、mcs/views/local_chat_view.py

#### 否定された服薬量や訂正前の測定値を要約や経過から除外

- 元の記載は確認事項に残し、訂正前、撤回済み、根拠未確認を区別します。根拠を確認できる過去の測定値は引き続き経過に表示します。
- 根拠: mcs/views/patient_review_view.py、mcs/views/patient_context_view.py、mcs/patients/observation_series.py、mcs/views/local_chat/chat_patient.js

#### 画面を回転しても読んでいた投稿や台帳の項目を表示する

- 長い投稿の途中では、読み進めた割合に合わせて表示位置を調整します。最新の投稿を開いていたときは、その冒頭を表示します。
- 別の患者やタブを開いた後や確認画面の操作中に、前の患者の位置に戻ることはありません。閲覧位置を端末やサーバーに保存しません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、tests/views/local_chat_dom_checks.js

#### 巡回への追加を開き直しても入力を保持

- 追加候補や表示範囲が変わり、選んだ方を確認できない場合は選択を解除します。巡回作成時の200人の上限は一度に選べる人数として表示します。
- 根拠: mcs/views/local_chat/schedule.js、mcs/views/local_chat/round_planner.js

#### 巡回で読んだ後に投稿が変わった場合は、確認を記録せずにお知らせ

- 巡回で対象の原文を開いているときは、もう一度同じ本文を開かずに記録できます。対象が返信の場合は、元の投稿と区別します。
- 一括確認は、1件でも記録対象と異なる場合に全件の送信を止めます。処理の受け付けと実行時の照合は従来どおりです。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat_view.py

#### 巡回に入居者を追加するときに訪問種別を確認できるように修正

- 追加する方と訪問種別を確認画面に表示します。訪問をすべて個別の予定に移した巡回にも追加できます。
- 種別を省略する従来のAPIでは、対象の種別が複数あると保存せずに選択を求めます。全件中止の場合は、従来の呼び出しに限り、中止した訪問の種別が1つなら引き継ぎます。
- 根拠: mcs/homecare/core/homecare_rounds.py、mcs/views/local_chat/schedule.js、tests/homecare/test_homecare_rounds.py、tests/views/local_chat_dom_checks.js

#### 巡回先の取り違えと同じ患者への訪問の二重記録を防止

- 訪問日の入居記録と照合するのは施設と巡回で指定したユニットです。退居日と次の入居日が同じ記録では、新しい入居先を使います。
- 中止した訪問を予定や実施済みに戻すとき、同じ巡回にその患者の別の予定や実績があれば、元の訪問は巡回から外して個別に戻します。
- 根拠: mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_route.py、mcs/views/local_chat/schedule.js、mcs/views/local_chat/patient_visits.js、tests/homecare/test_homecare_rounds.py

#### 同じ時間帯に新しい施設巡回があるとき、元の巡回への二重登録を防止

- 同じ施設とユニットの巡回を確認します。開始時刻がどちらも未定の場合も対象です。
- 一括で中止した訪問を戻す際、別の巡回がある場合は元の巡回から外して個別の訪問に戻します。確認後にこの条件が変わった場合は、保存せず再確認を求めます。
- 根拠: mcs/homecare/core/homecare_rounds.py、tests/homecare/test_homecare_rounds.py

#### 収集ログに毎回書いていた健全性の全文を、変化時と1時間ごとに絞る

- 収集結果の行に health_log（full・changed・digest と上記の状態）を加えます。全文を省いた行には health を含めません。
- 健全性の各項目の細部（カードの件数や時刻など）だけが変わった場合は、状態の変化として扱いません。
- 根拠: mcs/ingest/run_check.py、mcs/core/run_log.py

#### 薬が切れる見込み日を補正した理由を事業所の一覧から除外

- 患者ごとの記録と補正履歴は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_holiday_prep.py

#### 処方の登録結果を待つ間に開いた別の下書きを保護

- 処方の保存結果に薬剤明細がない場合や、薬剤数や薬剤名が送信内容と違う場合は、入力を残して記録の確認を案内します。新規登録の結果が不明な間は、同じ画面からの再登録を止めます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/pharmacy_editor.js

#### 一致した薬品名を先に表示し、表示外の同名薬も照合する

- 同じ一般名に属する複数の製品には、そのうちの1製品だけを指す別名を割り当てません。一般名での検索は引き続き使えます。
- 正式コードで検索を絞り込めます。候補への番号の表示はありません。
- 根拠: mcs/medications/drug_catalog.py、mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/views/local_chat/pharmacy_drugs.js、tests/medications/test_drug_catalog.py、tests/homecare/test_pharmacy_drug_search.py、tests/views/local_chat_dom_checks.js

#### 用法と剤形・回数・時点の食い違いを確認する

- 公式用法に明示された条件に沿って回数を照合し、補足に必要な時刻や左右の指定がない場合も該当欄を示します。
- この照合は処方内容の医学的な妥当性を判断するものではありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、mcs/homecare/pharmacy/pharmacy_usage_master.py、tests/homecare/test_pharmacy_direction_constraints.py、tests/homecare/test_pharmacy_directions.py

#### 剤の追加や分割、削除の取り消しで消した服用日を戻さない

- 一括入力は新しい剤だけに引き継ぎます。一括欄に入力中の日付が残っていれば保存前に知らせます。
- 3.0のように小数部がゼロの日数も、整数にそろえて終了日を計算します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 決まった時刻の用法で入力途中の時刻を検出

- 明確な時刻の列では回数を確認します。時刻を含む説明文から別の服用時刻を推定することはありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、tests/homecare/test_pharmacy_direction_constraints.py

#### 時刻を指定する用法で入力の誤りを防ぐ

- 全角・半角、漢数字、午前・午後を区別して時刻を確認します。文章に書かれた間隔から服用時刻を作ることはありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py

#### 空白で区切った投与時刻を一つずつ確認する

- 時分や午前・午後の中の空白と時刻の境目を区別します。間隔を指定した文章から投与時刻を推測しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、tests/homecare/test_pharmacy_direction_constraints.py

#### 混合比や指示の変更を処方の比較と保存前の確認に反映する

- 混合する薬と順序も比較します。同じ組み合わせで比率や指示だけが変わるときは、変更前と変更後を一行に並べます。
- 辞書照合の結果などによって確認後に比較内容が変わった場合、再確認を求めます。
- 剤の先頭へ薬を追加したときも、解除する用法補足を確認できます。一包化や粉砕など補足の名称と内容が同じときは一度だけ表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_plans.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、tests/homecare/test_pharmacy_copy.py、tests/homecare/test_pharmacy_rp.py、tests/views/local_chat_dom_checks.js

#### 処方の確認画面で薬剤名や用法を読みやすく

- 登録・保存ボタンの上や確認表の前で繰り返していた説明を省きました。確認が必要な行や登録を続けられない理由は引き続き表示します。
- 薬剤の情報や確認手順、登録条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css

#### 処方比較で薬品名の数字の区切りを保持

- 数字の間にある空白の幅や数、全角と半角の違いは引き続き無視します。処方のコピーでも、数字の区切りが異なる薬品名を同名として扱いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_copy.py

#### 同名薬のコード変更を処方比較に表示

- 両方の処方に同じ体系の薬剤コードがあるときに比較します。片方にコードがない場合やコードの体系が異なる場合は、従来どおりコードの違いだけでは変更としません。
- 同じ品名に複数のコードがあるときは、コードを添えてどの薬の用法や用量が変わったかを示します。規格・剤形・銘柄が変わった場合の表示は従来どおりです。
- 訪問前の1枚と「前回との違い」を写す前の確認画面に、比較する項目と、調剤グループや混合の指示など比較しない項目を表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_previsit.js

#### 処方の比較で規格・剤形・銘柄の変更が変更として出るように変更

- 比較は決定的な処理だけで行い、推論は使いません。
- 対応が確かめられない行を「変わらない」とは出しません。表記が完全に同じ行だけが無変化とみなされます。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.css

#### 服用期間の確定中に次の処方の入力が消える問題を修正

- 確定後に履歴を読み直せなかった場合も、同じ確定を再送せずに、確定済みの処方を編集できます。確定結果が分からない場合は処方の記録を読み直してください。
- 根拠: mcs/views/local_chat/pharmacy_editor.js

#### 他の職員が訂正した処方を入力を残したまま確認できるようにする

- 保存や服用期間の確定を自動でやり直しません。最新の記録を開くと、処方履歴内の各操作も同じ版に切り替わります。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom_checks.js

#### 用法補足と1回使用量・回数・間隔の食い違いを確認

- 補足から分量や日数を推定しません。複数の薬に対する補足は、薬ごとの1回量として扱いません。
- 訂正箇所を押すと、折りたたんだ入力欄に移動します。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、mcs/homecare/pharmacy/pharmacy_dosage.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_editor.js

#### 処方を1行だけ写すときに頓用薬の回数を表示

- 前回の処方との違いを写すときも、確認画面に比較項目として回数を明記します。保存済みの処方や写す内容は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_history.js

#### 前回Doや処方履歴からの下書きに最新のアレルギー・注意事項を表示

- 処方画面を開いたときの応答が前回Doの後に届いても、新しい表示を古い内容で上書きしません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/clinical.js、tests/views/local_chat_dom_checks.js

#### 同名薬の写しに行番号を付け、同じ薬の用量と規格を正しく比較する

- 同一製品の規格の小数点表記だけが違う場合は薬品名の表記変更とします。単位の異なる規格を換算しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_copy.py、tests/homecare/test_pharmacy_copy_electronic.py、tests/homecare/test_pharmacy_duplicate_directions.py

#### 処方の写しで服用時点と調剤指示の対象を区別

- 1行だけ写すときは、その薬に付いた調剤の印を表示します。ほかの薬名やグループのメモは含めません。
- 前回の処方と比較できない理由が確認後に変わったときは、写す前に再確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_copy.py

#### 処方の写しは確認画面の確認なしには出力できなくなりました

- 写しの出力記録の内容は変わりません。患者の氏名や写した本文を記録に残さない決まりも同じです。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_copy.py

#### 処方を複製するときに剤番号や調剤指示が抜け落ちるのを防止

- 複製元の版と別患者へ写せる条件を確認した後に、編集時と同じ検査を行います。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 患者の取り違えで取り消した処方の再利用を防止

- 複製元を指定した入力内容の確認と登録で同じ判定を行います。ほかの理由で取り消した処方や、取消しを戻した処方は、従来どおり同じ患者の下書きに使えます。
- 申し送りの「写す」では、引き続き取消し済みであることと理由を表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_copy.py、mcs/views/local_chat/pharmacy.js、tests/views/local_chat_dom_checks.js

#### 1日の回数を直したときに古い自動計算量が残る問題を修正

- 回数の変更前に読み取りを始めた結果にも同じ確認を行います。保存済みの処方を直す場合も、回数と1日量が食い違うときは保存前に確認できます。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 前回の処方と比べるときに1日量や単位の違いを表示

- 総量と同じように、1日量も保存した精度で表示します。数字や小数点で始まる単位の前には空白を入れます。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_prep.py

#### 処方の剤形で用法の候補を絞る

- 正式名またはコードを指定した場合は、剤形が異なる候補も照合できるようにします。用法の自動選択はしません。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage_master.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_pharmacy_usage_master.py、tests/homecare/test_pharmacy_usage_presets.py

#### 点眼・点耳・点鼻と記入した部位の食い違いを知らせる

- 左右だけの記載や注意文から部位を推測しません。明確に部位だけが書かれた補足を照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_directions.js、tests/homecare/test_pharmacy_direction_constraints.py、tests/views/local_chat_dom_checks.js

#### 処方の写しと差分に電子処方箋の補足と用量を反映

- 保存済みの過去の記録は、入力されていた原文を使います。
- 出力前の確認と出力記録の扱いは従来どおりです。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_copy_electronic.py、tests/homecare/test_pharmacy_copy.py、tests/homecare/test_pharmacy_copy_acceptance.py

#### 同じ名前の別製品に変更した行を保存前に示す

- 前回との比較がない臨時処方でも表示します。レセ電番号は表示しません。調剤指示も引き継ぐ場合は従来どおり確認が必要です。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 前回Doですべての処方元を選択可能に

- 登録後に処方元が4か所以上残ったときは、先頭の3か所に続く「ほかの処方元」を開くと、残りの処方元からも続けて登録できます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css

#### 前回Doで続けて登録するときに、未保存の入力を保護

- 同じ受付で登録した処方元は、処方の番号が変わっても次の候補に出しません。保存前に処方元を切り替えた場合は、最初の処方元を再び選べます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js

#### 手入力で登録した処方を、遅れて届いた前回の処方で置き換えない

- 保存後に履歴を読み直せず入力画面が残ったときも、保存した薬剤や処方日は変わりません。引き続き同じ処方を訂正できます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js

#### 前回Doで処方を写す前に最新の候補を確認

- 登録時に患者や前回の処方の変更が分かった場合も、入力した内容を残して候補を更新します。候補の読み込みに失敗したときは、前回Doから読み直せます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js

#### 前回Doの登録時に処方元ごとの最新の処方を再確認

- 処方元を指定する前回Doの登録では、同じ患者の処方元、処方番号、版を保存直前にも照合します。履歴から特定の過去処方を選ぶ操作や従来の形式では、最新の処方に限定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 処方を写す前に開いている患者と最新の氏名を照合

- 「前回Do」と「この処方から作る」の両方で、読込み中の患者の切り替えや、台帳の更新を確認するための版番号がない場合も処方を写しません。
- 同じ患者の処方だけを写せる条件と、登録時の患者と処方の版番号の確認は維持します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js

#### 処方台帳で用法と用量を区別して保存

- 既存の薬剤名・用法・用量・日付・混合・調剤グループは変えません。
- 変更前の形式に用法コードや分量を推定して書き込むことはありません。
- 根拠: mcs/homecare/pharmacy/migrations/0027_rx_directions.sql、tests/homecare/test_homecare.py、tests/homecare/test_pharmacy_entry.py、tests/homecare/test_pharmacy_rx_directions_migration.py

#### 処方入力を電子処方せんの用法・分量に統一

- 用法マスタにない指示に限り、候補から未収載を明示して原文を記入できます。事業所の番号は候補検索に使います。
- 旧方式の自由記載と算出値は転記用に折りたたみます。薬品や剤形が変わった場合は、引き継ぐ分量の確認が必要です。
- 確認画面と保存結果を照らし合わせます。登録結果が届かないときは、対応ブラウザーで同じ受付番号に限って再送できます。
- 患者情報と調剤指示の確認、薬剤師による服用期間の確定は維持します。電子処方箋管理サービスへの送信は行いません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js

#### 薬剤名のない剤で用法や服用期間が消えるのを防止

- 同じ剤に薬剤名が入った行がある場合、予備の空行に名前は求めません。一括入力した開始日だけが残った剤も対象外です。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 患者希望用の請求コードを医療材料として入力した場合も登録を停止

- 同梱の医薬品マスターで確認した除外対象だけを照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_products.py

#### 処方用の候補から患者希望用の請求コードを除外

- 公式医薬品マスター20261203版の選定療養区分から776件を抽出しました。対応する別コードへの自動置き換えはしません。
- 事業所の採用薬の検索や過去の処方は変わりません。医薬品辞書の承認や有効化も行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_exclusions.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、scripts/development/build_rx_exclusions.py、tests/homecare/test_pharmacy_drug_search.py

#### 次回処方の見込み日に、計算のもとになった処方と計算方法を表示

- 見込み日の計算そのものは変わりません。表示に出典と計算方法が加わるだけです。
- 計算はこれまでどおり規則だけで行い、推論は使いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/views/local_chat/pharmacy.js

#### 最初に切れ得る薬の日付と、薬剤師が直した見込み日を記録できるようになりました

- 読取りの内訳には、数え方（服用開始日から・交付日の代用・入力された終了日から）、服用期間の確定状態、日数のない行の数、処方元ごとの見込み日が含まれます。
- 薬剤師以外は見込み日を直せません。理由は必須です。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_supply.py、mcs/homecare/pharmacy/pharmacy_holiday_prep.py

#### 処方の補足に書いた回数と単位換算後の1回使用量を照合する

- 外用の1回使用量が総量を超える記載も対象です。注意文から数量を推測せず、補足だけに書いた回数を自動入力しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dosage.py、mcs/homecare/pharmacy/pharmacy_directions.py、tests/homecare/test_pharmacy_dosage_supplements.py

#### 先に切れる可能性がある薬の処方元と計算方法を表示

- 日数・終了日がない薬と、服用間隔の指定があり終了日がない薬を区別します。
- 表示範囲外の患者は、事業所の処方一覧で氏名・薬品名・医療機関名を伏せます。日付の計算方法は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js

#### 薬ごとの用量入力と剤の詳細を分け、狭い画面の分量欄を修正

- 内服の1回量と不均等量は必要な方だけを開きます。不均等量は指定の回数に合わせて表示し、入力済みの値を隠しません。
- 単位換算、空のメモ、キー操作の説明は初めは閉じておきます。採用薬は薬名の横に表示します。
- 処方日と医療機関を薬剤の列見出しの上へ移しました。スマートフォンで新規登録を制限する条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/homecare.css

#### 一般名コードと製品コードの取り違えを防止

- 一般名処方マスタが示す末尾ZZZを確認します。9文字目に英字を使った例外コードにも対応します。
- コードの形式を確認するだけで、未照合の薬品を照合済みにはしません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_products.py、tests/homecare/test_pharmacy_rx_products.py

#### 処方と採用薬の画面、前回比較からレセ電番号を削除

- 同名・同規格で区別できない候補は絞り込むまで選べません。処方の同名薬が変わったときは行番号や変更内容を表示します。
- 薬品の照合・検索・保存は維持します。候補にない薬は明示して指定でき、未照合の薬は確認画面で区別します。
- 電子式で総量を入力した薬の期間は、入力画面、履歴、写しで「日間」と表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/views/local_chat/pharmacy_drugs.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_rp_table.js

#### 前回処方や訂正を開いたときも正式用法の回数を保つ

- 用法の版・コード・名称が一致する場合に限ってマスタの情報を使います。保存済みの薬剤行は書き換えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_directions.py、tests/views/local_chat_dom_checks.js

#### 処方履歴を続けて表示するときの抜けや重複を防止

- 同じ患者の処方の版を照合します。別の患者の処方が変わっても表示を続けられます。読み直すときは編集中の内容を保護します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.js

#### 薬剤名を消したときに処方の明細が抜ける問題を修正

- 最後の薬剤を外したあと、空いた行に用量やコメントを入力してから削除を取り消しても、書きかけの行を残します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js

#### 別の処方元に対する有効な日付補正を保持

- 薬切れ日の補正だけがある場合は、休日準備で次回日を計算できない患者に含めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_previsit.js、tests/homecare/test_pharmacy_expected_acceptance.py

#### 注射の用法と投与経路の取り違えを防ぐ

- 補足の選択肢にない経路は、正式な用法を選んで経路欄を空欄にするか「その他」を指定できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage_master.py

#### 処方の前回比較で用量・用法の数字の区切りを保持

- 入力中の比較、前回との違いの写し、訪問前の1枚に反映します。薬剤名や規格の比較方法は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_prep.py

#### 隔日服用の薬切れ見込みを修正

- 終了日が入力されていれば、その日を見込みの計算に使います。
- 通常の処方と一緒に計算した場合は、終了日がなく除外した件数を表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/views/local_chat/pharmacy.js、tests/homecare/test_pharmacy_interval_expected.py

#### 同じ用法の剤をまとめたときも薬ごとの1日量を保持

- 用法の変更などで以前の1日量を引き継げない場合は、保存前に確認を求めます。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js

#### 薬剤候補を手入力の別の薬に変えたときに剤の区分を再判定

- 区分が未定になり、入力済みの総量や投与方法などが隠れた場合は、保存前に区分の選択を求めます。
- 職員が手で選んだ区分と、保存時に剤形が記録されなかった元の薬の区分は維持します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 処方の空行を消したときの区分と、薬を替えるときの確認を修正

- 薬剤名を消したあと、空行を残して登録しても、残った薬の区分が未定に変わらないようにしました。手で選んだ区分は保ちます。
- 区分を元に戻して保存する項目や、入力中に自動計算した頓用の総量は、外す項目として重ねて表示しません。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 古い画面での処方の編集や複製で頓用の回数や調剤指示が消えるのを防止

- 回数を空欄にする操作や薬剤の行の削除は引き続き可能です。以前の形式で日数欄に記録した頓用の回数も引き続き読み取ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_rp.py

#### 処方の行数超過を該当行で案内

- 60行以内の変更では、一包化や用量などの指示が抜けていないかをこれまでどおり照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_entry.py

#### 処方を1行だけ写す前に服用時点と調剤指示を確認

- 1行の確認には、ほかの薬名、混合比、グループのメモを表示しません。処方全体の確認では、写しに含まれない薬ごとのコメントを省きます。処方履歴では引き続き確認できます。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 注射薬を内服として登録するなどの剤形の矛盾を防ぐ

- 頓服や不明から投与経路を決めつけず、辞書に区分がない場合も剤形を自動入力しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_products.py、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_product_forms.py、tests/views/local_chat_dom_checks.js

#### 薬剤名の変換を取り消したときに選択済みのコードを保持

- 薬剤の検索待ちや検索中にEnterキーを押しても、処方の登録確認には進みません。
- 採用薬の追加画面では候補を検索欄の下に表示します。変換を始めると前の候補が消えます。
- 採用薬がまだないときも、狭い画面で案内文が折り返され、候補が画面内に収まります。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_drugs.js、mcs/views/local_chat/homecare.css

#### 同じ薬の朝夕や使用部位を分けて比較

- 対応が1通りに決まらない行は、変更と断定せず、前回と今回の行番号を付けて示します。
- 読点を含む補足と、別に記録された隔日指定も区別します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_duplicate_directions.py

#### ほかの薬の用量を編集するときに別の薬が消えないようにする

- メニューの操作キーは項目にフォーカスがある間だけ受け付けます。日本語の変換中にも実行しません。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 処方の編集で混合指示が外れるときは保存前に確認

- 対象の薬剤を元の順で同じ剤に戻すと、混合指示をそのまま保存できます。すべての対象薬を元の順で別の剤に移しても、指示は残ります。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 処方の新規登録は画面の広い端末から行う形に変更

- 入口の表示・非表示は画面の幅に追随します。登録の作業面を開いたまま幅が変わっても入力は失われません。
- 幅の狭い端末では「この処方から作る」の下書きは表示されず、案内だけが表示されます。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/homecare.css

#### 剤の分割や薬剤の移動で手直しした用法が戻る問題を修正

- 入力途中の数値や日付の欄が薬剤の移動や剤の統合で消える場合は、操作を止めて入力が必要な欄を示します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 処方登録を電子処方箋の用法・用量に統一

- 内服は1日量と日数、頓服は1回量と回数、それ以外は総量を記録します。力価の区別、部位などの補足、単位換算、不均等の内訳、分数の1回服用量を扱います。
- 用法マスタの正式名称とコードを照合します。該当する用法がない場合だけ、処方編で指定されたコードと原文を使えます。
- 承認済み薬剤辞書で照合できる品目は名称と単位を確認します。外部の電子処方箋の発行・署名・送信は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、mcs/homecare/pharmacy/pharmacy_dosage.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_rp.py、mcs/homecare/pharmacy/pharmacy_usage_master.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_dosage.py、tests/homecare/test_pharmacy_rx_products.py、tests/homecare/test_pharmacy_usage_master.py、tests/homecare/test_pharmacy_directions.py、tests/homecare/rx_testkit.py

#### 正式用法に一致する読みや表記を未収載扱いで登録しない

- 対象は完全に一致する名称・読み・コードです。部分一致の候補だけでは自動選択しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_directions.py、mcs/homecare/pharmacy/pharmacy_usage_master.py、mcs/views/local_chat/pharmacy_directions.js、tests/homecare/test_pharmacy_direction_constraints.py、tests/homecare/test_pharmacy_usage_preset_search.py、tests/views/local_chat_dom_checks.js

#### 用法候補を公式用法の検索に統一

- 用法の候補に前の処方の自由記載を混ぜません。登録には処方入力画面で正式な用法か未収載時の原文指定を選びます。
- 既存の設定に付いていた内訳はデータベースに残し、処方入力に転記しません。90日間に同じ記載があった処方数を一覧に表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage_presets.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_usage_presets.js

#### 処方の入力中に6件目以降の原本も確認

- 一覧は「原本を開く」を押したときだけ読み込みます。読み込みに失敗したときはその場でやり直せます。
- 患者のファイルと同じく、書類を開くには職員としてのログインが必要です。共用端末でPDFがあるときは交代前に閉じる案内を出します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/patient_files.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 次回処方の見込みと訪問予定を狭い画面で読みやすく

- 見込み日の計算方法は必要なときに開けます。開始日の代わりに交付日を使った場合は、閉じていてもその旨を表示します。
- 根拠: mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/homecare.css

#### 一包化を指示した剤のすべての薬を包外にはできないようにする

- 新規登録・訂正・前回Doと、それぞれの入力確認で同じ条件を使います。過去の処方はそのまま参照できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_rp.py、tests/homecare/test_pharmacy_prep.py

#### 処方の編集中に薬剤を別の剤へ移しても服用終了日を計算

- 服用開始日をまとめて入力すると、次回の見込みを計算し直します。終了日を計算できない場合や、開始日・日数・区分を変えても入力済みの終了日を残す場合は、入力欄と保存前の確認画面でお知らせします。服用期間を確定できる条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 複数の剤の服用開始日をまとめて入力するときの処理を軽減

- 計算中に一部の剤の日付や日数を変更したり、薬剤を削除したりしても、ほかの剤の計算は続きます。手入力の終了日は上書きしません。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 薬剤の変更時に用法補足の一包化・粉砕も引継ぎを確認する

- 引き継ぐ内容と薬品名を並べます。変更していない薬をもう一度保存するときは確認を求めません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 処方の履歴と確認画面に薬剤ごとの調剤指示を表示

- 処方を1行だけ写すときも、対象の薬剤の総量、投与経路、投与方法を確認できます。
- 根拠: mcs/views/local_chat/pharmacy_history.js

#### 薬名や剤形を直したときも調剤指示の欠落を防ぐ

- 一包化の対象を変えるときは、薬ごとの指示も必要です。調剤メモだけの訂正はそのまま行えます。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_prep.py

#### 用法の候補を編集するときに未保存の入力を保護

- 保存中に書き足した内容も未保存として扱います。候補一覧を読み直せなかった場合も、訂正中の入力を残します。
- 根拠: mcs/views/local_chat/pharmacy_usage_presets.js

#### 用法の候補の編集欄が狭い画面でも収まるように修正

- 欄の幅に合わせて、使用回数や最終更新の見出しを値の隣に表示します。
- 根拠: mcs/views/local_chat/homecare.css

#### 処方の確認と保存で同じ前回処方を照合する

- 入力欄の比較は先頭5件を表示し、残りを開いて確認できます。登録前には変更をすべて表示します。
- 前回処方がないとき、確認画面に比較欄は追加しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_rp.py、tests/views/local_chat_dom_checks.js

#### 確認後に薬品の照合結果や処方内容が変わったら保存を止める

- 訂正中に版が進んだ処方や取り消された処方は、確認の段階で止めます。
- 用量の全角と半角、分数の先頭のゼロ、換算係数の丸め、服用時点の並び順は、保存時の表記に合わせて照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_editor.js

#### 前回の処方候補で統合済みの処方元を識別

- 候補の並び順や元の処方に記録した処方元は変えません。処方元と結び付けていない旧処方では番号は空です。
- 根拠: mcs/homecare/pharmacy/pharmacy_sources.py、tests/homecare/test_pharmacy_sources.py

#### 頓用の回数の上限を固定の服用回数にしない

- 通常の用法に書き換えたときは、新しい用法から回数を読み直します。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage.py、mcs/views/local_chat/pharmacy_rp_table.js

#### 頓用の総量を異なる単位で自動入力しないよう修正

- 自動計算の後で総量の単位だけを変えると、計算した数値を空欄に戻します。手入力した数値は残ります。
- 同じ単位で1回量と回数から求めた値と総量が違う場合は、登録前に該当欄を示します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 頓用の総量を小数点以下7桁で丸めずに計算

- 「mg」「ｍｇ」「㎎」のように同じ単位を異なる表記で入力した場合も、総量と1回量×回数の一致を確かめます。
- 以前の画面で丸めた総量は、同じ処方の訂正で薬剤名・コード・1回量・回数・総量・単位を変えなければ保持できます。新規登録や複製では計算結果を照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_rp.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_rp.py、tests/views/local_chat_dom_checks.js

#### 確認した薬品の一般名や単位が保存前に変わった場合は再確認する

- マスターの版だけが変わり、選んだ製品の情報が同じ場合はそのまま保存できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、tests/homecare/test_pharmacy_rp.py

#### 処方を写すときの指示の抜けを防ぐ

- 指示を明示的に消す操作と、項目の送信漏れを区別します。
- 承認済みの辞書で薬品名が一致しても単位が空なら、確認画面で照合が必要だと示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、tests/homecare/test_pharmacy_rx_products.py、tests/homecare/test_pharmacy_directions.py

#### 処方の小数を入力欄と確認画面で同じ表記に統一

- 表示の変更のみです。登録済みの値は変更しません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 処方の総量を写すときや前回と比べるときの丸めを修正

- 総量を小数で表示し、整数の末尾の小数点とゼロは省きます。保存済みの値は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 処方の表示欄に合わせて薬剤を一覧で確認

- 用法と重なる服用時点・回数は繰り返さず、別の値や複数の候補があれば内訳を表示します。定期・臨時の区分や登録方法は、値が入っていれば項目名を省きます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom_checks.js、mcs/views/local_chat/homecare.css

#### 採用薬の一覧を開いた後に変更された薬の再採用を防止

- 外した薬の記録番号と版を、薬剤のコードとあわせて照合します。新規の採用やファイルからの取り込みは従来どおりです。
- 根拠: mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_drugs.js、tests/homecare/test_pharmacy_adopted.py、tests/views/local_chat_dom_checks.js

#### 用法や薬が変わったら残っている指示をその場で確認

- 内服と頓服を切り替える途中で剤形欄を空にしても、1日量を確認なしで1回量には転用できません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js

#### 処方の確認前に患者情報の読込みを確かめる

- 用法や終了日を照合している間に、患者情報や操作者が変わった場合や入力画面を閉じた場合も登録を止めます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 服用間隔を変えた処方を確定待ちに戻す

- 「奇数日」から「偶数日」のように補足の内容が変わった場合も区別します。メモや1日の回数だけの変更は対象外です。
- 間隔があるのに終了日がない場合は、連日服用として見込み日を計算しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/views/local_chat/pharmacy_editor.js

#### 処方の登録後も同じ画面で服用期間と頓用の総量を再計算

- 手入力した開始日、終了日、総量は自動で上書きしません。履歴から開き直した場合も、登録済みの日付や総量をそのまま表示します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js

#### 処方の登録直後も、用法を変えたときに内訳を確認

- 薬剤と用法が同じまま1回量を訂正しても、薬品マスターで決まった区分を保ちます。処方を開き直した後も注射薬の投与経路、投与方法、総量が残ります。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js

#### 同じ処方の再送による二重登録を防止

- 処方登録の応答を在宅台帳に24時間保持します。再送では操作者、権限、参照範囲、登録内容が一致するかを確認します。
- 登録後に訂正や取消があった場合は現在の記録を確認する必要があります。保持期限を過ぎた番号は再登録に使えません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_write_requests.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_create_once.py

#### 登録結果の再送時も処方元の統合と解除を反映する

- 同じ受付番号では新たに登録しません。登録当時の表記と処方元の記録を保ちます。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_create_once.py

#### 処方の調剤指示を省略した更新と一包化・包外の重複を防ぐ

- 既存の指示を解除する場合は明示して保存します。混合番号の欠落で混合する薬の一部だけが外れる登録も止めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_rp.py、tests/homecare/test_pharmacy_prep_integrity.py

#### 処方の訂正と複製で服用間隔や時点が消える問題を修正

- 用法マスタで回数が固定されている場合は、確認した正式な用法コードから同じ回数を読み取ります。
- 過去の自由記載から推定された回数や時点を再入力の条件にしません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 同じコードの薬を選び直したときの用量確認を修正

- 履歴から複製した薬も、同一コードで選び直した候補と保存時の薬品名を規格まで含めて照合します。
- 処方の確認表に、選んだ候補の一般名、後発区分、マスターの剤形をまとめ、区分欄と重なる情報を省いて表示します。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 自由文から用量を推定する処理を登録経路から削除

- 旧式の用法解析を呼び出す二つの経路を削除しました。過去の処方とその原文は引き続き確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_homecare.py、tests/homecare/test_pharmacy_usage.py

#### 服用期間の確定結果を確認し、一時障害後も同じ受付番号で再送できるようにする

- 再送は手動のみです。確認した患者・操作者・内容・期限が変わった場合は再送を止めます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 薬剤を差し替えるときに引き継ぐ調剤指示を確認

- 調剤指示を引き継がないときは、戻って元の行を外し、新しい行に入力してください。混合比の解除はこれまでどおり別に確認します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js

#### 処方の服用期間を確定するときに処方元と最新の注意事項を確認

- 確認中に注意事項やアレルギー・副作用歴が変わった場合は送信しません。取消しと取消しの復元でも、選んだ患者の氏名と最新の情報を確認します。
- 開始日を入力していない処方や確定済みの履歴、訪問シートの参照で、患者情報の読込みは増えません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom_checks.js

#### 未分類の処方は用法と用量の原文で確認

- 選んだ範囲の外にある患者の氏名・薬剤名・用法・用量は、確認リストの応答に含めません。
- 過去の記録はそのまま保持し、確認リストで読み取った内容は保存しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_usage.py、mcs/views/local_chat/pharmacy.js

#### 処方の確認後に患者情報が変わっていたら入力を残して登録を停止

- 処方の訂正・服用期間の確定でも、表示した患者情報を照合します。取消しと復元では処方の患者と台帳の版を照合します。
- 履歴の「内容」に台帳の注意事項を表示します。再読込だけでは処方を送信しません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/clinical.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 採用する薬の品名と単位を保存前に再確認

- 採用薬の一覧では、現在のマスターの品名と単位を組み合わせて表示します。マスターから消えた薬は採用時の品名を残します。過去の処方と監査記録は変わりません。
- コードだけを送る従来のAPI呼び出しは、引き続き承認済みのマスターにそのコードがあるかを確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/views/local_chat/pharmacy_drugs.js、tests/homecare/test_pharmacy_adopted.py、tests/views/local_chat_dom_checks.js

#### 用法を戻したときも別の用法で入力した指示を確認する

- 途中で保存した場合は、保存時の用法と指示を基準にします。行を削除して元に戻した場合も未確認の状態を保ちます。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 用量や用法を直したときの頓用の回数や注射の指示の欠落を防止

- 薬剤が1つの剤では、1回量を変更すると自動入力した1日量と単位を読み直します。手入力した量と単位は上書きしません。
- 用法を読み取れなかった場合も、現在の入力内容で前回の処方との比較を更新します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 処方の同じ剤に薬品を追加し、マスターの単位と内訳を用量の横に表示

- 既存の量があるときは別の単位に自動で付け替えません。単位を変更するときは内訳の「単位換算」から進み、用量を確認します。
- 候補は上下キーと Enter、種別・剤形・力価区分は数字キーでも選べます。Ctrl+Enter または ⌘+Enter で確認に進めます。
- 医薬品の処方単位でも検索できます。処方の一覧ではコードと名称が一致する薬だけに現在の単位を補います。保存した値は変えません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/homecare.css、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、mcs/medications/drug_catalog.py、tests/homecare/test_pharmacy_rx_products.py、tests/homecare/test_pharmacy_drug_search.py、tests/views/local_chat_dom_checks.js

#### 処方で選んだ薬の表示内容を初回確認時にも照合

- 候補を選ぶと、確認画面で薬品名と重複しない一般名を併記します。
- 辞書が使えなくなった場合や選んだコードが見つからない場合も再選択が必要です。表示内容が同じ版への更新や、従来の手入力には影響しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_products.py、mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js

#### 用法の番号を公式候補の検索に使う

- 事業所の用法の内訳や患者の過去の用法は検索結果から処方に引き継ぎません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_usage_presets.py、tests/homecare/test_pharmacy_usage_preset_search.py、tests/homecare/test_pharmacy_usage_presets.py

#### 同じ薬を複数の剤に分けても服用指示が消えないように修正

- 同じ薬の行を移動・削除した場合も、それぞれの行で入力を確認します。明示的に空欄にしたときは、その行の指示を解除できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 内服の1回量が1日量を超える入力を防ぐ

- 分数も丸めずに比べます。回数は推定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dosage.py、tests/homecare/test_pharmacy_dosage.py、tests/homecare/test_pharmacy_dosage_limits.py

#### 剤を分けたときに注射の指示と頓用の回数を保持

- 登録済みの剤の区分や注射の指示が異なる場合は、薬剤の移動や剤の統合を止め、理由を表示します。
- 区分の変更で元の総量、日数、回数や注射の指示が外れる場合は、保存の確認画面に外れる項目と元の値を表示します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 以前の推定値を処方の再入力に使わない

- 以前の用量が1日分か1回分かを決めつけず、入力された文字と区分・間隔は「登録時の原文」で確認できます。
- 過去に手入力した区分や頓用の回数は残します。新しい登録では推定値を表す旧区分を受け付けません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rp.py、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js

#### 薬の候補を規格と単位で絞り、同じ品名の薬を見分けやすく

- 品名とマスターの単位に含まれる数値は、小数部の末尾のゼロを除いて照合します。単位の換算はしません。該当する候補は従来どおり採用薬、最近使った薬、その他の順に並べてから先頭20件を表示します。
- 採用薬の一覧は空白で区切ったすべての語で絞り込めます。数字だけの語は4桁以上でコードの一部にも一致します。処方入力の候補では従来どおりコードの先頭と照合します。
- 処方入力で選んだ候補の単位はコードに添えて表示します。用量や総量の入力には使いません。CSV取り込みで品名の完全一致を確認する条件も変わりません。
- 根拠: mcs/medications/drug_catalog.py、mcs/homecare/pharmacy/pharmacy_adopted.py、mcs/views/local_chat/pharmacy_drugs.js、mcs/views/local_chat/pharmacy_lines.js

#### 処方と調剤グループの入力エラーで修正箇所を通知

- 薬剤と調剤グループで服用時点の検査を共通化しました。保存できる服用時点は従来どおりです。
- 根拠: mcs/homecare/pharmacy/pharmacy_rp.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 前回の処方と比べるときに服用時点や回数の変更を表示

- 服用時点の並び順だけが変わった場合は同じとみなします。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、tests/homecare/test_pharmacy_prep.py

#### 処方の用法と回数の見出しを小さい画面でも正しく表示

- 広い画面では剤番号の列を狭め、薬剤名と用法を読む幅を広げました。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 処方の総量と単位を読み取りやすく表示

- 小さい画面での編集時は、回数と区分が重ならないように欄の幅を調整します。
- 根拠: mcs/views/local_chat/homecare.css

#### 処方の総量と単位の数字がつながる問題を修正

- 「10錠」や「50g」の表記と、保存済みの数量や単位は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 削除した薬を戻すときに元の日数と指示を保つ

- 元の剤が画面から消えた場合も、削除時の内容と比較し、異なる指示の薬を分けて復元します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 用量の再確認を最後に確認した単位と照合する

- 単位が空欄のまま確認しても、別の単位での確認にはなりません。薬品や剤形の変更による確認は残ります。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、tests/views/local_chat_dom_checks.js

#### 用法の数字の一部や異なる回数を1日量に使う問題を修正

- 数字の途中から「1回」「1日」を取り出さず、量に幅がある場合や同じ単位で1日量と1回量×回数が食い違う場合も、1日量を自動入力しません。
- 小数の掛け算は十進数のまま行い、余分な桁が入るのを防ぎます。手入力した値や保存済みの処方は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage.py、tests/homecare/test_pharmacy_usage.py

#### 処方の用法を矢印キーで選ぶときに候補の入れ替わりを防止

- 前回の処方から用法を探すときは、保存するときと同じく空欄の剤を数えません。前回の用法には現在の候補番号を表示せず、選ぶと内訳を開きます。詳細にも入力中の薬剤名を表示します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js

#### 服用しない時点を用法から自動入力しない

- 全角の数字や小数点、英字でも、半角と同じ書き方の回数と量を読み取ります。読み取れない文字は全角のまま残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage.py、tests/homecare/test_pharmacy_usage.py

#### 頓用や上限付きの用法から固定の1日量を入れないように修正

- 頓用や「発熱時」「必要に応じて」などの条件を含む用法では、1日の回数と量を自動入力しません。1回量に上限が付く場合も、その値に回数を掛けて1日量を求めません。
- 条件や上限のない「1日4錠」などの読取りと手入力は従来どおりです。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage.py、tests/homecare/test_pharmacy_usage.py

#### 変更した用法と保存済みの内訳が違う場合に確認

- 用法を読み取れない場合も、以前の内訳を残すときは確認が必要です。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js

#### 処方登録の候補に電子処方箋用法マスタを追加

- 厚生労働省の用法マスタ（2025年11月版）を加工し、2026年12月20日に有効な1,803件を同梱しました。
- 使用期間が終わった用法の自動置換や、薬剤辞書の有効化は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage_master.py、scripts/development/build_rx_usage.py、resources/rx-usage/usage.tsv、tests/homecare/test_pharmacy_usage_master.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_pharmacy_usage_presets.py

#### 処方の1回量を直したときに選択済みの服用時点を保持

- 用法そのものを変更した場合は、従来どおり手入力した内訳を保ち、自動入力した時点を読み直します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 用法を番号で選んだときに現在の登録内容を反映

- 番号を指定しない場合は、これまでどおり患者の前回の用法を優先します。
- 用法や読みにヌル文字などが含まれる場合は、個別の登録や修正でも該当する項目をエラーとして返します。
- 根拠: mcs/homecare/pharmacy/pharmacy_usage_presets.py、tests/homecare/test_pharmacy_usage_presets.py

#### 先頭にゼロが付いた用法番号をEnterで選べるよう修正

- 該当する番号がないときは入力した文字を残します。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom_checks.js

#### 処方元を統合した後も続けて登録する候補に同じ処方元を戻さない

- 候補を開くときと選ぶときに、同じ患者の登録済み処方から現在の処方元をまとめて確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_do_latest.py、tests/views/local_chat_dom_checks.js

#### 同じ受付で登録した処方元を前回Doの次の候補から除外

- 処方の登録・訂正後は、処方元を統合している場合は統合先の番号で、未連携の履歴は医療機関名と診療科で照合します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/homecare/pharmacy/pharmacy_api.py、tests/views/local_chat_dom_checks.js

#### 薬局の訪問日を変えたときに前の日の候補を消すように修正

- 実際の訪問時刻だけ保存できた場合は、訪問記録の入力画面と再確認画面に保存済みの時刻を表示します。
- 処方履歴を続けて読み直しても、前の読み込み結果やエラーが後から新しい履歴を上書きしません。
- 根拠: mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/pharmacy_history.js

#### 処方の取消しと復元の保存結果を照合する

- 取消時は操作者と理由のメモを照合します。復元時は取消情報が解除されたことを確認します。
- 根拠: mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom_checks.js

#### シート製剤の分量と日数を照合

- 厚生労働省の別紙にある対象について、シート単位の記録と個数での記録を区別しました。
- 別紙によって単位の記載が異なる製品は、入力した単位を別の単位に置き換えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rx_products.py、tests/homecare/test_pharmacy_rx_products.py

#### 薬剤名から用量へ進む操作と処方の再計算を改善

- 候補を選ばずに進んだ場合は薬剤コードを自動で付けません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 処方の保存結果を待つ間に画面を閉じるときは確認する

- 画面に残って結果を待つか、結果を待たずに閉じるかを選べます。保存完了後はこの確認を外します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom_checks.js

#### 処方の写しに記録した間隔を残す

- 電子処方せんの用法も過去の原文も、時点や1日の回数が記録と明らかに重なっている場合だけ繰り返しを省きます。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 端末登録と配布の案内で置き換える値を明示

- 同じ職員が端末を追加するときは、本人の職員IDを指定し、ブラウザごとに発行したリンクを使います。個人用画面の手順は変わりません。
- Slackのチャンネル作成結果が分からないときは、同名のチャンネルを確かめてから、退避する記録のIDと理由を指定するよう案内します。
- CSDCでは受領の確認状況、試行記録の有無、拒否の記録に応じて案内を分けます。自動更新用の設定も、照会が時間切れになった場合は同じ用途で照合します。
- 登録・送信・退避の条件や承認手順、通知先、既定値は変わりません。
- 根拠: mcs/ops/setup/account_setup.py、mcs/ops/setup/remote_access_setup.py、mcs/ops/setup/slack_channel_setup.py、mcs/ops/sdc/sdc_provision_cli.py、mcs/ops/sdc/sdc_cli.py、docs/guides/LOCAL_CHAT.md、docs/guides/INSTALLATION.md、docs/guides/UPGRADE_AGENT.md、docs/guides/SDC_SELF_MONITORING.md

#### 緊急判定の読取りに失敗したとき緊急投稿を通常通知にしないようにします

- 同期を中止しても投稿の取りこぼしはありません。カーソルは進まず、次回に同じ投稿を再度判定します。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_notifications.py

#### 保存日数の読取りに失敗したとき患者ファイルを削除しないようにします

- 利用者が90日・365日などへ延ばしていた場合でも、読取りの失敗で保存期間が短くなることはありません。
- 設定の値が壊れている場合も削除は行われません。正しい値へ直すと掃除は再開されます。
- 根拠: mcs/homecare/core/homecare_files.py、tests/homecare/test_homecare_files.py

#### 使われていない内部定数の削除と、判断結果の値の検査追加

- 流入の統計では、確認済みとみなす状態はこれまでどおり統計の問い合わせ内の指定で判定します。
- クラウド利用の判断結果は、これまでどおり判断を行う箇所で決まります。誤った値が入る経路はもとからありませんが、一覧が実際の検査に使われるようになったことで、将来の変更で誤った値が作られた場合は処理がそこで止まり、黙って誤った記録が進むことがなくなります。
- 根拠: mcs/views/inflow_stats.py、mcs/llm/cloud_request_guard.py

#### 訪問予定の日付変更で入力を保護し、日付をまたいだ「今日」を修正

- 巡回や職員の予定を更新して画面を読み直す際も、別の未保存の入力があれば確認します。職員の予定に初めから入っている日付だけでは変更とみなしません。
- 地図サービスが未設定のときは、訪問ルート欄に設定状況だけを表示します。住所などを送る前の案内は変わりません。
- 根拠: mcs/views/local_chat/schedule.js、tests/views/local_chat_dom_checks.js

#### 予定表を再発行した後の受け渡し記録と現在の不在を反映

- 受け渡し記録の取り消し後は、最後の発行以降に残っている記録で数え直します。記録が見つからない場合も、実際に渡していないとは判定しません。
- 現在利用していない施設や事業所、患者との関係がまだ始まっていない事業所は、渡した後の変更一覧に出しません。発行後の変更とは別に判定します。
- 根拠: mcs/homecare/core/homecare_handovers.py、tests/homecare/test_homecare_handovers.py

#### 担当未定の訪問だけの日も印刷・CSVの対象を選び直せるように

- 切り替えるまでは出力できないボタンを隠します。担当の範囲を自動で広げたり、切り替えと同時に出力したりしません。患者の範囲は変わりません。
- 根拠: mcs/views/local_chat/schedule.js

#### 会議の読み込み中も日別の訪問予定を表示

- 会議は専用の欄に表示し、読み込みが終わっても入力中の予定を保持します。会議がない日は欄を隠し、取得に失敗した場合はエラーを表示します。
- 根拠: mcs/views/local_chat/schedule.js

#### 訪問ルートの対象を選び直せるように

- 地図サービスを設定していないときは、訪問一覧の印刷・CSVだけを表示します。ルート作成時の送信先や送信項目は変わりません。
- 根拠: mcs/views/local_chat/schedule.js

#### 薬局の直接連絡と訪問作業の一覧を閲覧範囲に限定

- 一覧をページに分ける前に閲覧範囲外の記録を除きます。事業所全体での表示は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/pharmacy/pharmacy_episodes.py

#### 別の患者の保存通知が残る問題を修正

- 起動時の遅い応答で施設の候補が重複する問題を修正しました。
- 設定履歴の再読み込みや「今日の対応」の記録照合後も、キーボードで操作を続けられます。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/facilities.js、mcs/views/local_chat/settings.js、mcs/views/local_chat/today.js

#### 横断検索で濁点を含む一致箇所が抜粋から外れる問題を修正

- 投稿や添付を探す条件と表示件数の上限は変わりません。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_search_all_ocr.py

#### 全患者MCS検索の結果から本文や添付の一致箇所を開く

- 患者別の検索と同様に、開いた記録の文字と検索時の一致箇所を照合します。照合できない場合は強調せず、確認が必要なことを表示します。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/summary.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js

#### 全患者MCS検索で添付の文字を検索できなかった理由を表示

- 添付の文字を検索できなかった場合は未検索の件数を0件とせず、理由を示します。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/summary.js、tests/views/test_search_all_ocr.py

#### 横断検索で読み取れない添付の文字認識結果を未検索として数えるように修正

- 添付ごとに最新の記録だけを確認します。古い記録の文章は検索結果に戻しません。
- 読み取れない記録は検索結果の上限に含めません。文字がないことを確認できた添付は検索済みとして扱います。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_search_all_ocr.py

#### 検索の続きを待つ間に移動しても読んでいる位置を保つ

- 同じボタンを続けて押しても重複して読み込みません。読み込みに失敗したときは、その場で同じボタンを押して再試行できます。
- 本文・添付と投稿者名の両方を同時に読み込んでも、先に押した方の検索結果や次のページを見失わないようにしました。
- 根拠: mcs/views/local_chat/panels.js、mcs/views/local_chat/mcs.css、tests/views/local_chat_dom_checks.js

#### 横断検索の添付OCR結果を現行の添付に限り、抜粋位置のずれと誤ヒットを修正

- 検索のOCR候補は、読取側と同じ現行性の条件（成果物のスキーマ・実行契約・添付ID・入力のハッシュとバイト数が現行の添付と一致し、状態が成果物として有効）を満たすものに限られます。
- 抜粋の切り出し位置は、検索用に空白を除いて畳んだ文字列の位置を、表示する文字列の位置に対応付けてから使います。
- OCRのどのページにも検索語がない成果物は結果に出ません。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_search_all_ocr.py

#### 薬の検索候補と辞書の状態のずれを修正

- 検索後に辞書を読み直す処理を省き、候補と辞書の状態を一度の読み取りで取得します。
- 辞書の承認を確認できないときは、候補の選択と単位の自動入力を止めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_drug_search.py、mcs/medications/drug_catalog.py、mcs/views/local_chat_view.py、mcs/views/local_chat/pharmacy_lines.js

#### 意味解析の品質監査で、表記の違いや判断できない補助の答えを要確認にしないように修正

- 数量の照合は、NFKCで表記を揃え空白と大小文字を無視した部分一致、要約側の数量検査と同じ extract_quantities による数値と単位の突き合わせ、読点・カンマ・中黒・セミコロン・スラッシュ・空白で分けた各部分の照合の順に行います。数値以外の語は引用にあることを求めます。スラッシュの後ろが数値で始まる場合は分母を切り離さず、「1日3回」のように期間と回数がそろった頻度は別の項目として照合します。数字に挟まれたカンマ（1,500mL）は分けず、分けた部分が数字だけや単位だけのときは一致に数えません。
- 置き字として照合しない語は unknown・null・不明・未記載・未確認です。
- quantity_untraced は修復の対象から外し、薬剤詳細の所見と同じく要確認を決める理由にしました。要約の修復は事実の数量を変えないため、修復しても解消しませんでした。
- 薬剤の詳細確認の4つの質問、閾値、照合の基準は変えていません。change_kind と speaker_basis の答えは従来どおり記録し、確信が低くても要確認の理由にしません。
- 調査では、数量の照合で要確認になった事実の多くが表記の違いだけで、薬剤詳細の低確信の多くが change_kind と speaker_basis だけによるものという傾向が見つかりました。
- 根拠: mcs/semantic/semantic_audit_rules.py、mcs/semantic/semantic_assessment.py、tests/semantic/test_mcs_semantic_claim_audit.py、tests/semantic/test_semantic_assessment.py

#### ローカル判定への切り替え後にクラウドへの追加送信を防止

- 処理開始時と送信時のどちらかで local が指定されていれば、新規予約と送信を止めます。
- 同じ依頼の確定済み回答は、従来の範囲と履歴の確認を経て回収できます。
- 根拠: mcs/llm/cloud_inference.py、tests/semantic/test_semantic_local_recovery_only.py

#### 事実の多い投稿の要約が出力上限で切れて空になる問題を直す

- 入力の指紋（bundle_fingerprint）には世代1の要約の依頼文をそのまま残し、世代は指紋に入れません。事実候補の意味は変えておらず、要約の意味の変化は要約の意味世代（summary_meaning_generation）で表します。
- 世代2の要約は、固定の指示を system として先頭に送り、回ごとに対象の事実候補の番号だけを許す出力形式（json_schema の enum・件数と文字数の上限）で依頼します。上限ちょうどに届いた答えは打ち切りとみなし、回を分けて頼み直します。
- ローカルLLMでは1回あたり14件、クラウドでは選んだモデルの出力上限から決まる件数を目安に回を分け、同じ薬剤の候補は同じ回にまとめます。答えた回は保存し、期限で止まっても次の処理で続きから再開します。
- クラウドで品質確認後に要約を修復するときは、最初の送信前に修復用モデルの出力上限を確認し、不要な分割と同じ原文の再送を減らします。予算や送信条件は変わりません。
- 引用に数量がある候補には、その数量表記を依頼文に添え、その候補だけを参照する文に原文の表記のまま書くよう求めます（数量の照合で要確認になる原因を減らすため）。
- 世代2以降では、実行の識別子（execution_generation）に世代を加え、再処理の対象にします。旧世代の要約は、新しい要約と監査が書かれるまで表示・利用を続けます。
- 出力が上限で切れた要求の記録（semantic_long_output.json）は、世代2以降の要約では世代・出力上限・出力形式ごとに分けて覚えます。旧世代の記録は新しい要約の送信を止めません。事実抽出の記録の鍵は変わりません。
- 長い出力の再試行と要約の出力上限に使う出力の余地は、ローカルLLMの共通の計算（local_llm.output_room）を使います。
- 候補指紋の対象モジュール（semantic_candidate._MODULES）に semantic_summary_chunks を加えました。世代番号と世代2の指示文が指紋の定数に入ります。
- 要約の回の保存行（semantic_summary_chunk）は、同じ投稿にその世代以上の要約が書かれ、30日を過ぎたものを日次の保守で削除します。要約がまだ書かれていない行は、再開に使うため期間を過ぎても残します。
- 旧世代の結果（legacy_passed・legacy_skipped）は、旧レジストリの残件数で再処理待ち（runnable）として数えます。これまではこの状態で集計が例外になっていました。
- 根拠: mcs/semantic/semantic_summary_chunks.py、mcs/semantic/semantic_llm.py、mcs/semantic/semantic_transport.py、mcs/semantic/semantic_job_summary.py、mcs/semantic/semantic_summary_stages.py、mcs/semantic/semantic_store.py、mcs/semantic/semantic_reprocess.py、mcs/semantic/semantic_runtime.py、mcs/semantic/semantic_policy.py、mcs/semantic/semantic_candidate.py、mcs/core/history_retention.py、mcs/semantic/semantic_prior_registry.py

#### 別のタブでサインアウトしたときに古いログイン状態を使わない

- ブラウザの履歴から画面が復元されたときと、サインアウトの結果が分からず「状態を確認」を押したときも、最新の応答を使います。
- サインアウトや保存の操作は自動でやり直しません。別の端末のログインには影響しません。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom_checks.js

#### 事業所の設定を変更履歴より先に表示

- 変更履歴は引き続き管理者だけが確認できます。
- 根拠: mcs/views/local_chat/settings.js

#### ケアボードだけを使う場合も初期設定でスタンプ送信を切り替えられるよう修正

- カード通知がなく、ケアボードが閲覧専用の場合や操作者が未登録の場合は、切り替え項目を表示しません。
- 根拠: mcs/ops/setup/setup_wizard.py、tests/ops/test_setup_feature_toggles.py

#### OSに起動を止められた常駐処理を状態確認で知らせる

- `launchctl print` の last exit reason が OS_REASON_ で始まる場合、または properties に needs LWCR update がある場合を対象にします。通常の終了コード（0以外を含む）は対象にしません。
- 根拠: mcs/ops/services/service_launchd.py、mcs/ops/diagnostics/environment_diagnostics.py

#### 初期設定でAPIキーの形式に問題があるときにパスワードだけが変わる問題を修正

- 対話入力では警告を確認してそのまま進めることもできます。キーの保存確認と外部解析の利用条件は変わりません。
- 根拠: mcs/ops/setup/setup_integration.py、mcs/ops/setup/api_key_setup.py

#### 初期設定でケアボードと通知カードのスタンプ送信可否を別々に表示

- ケアボードで送信を許可する職員の登録方法を案内します。管理者も操作者への登録が必要です。
- 送信のオン・オフはケアボードと通知カードに共通の設定だと明記しました。
- 根拠: mcs/ops/setup/setup_wizard.py

#### 更新の再起動中に共用PCのログインが切れる問題を修正

- 返事を待つあいだも画面は表示しません。タブの題名は「接続を待っています」になります。
- 返事がないとみなすのは、通信の失敗、確認の時間切れ（10秒）、サーバーが止まっているあいだに手前の中継が返す502・504、台帳が一時的に使えないときにケアボードが返す503だけです。
- サーバーが答えた場合は、ログイン終了（ログイン状態の確認で未認証、またはログインが必要との応答）に限らず、ログインが許可されていないなどの拒否や JSON でない応答でも、共用PCのロック解除の値をその場で消してロックします。
- 根拠: mcs/views/local_chat/resident_session.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/app.js

#### 患者の基本情報を先に表示

- 概要と詳細の取得時にそれぞれ閲覧範囲を確認し、台帳の更新や日付の変更を判別できるようにしました。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js

#### Slackのスタンプ欄に自分が押した種類と取消を反映する

- 表示したメニューと同じ投稿の最新の選択を比べ、選択だけが変わった場合も同じカードを更新します。件数と本文が変わらない場合に新しい投稿を通知したり、確認済みの記録を取り消したりしません。
- ボタンの期限が切れただけでは更新しません。送信結果が不明なカードは保留を維持します。MCSへの送信条件や既読化は変わりません。
- 根拠: mcs/notify/notify_card_renders.py、tests/adapters/slack/test_slack_stamp_refresh.py

#### Slackでスタンプを選んだ本人に、MCSへの反映結果を知らせる

- スタンプの選択またはフォームの確定から、Slackで本人への結果通知を最長1時間待ちます。送信先や権限を再確認し、操作した本人だけに通知します。投稿やスタンプの変更で操作が拒否されたときも、確認中のままにせず、最新のカードでの再確認を案内します。MCSへの送信期限は20分のままです。
- 受付の通知が遅れても、結果の後に「確認中」が届かないようにします。同じボタンを続けて押しても、古い結果の処理で新しい通知が消えません。1時間たっても結果が届かない場合は、押し直さずにMCSで元の投稿を確認するよう案内します。
- 本人確認や期限切れなどで拒否が確定したときは、該当するメニューを更新します。添付などの配信が保留中なら、保留が解けてから更新します。押し直さない限り新しい操作は作りません。結果不明の操作も自動で再送しません。
- ケアボードにも本人確認と期限切れの理由を表示します。稼働状況に収集時の本人確認の状態と、送信結果や未送信理由ごとの件数を記録します。送信前の本人確認、承認条件、既読化は変わりません。
- 根拠: adapters/slack/actions.py、adapters/common/registry.py、adapters/common/text.py、mcs/stamps/stamp_write.py、mcs/notify/notify_actions.py、mcs/notify/notify_card_renders.py、mcs/notify/notify_cards.py、mcs/ops/local_chat/local_chat_stamps.py、mcs/views/local_chat/ops.js、mcs/ingest/health_report.py、mcs/ingest/run_check.py、tests/adapters/slack/test_slack_stamp_refresh.py、tests/adapters/slack/test_slack_human_receipt.py

#### Slackの通知に、再取得したスタンプの件数と取り消しを早く反映する

- 押した人を取得した投稿は、件数と押した人をまとめて反映します。対象外、取得失敗、件数上限などで一覧を取得できない場合も、確認できた件数を反映します。時間切れの場合は従来の巡回で確認します。
- 送信結果が不明なカードや復元直後の保留を解除しません。通知を止めた実行では、再取得した件数や押した人の保存だけを行います。既読化やMCSへの送信条件は変わりません。
- 稼働状況にスタンプ変化の件数、押した人の取得状況、カード更新計画の件数を追加しました。患者や投稿を識別する情報、押した人の氏名は含みません。
- 根拠: mcs/ingest/collection_stages.py、mcs/core/ledger/ledger_capture.py、mcs/notify/notify_cards.py、mcs/ingest/health_report.py、mcs/ingest/run_check.py、tests/ingest/test_reaction_actors.py、tests/ingest/test_message_metadata.py

#### 閲覧用データの更新で検証時の読み込み負荷を軽減

- 読み取り専用のマップはファイルの大きさ、SQLiteの制限、4 GiBのうち最小の範囲です。稼働中の台帳、バックアップ、復元処理には使いません。
- 一時コピーの作成時に、指定した保存形式への切り替えを確認します。切り替えや検証に失敗した場合は従来の公開分を残します。
- 根拠: mcs/core/ledger.py、mcs/core/snapshots.py、tests/core/test_ledger_candidate_validation.py、tests/core/test_snapshot_maintenance.py

#### 分割した返信の配信履歴を整理した後も、親投稿の更新を通知

- 配信内容の整理後も、見出しと本文を分けた投稿は送信記録に残る投稿番号で判定します。
- 従来の形式で複数の投稿をまとめて送った場合の判定と、一部の送信に失敗した場合の扱いは変わりません。
- 根拠: mcs/notify/notify_parts.py、tests/notify/test_incomplete_part_health.py

#### 分割要約の通信失敗時に余分なJSONエラーを記録する問題を修正

- 検証失敗を記録するかどうかは、失敗した回に応答文字列を受け取ったかで判断します。
- 根拠: mcs/semantic/semantic_llm.py

#### 再起動で同じ解析条件が別の候補と判定される問題を修正

- 従来どおり長い検査項目名を優先します。同じ長さの名前に限り、文字順で並べます。
- 添付の再処理を止める条件、抽出処理の予約確認、データベースの競合を記録する工程名も候補指紋に影響します。いずれも事実の解釈を変更しません。承認の照合は省略しません。
- 根拠: mcs/extract/clinical/clinical_labs.py、mcs/extract/attachment_inference.py、mcs/extract/attachment_inference_checkpoints.py、mcs/extract/attachment_ocr.py、mcs/extract/llm/extract_llm_errors.py、mcs/llm/cloud_backlog_codes.py、tests/extract/clinical/test_lab_names_gen12.py

#### 退職の確認後に担当件数が変わったら保存前に再確認

- 予定訪問、未完了タスク、担当中の患者、当番、外部IDと、有効な職種別機能が表示する作業の件数を、退職を記録する直前に照合します。残存状況を取得できない場合も画面からは保存しません。
- 管理者権限や資格の条件は変わりません。確認した件数を送らない従来のAPI呼び出しは、これまでどおり利用できます。担当の自動変更は行いません。
- 根拠: mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/staff.js、mcs/views/local_chat/homecare.js、tests/homecare/test_pharmacy_episode_assignments.py

#### 固定URLからパスキーでログインし、共用PCで職員を切り替えられます

- 個人端末ではログインから30分以内にパスキーを登録できます。同じ職員が追加登録するときは、その固定URLで使える登録済みのパスキーを除外します。配信元と異なるTailscaleアカウントの個人端末は管理者の承認が必要です。
- 共用PCの初回登録には職員と端末を指定した30分間有効な使い捨てコードを使えます。登録だけでは患者画面を開けません。ログインは最長8時間です。
- 共用PCで通信の応答を待つ間に操作した場合も、最後の操作から無操作時間を数えます。応答を待った時間だけログインが延びることはありません。
- 管理者が職員の全端末をサインアウトすると、その職員のパスキーと未使用の登録コードも無効になります。通常のサインアウトではパスキーを残します。
- Tailscale Serveを使う閲覧専用の設定は変わりません。
- 根拠: mcs/homecare/core/homecare_sessions.py、mcs/ops/local_chat/local_chat_passkeys.py、mcs/ops/setup/remote_access_setup.py、mcs/views/local_chat/resident_session.js、docs/guides/LOCAL_CHAT.md

#### 職員切替後の返信と経過メモの下書き復元、二重送信を修正

- 保存結果が不明で再送用のキーがない場合や再送期限を過ぎた場合は、「記録を再読み込み」で最新の記録を確認してから送信できます。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 職員の週の訪問件数に含まれる予定と、週40件の確認対象を明示

- 週40件を超えた職員には氏名と職員IDを表示します。確認対象の種類を取得できない場合は「未取得」と表示します。
- 根拠: mcs/homecare/core/homecare_stats.py、mcs/views/local_chat/statistics.js

#### コード中のコメントの参照先を現行のファイルに合わせる

- コメントと docstring だけの変更で、コードと定数は変えていません。意味解析の候補指紋に含まれる定数（semantic_candidate._constants_witness の値）は変わらず、MEANING_CONTRACT_VERSION と抽出の世代番号も上げていません。
- clinical_labs.py はファイルのバイトが変わるため、tests/extract/test_attachment_contract_generation.py の REVIEWED に新しい digest を記録しました（保存される抽出結果は変わりません）。
- 復旧ツールの入口 mcs_recover.py は補助ファイルの hash を SUPPORT_FILES に固定しているため、mcs_recovery_core.py の新しい hash に更新しました。これに伴い、導入時に作られる復旧ツールの世代のフォルダ名（runtime- と世代のhash）が新しくなります。
- deployment/ の変更は実機に自動では反映されません。復旧ツールの動作は変わらないため、反映の操作は不要です。
- 根拠: mcs/extract/clinical/clinical_labs.py、mcs/semantic/semantic_jev.py、mcs/patients/rollup_builder.py、deployment/recovery/mcs_recovery_core.py、deployment/recovery/mcs_recover.py

#### チャットの更新時にスタンプの送信可否を再確認

- 同じ職員のログインを再確認したときも、依頼の下書きを残してスタンプ欄を更新します。送信には引き続き理由の入力と確認が必要です。
- 根拠: mcs/views/local_chat/resident_session.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/ops.js

#### 投稿のスタンプ件数と取得状態をまとめて表示

- 件数と押した人の情報の取得時刻は別々に表示します。画像を読み込めないときはスタンプ名を表示します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/mcs.css

#### スタンプ送信中の再操作を防ぎ投稿詳細の更新を反映する

- 送信・切替・取消は引き続きワンタップです。確認済みの結果は、選択が反映されたときか、結果より新しい観測が届いたときに表示を切り替えます。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/chat.js、tests/views/local_chat_dom_checks.js

#### スタンプの受付結果が分からないときの重複送信を防止

- スタンプ操作を受け渡すファイルの保存中にエラーが起きても、すでに処理が始まっている可能性があるため、受付結果を不明として扱います。
- 操作を受け付ける前の権限や対象の確認、監査記録、送信結果を照会できる職員の範囲は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_stamps.py、tests/homecare/test_homecare.py

#### スタンプ送信の応答が途切れたときに投稿をその場で更新

- 受付番号が分かるときは、これまでどおり「送信結果を再確認」で同じ操作の結果を読み直せます。
- 根拠: mcs/views/local_chat/ops.js、mcs/views/local_chat/mcs.css

#### スタンプを再送せずに送信結果だけを再確認

- 操作を受け付けたあとに結果不明と表示された場合も、時間をおいて再確認できます。受け付けたかどうかが不明な場合は照会できません。
- 同じ時点の投稿を開き直しても、表示中の送信結果を再確認できます。
- 追加の照会はボタンを押すごとに1回です。送信条件、自動確認の回数、操作の承認手順は変わりません。
- 根拠: mcs/views/local_chat/ops.js、docs/guides/LOCAL_CHAT.md、tests/views/local_chat_dom_checks.js

#### スタンプの種類が正しくない操作を受け付けないように修正

- 画面と処理側で操作の形式を同じ条件で検査します。通常の送信・切り替え・取り消しの手順は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_stamps.py、mcs/stamps/stamp_contract.py、mcs/stamps/stamp_write.py

#### 原文重視でスタンプの確定後に選択を更新

- 原文を自分で開いたときや、別の操作に移ったときは自動で読み直しません。標準とコンパクトでは、原文は初めは閉じています。
- 根拠: mcs/views/local_chat/chat.js

#### 別の端末で変更された自分のスタンプをケアボードに反映

- 送信の許可条件は変わりません。拒否された操作を自動で再送することはありません。
- 根拠: mcs/stamps/stamp_write.py、tests/stamps/test_stamp_write.py

#### スタンプの送信結果を読み取れないときは結果不明と表示

- 送信の承認条件や照会時の閲覧範囲、操作記録の条件は変わりません。
- 根拠: mcs/ops/local_chat/local_chat_stamps.py、tests/homecare/test_homecare.py

#### スタンプの再確認後も操作中の投稿にフォーカスを残す

- 再確認では前の受付結果だけを読み、送信し直しません。ほかの操作に移った場合や入力中は自動で画面を切り替えません。
- 根拠: mcs/views/local_chat/ops.js

#### 送信結果を待つ間に更新したスタンプの操作を再開

- 送信結果を受け取るまでは同じ投稿から再送できません。操作前の投稿や別のスタンプが表示されている場合も、確認済みとして扱いません。
- 根拠: mcs/views/local_chat/ops.js、tests/views/local_chat_dom_checks.js

#### スタンプを送信できない理由を投稿に表示

- 投稿ごとの本文の未取得やスタンプの再取得失敗は引き続き表示します。
- 根拠: mcs/views/local_chat/ops.js

#### 確認した投稿の取得時点が変わったらスタンプの操作を停止

- 操作対象やスタンプの状態はサーバーで照合します。職員の権限と実行結果の記録は従来どおり必要です。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/ops.js、mcs/ops/local_chat/local_chat_stamps.py、tests/homecare/test_homecare.py、tests/views/test_local_chat.py

#### スタンプの時刻を読み取れない場合もほかの処理を継続

- 投稿と同じ条件で確認時刻と取得時刻を検査し、時刻が不正な送信や取り消しは受け付けません。結果通知の再試行時刻が不正でも、スタンプを再送することはありません。
- 根拠: mcs/stamps/stamp_write.py、mcs/stamps/stamp_contract.py、mcs/core/site_time.py

#### 別の投稿が更新されてもスタンプの送信結果を再確認

- 同じ投稿のスタンプを再取得したかを、選択内容と取得時刻で確認します。投稿一覧の更新だけで送信ボタンを戻しません。
- 再確認は発行済みの受付番号を使います。スタンプを再送しません。
- 根拠: mcs/views/local_chat/ops.js

#### 投稿が多いときも直近のスタンプを再確認する

- 優先枠と通常枠のそれぞれで、スレッドの更新頻度に応じた待ち時間と、再取得の予定を過ぎた時間の両方を使います。直近の投稿に早く順番が回る分、古い投稿の再取得が従来より遅れる場合があります。
- 取得範囲、対象になる間隔、失敗から6時間の待機、既読化や通知の条件は変わりません。
- 根拠: mcs/core/ledger/message_observations.py、tests/core/test_metadata_watch.py

#### 独立接続の依存 idna を 3.22 へ更新

- 上流の修正は右から左へ書く文字を含むドメイン名への Bidi 規則の適用と、不正な入力へのエラー処理の強化です。
- あわせて CI で使う uv を 0.13.13 から 0.13.14 へ更新しました。こちらは開発用の部品で、製品の動作には関係しません。
- 根拠: deployment/requirements-standalone.txt、deployment/requirements-standalone.lock、.github/workflows/ci.yml

#### MCS単独運用で閲覧対象を指定したプロジェクトに絞れるよう修正

- 対象のIDを指定しない場合は、既存の自動設定を維持します。初回設定の既定値やHermes連携の動作は変わりません。
- 根拠: mcs/ops/setup/setup_integration.py、tests/ops/test_review_fix_setup.py

#### install.sh の再実行で Hermes 連携と MCS 単独接続を切り替えられる

- 切り替えは検証済みの設定の公開経路で確定し、途中で設定や提供元の記録が変わった場合は何も変更せず停止します。
- 許可ユーザーなどの範囲はセットアップが集めるため、MCS 単独接続への切り替えは接続設定が無くても確定します。Bot の認証情報を含む接続設定が未登録の間は、再実行でも初期設定を案内します。接続設定を登録するまでの間は、個別の設定変更・更新の事前検査・失敗ジョブの再試行が設定検証を通らず実行できず、init で解消されます。
- 初回導入の設定では、導入時の選択が bootstrap 用の検証済みの経路で確定し、再実行では読み取り専用の照合で確認されます。
- Hermes 管理のAIサーバーの登録が残っている間は、ログイン時の競合を避けるため MCS 管理のサーバーの導入とモデルの移動を行いません。登録を削除して再実行すると、固定版と一致するモデルを自動で移動します。移動できるモデル（固定版と同じ大きさのもの）は事前確認と容量見積もりで取得済みとして扱い、ダウンロード先への接続を必須にしません。前のモードの MCS 管理サーバーが旧パスで稼働中の間は、移動ではなく同じボリューム上で共有し、旧パスを残します。以前に選んだモデルは前の保存先にあっても引き続き選ばれます。
- MCS 単独接続へ切り替えた後は、Hermes 連携時に登録済みの /mcs コマンドが呼び出しのたびに確定済みの設定を確認して拒否し、Hermes 側の旧い許可範囲で閲覧・操作が続かないようにしました。Hermes の gateway を再起動するまで、この確認は以前のプラグインには反映されません。
- 根拠: install.sh、deployment/install/runtime.sh、mcs/ops/install_options.py、mcs/core/provider_settings_write.py、hermes_plugin/__init__.py

#### Slack 接続のSDKを slack-sdk 3.51.0 へ更新

- 上流の修正には表ブロックの行数・列数の制限を API に合わせて検査する変更と、OAuth のトークン交換で古いトークンを送らない変更が含まれます。この接続は表ブロックと OAuth 経路を使っていません。
- あわせて開発用のワークフローで使う claude-code-action を v1.0.296 から v1.0.297 へ更新しました。こちらは製品の動作には関係しません。
- 根拠: deployment/requirements-standalone.txt、deployment/requirements-standalone.lock、.github/workflows/agent-claude.yml

#### 統計の期限超過の判定ずれと、推移で取得できていない月が0件に見える問題を修正

- 統計の期限超過はタスク一覧と同じ条件で判定し、事業所の日付と時刻は集計の最初に1回だけ取得します。時刻指定のない当日期限は従来どおり期限超過に含めません。
- 推移の各区分は、収集側が確認済みの範囲（カバレッジの水位）をサーバーが系列に添え、その範囲を超える区分を「未取得の可能性」と示します。確認済みの範囲内の0件は、観測済みの0件として従来どおり表示します。
- 組織・職種の選択肢は、保存されている名前そのものも候補に残します。「Clinic, Inc.」のようにカンマを含む1つの組織名を選んだときは、その名前1件として完全一致で集計します。選択肢に一致しない指定は、従来どおりカンマで分けた複数指定として扱います。
- 添付OCRの横断検索では、同じ時刻の投稿が候補の上限で切り詰められるとき、最終的な並び（新しい投稿順）と同じ順で選びます。
- 根拠: mcs/views/office_report.py、mcs/views/office_report_homecare.py、mcs/views/local_chat/statistics.js、mcs/views/local_chat_view.py、tests/views/test_office_report.py

#### Strata の送信前の拒否と通常モデルの処理枠の扱いを修正

- 処理枠を指定しない Strata の通信が失敗しても、通常モデルの枠の空きを待ったり、その枠を利用対象から外したりしません。成功時も通常モデルの障害記録を消しません。
- 送信後に応答が途絶えた場合は、引き続き処理の完了を未確認として扱います。
- 根拠: mcs/llm/transport/local_llm.py、tests/llm/test_strata_call_accounting.py

#### Strataの選択記録と稼働モデルのずれを環境診断で検出

- 管理対象の接続に選択記録がある場合は、同時処理枠の数にかかわらずモデルIDの不一致や確認不能を検出します。複数枠でも実行時と同様に各枠の文脈長を確認します。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py、tests/ops/test_strata_diagnostic_slots.py

#### Strataの文脈長が不明な場合や不足する場合の診断を修正

- 使用中のStrataモデルとサーバーのモデルが一致した場合に、同時処理枠のn_ctxを確認します。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py、mcs/llm/transport/llm_switch.py

#### Strataの推奨設定で同時処理枠の不足を誤報する問題を修正

- 診断で取得済みのモデル情報を照合し、別ポートやモデル情報の欠落時には従来の枠数チェックを維持します。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py

#### 再ログイン後にローカルモデルの自動比較から復旧できない問題を修正

- 元の起動設定、ポートを所有するプロセス、モデル、空き状態を確認してから切替記録を更新します。
- 根拠: scripts/evaluation/compare_local_backends.py、tests/llm/test_compare_preset_identity.py

#### Strata 比較中にサーバーが停止した場合の復旧を修正

- 停止状態や登録先を確認できない場合は復旧を中断します。
- 比較前のモデルが応答し、処理中でないことを確認するまで復旧記録を保持します。
- 根拠: mcs/llm/transport/llm_switch.py、scripts/evaluation/compare_local_backends.py

#### まとめ配信の薬剤辞書検索で表示上限を超える候補の件数を案内

- 処方入力用の候補と同じ検索処理を使い、患者の情報や採用状況はまとめ配信の候補に含めません。
- 根拠: mcs/views/local_chat_view.py、mcs/views/local_chat/summary.js、tests/homecare/test_pharmacy_drug_search.py

#### 履歴の分割要約でモデル変更前の部分回答が混ざる問題を修正

- 提供元の優先順や一時的な障害だけでは購入済みの回答を無効にしません。
- 予約と精算結果、対象、入力、処理世代、要約段階、推論設定を照合できない部分は再送せず保留します。
- 複数の提供元で分担した場合は各提供元の精算記録を確認します。ローカルでの処理に切り替えたときは、入力が長く再分割が必要な場合も、置き換えたクラウドの回答を混ぜません。
- 根拠: mcs/semantic/semantic_summary_chunks.py、mcs/semantic/semantic_llm.py、mcs/semantic/semantic_summary_stages.py、tests/semantic/test_summary_parts.py、tests/semantic/test_summary_part_receipts.py

#### 過去のまとめを読み込んでも、選んだ時刻に戻る必要がなくなりました

- 文字を大きくすると、一覧をまとめの上に移して本文を読む幅を確保します。スマホでは横に並んだ時刻をキーボードで選ぶと、そのボタン全体が見えます。
- 以前のまとめを取得できない場合は、同じ場所で再度読み込めます。表示できるまとめがない期間を挟んでも、続きがあれば前の期間へ進めます。
- まとめの内容、対象の患者、配信先と配信時刻は変わりません。
- 根拠: mcs/views/local_chat/summary.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/app.js、mcs/views/local_chat/boot.js、docs/guides/LOCAL_CHAT.md、tests/views/local_chat_dom_checks.js

#### 同じ薬の事実をまとめた要約でもクラウド修復の記録を保持

- 記録された順序で依頼文を再現し、事実番号の重複や欠落、範囲外の番号、元の依頼文との不一致は引き続き拒否します。
- 根拠: mcs/semantic/semantic_summary_stages.py、tests/semantic/test_backend_audit_semantic_context.py

#### 要約の修復中や中断時の表示を修正

- ローカルでの修復にも入力の長さに応じた出力上限を適用します。
- 入力や判定条件が変わった要約には、従来どおり新しい監査結果が必要です。
- 根拠: mcs/semantic/semantic_job_audit.py、mcs/semantic/semantic_store.py、mcs/semantic/semantic_send_gate.py

#### 保留中の要約修復の確認で事実の参照番号の形式を先に確かめる

- _summary_repair_pending は facts_id を同じファイルのほかの参照番号と同じく type(x) is int かつ正の値で検査し、検査を通った値だけを SQL に渡します。
- 根拠: mcs/semantic/semantic_summary_stages.py

#### 要約の修復待ちが続いても前の合格済み要約を保持

- 原要約と監査入力、世代、指摘、監査結果が一致する場合は最新の修復待ち記録を再利用します。未送信を確認できた場合だけ予約を解除し、送信後や異常終了後は再送しません。
- 根拠: mcs/semantic/semantic_summary_stages.py、mcs/semantic/semantic_job_audit.py

#### 長い要約の再開時に回答済みの部分を再利用

- 修復のため分けた場合も同じ入力と世代の回答だけを再利用します。モデル・費用上限・公開条件は変更しません。
- 根拠: mcs/semantic/semantic_llm.py、mcs/semantic/semantic_summary_chunks.py、tests/semantic/test_summary_split_resume.py

#### 全患者MCS検索と薬剤辞書検索で本文と薬品名を行の幅いっぱいに表示

- 日本語の変換中は検索せず、500文字を超える場合は入力欄の近くに上限を表示します。
- 狭い画面でまとめ配信の日時一覧を本文の上に移し、横断新着集計の長い行を画面幅に合わせて折り返します。
- 根拠: mcs/views/local_chat/summary.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom_checks.js

#### 過去の監査結果を検証してから新しい世代の解析を再開

- 元の入力や監査内容が一致しない場合と、否定する判定が残る場合は保留します。監査の承認条件・モデル・費用上限は変更しません。
- 根拠: mcs/semantic/semantic_job_audit.py、mcs/semantic/semantic_job_summary.py、tests/semantic/test_optional_jev.py

#### Tailscaleの確認が一時的に失敗しても、個人用HTTPSのケアボードが止まったままにならないようにします

- 確認できなかった間は、ページも患者情報も返しません。確認できなかった結果を確認済みとして扱いません。
- 確認不能が3回以上続き最初の失敗から30秒以上経過すると、接続を断り続けるより再起動のほうが早く復帰できるため、待ち受けを止めてサービスの自動起動に復帰を委ねます。
- 「確認できなかった」とするのは、Tailscaleから使える答えが得られなかったときだけです（時間切れ、コマンドの失敗、読めない出力、起動中の状態、ネットワークの経路の一覧を取得できないとき）。
- 固定した端末（ノード・アカウント・アドレス・ネットワークの経路）や、同じ名前を使う別の公開設定が実際に変わったと確かめられたときは、従来どおり待ち受けを止めます。ログアウト、端末の鍵の期限切れ、タグ付け、HTTPS証明書の名前やアドレスがなくなったことをTailscaleが答えた場合もこれに含め、待ち受けを止めてサービスの自動起動で確認し直します。
- 根拠: mcs/ops/local_chat/tailnet_https.py、mcs/ops/local_chat/tailnet_client.py、tests/ops/test_tailnet_https.py

#### 当日に期限時刻を過ぎたタスクを患者タブとシフト申し送りで優先表示

- 期限時刻と同じ分までは本日締切に含めます。時刻の指定がないタスクは、期限日の翌日から期限超過に含めます。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/homecare/core/homecare_tasks.py

#### タスクの期限日を事業所で保存した日数に合わせる

- 設定を取得できなかったときは期限欄に案内を出し、そのまま登録する場合に日付を確認します。作成ボタンを押した後に設定の取得が終わって期限が変わった場合も、登録前に確認します。
- 手動で選んだ日付、期限なしの指定、訪問から引き継いだ日付はそのまま使います。
- 今後の初回保存は変更履歴の変更前に「未設定（当日）」と表示します。設定を変更できる職員の権限、変更理由の記録、保存前の確認は変わりません。
- 根拠: mcs/homecare/core/homecare_settings.py、mcs/views/local_chat/settings.js、mcs/views/local_chat/collab_composer.js

#### タスクを切り替えた後の経過メモの二重登録を防止

- 保存結果が分からない場合は、同じ職員が元のタスクで「同じ内容で再送」を選ぶと、初回の送信時刻を基準に期限を確認し、元の本文と送信キーで再送します。
- 返信と経過メモは再送期限を過ぎた場合に再登録を止め、ログインが終了すると再送用の入力を破棄します。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/resident_session.js

#### 担当が変わった後の通知からの誤操作を防止

- 前の担当者が古い画面から担当変更の通知を使って着手・完了を送っても、タスクの状態と通知の既読状態を変更しません。
- 非表示の通知にはタスクの着手・完了やメッセージの確認ボタンを表示しません。一覧に戻すと、その時点で実行できる操作を表示します。
- 根拠: mcs/homecare/core/homecare_notifications.py、mcs/views/local_chat/notifications.js

#### 訪問から作ったタスクに訪問番号と現在の状態を表示

- 予定表、巡回、患者の訪問記録、訪問順のチャットからタスクを作るとき、患者と訪問番号を照合して保存します。訪問番号だけが指定された場合も、訪問から患者を特定して従来の部屋の照合を行います。
- 訪問を変更した後は、タスクの詳細や通知を読み直すと変更後の訪問日時と状態が分かります。訪問の中止とタスクの取消は別々に表示します。
- 訪問を変更しても、タスクの担当者、期限、進行状況は自動では変わりません。
- 根拠: mcs/homecare/core/homecare_tasks.py、mcs/views/local_chat/collab_composer.js

#### 事業所内のスタンプが二重操作で消えるのを防ぐ

- 投稿と返信で、職員、投稿、版、スタンプの種類と結果を照合します。閲覧範囲と個別連絡の宛先を確認したうえで、変更したときだけ操作履歴に残します。
- 「？」の吹き出しから、誰がどのスタンプを押したか確認できます。選択中のスタンプにはチェックを表示します。
- 保存後は該当する投稿のスタンプだけを取得します。MCSやSlackへの送信、確認記録、通知、既読化の条件は変わりません。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.css、tests/homecare/test_homecare_notifications.py、tests/views/local_chat_dom_checks.js、docs/guides/LOCAL_CHAT.md

#### 「今日の対応」で先に選んだ候補の依頼画面が遅れて開く問題を修正

- 候補の詳細を受け取った時点で、閲覧範囲、職員、患者の部屋、起点の投稿を照合します。依頼の作成に必要な確認手順は変わりません。
- 根拠: mcs/views/local_chat/today.js

#### 「今日の対応」で確認項目を先に表示

- 種類別の件数と未取得のある部屋も一覧の取得時に表示します。
- 根拠: mcs/views/local_chat/today.js

#### 初回取得の履歴だけで確認済みのカードを未確認に戻さない

- 閲覧できる部屋ごとに履歴の範囲をまとめて調べ、対象になる新しい返信があれば一覧に残します。確認記録は変更しません。
- 根拠: mcs/notify/notify_task_views.py、tests/notify/test_card_extras.py

#### 更新前のディスク見積もりでローカルAIの再利用判定を導入時と一致させる

- 稼働中モデルの plist 読み取りでXMLの実体参照（&amp; など）を install.sh と同じ順序でデコードするようにしました。
- ポート8080の既存サーバーを再利用する条件に、install.sh と同じく launchd に ai.mcs.llamaserver が登録されていないことを追加しました。
- launchd の確認には既存の共通の読み取り専用プローブを使います。
- 根拠: mcs/ops/update/update_preflight.py

#### 緊急訪問の人員候補で、訪問の状態に無い値との比較を削除（動作は変わりません）

- 訪問の状態は台帳の制約で予定・完了・取消の3つに限られ、空にもなりません。照会に残っていた、存在しない状態（voided）との比較を削り、取消だけを除く条件にしました。件数は変わりません。
- 根拠: mcs/homecare/core/homecare_urgent.py

#### 画面の編集フォーム・監査ログ・通知まわりのずれと、患者の部屋リンクの復元を修正

- 関係機関の機関情報と担当者情報の編集フォームが開けます。これまでは開こうとすると画面内で処理が止まり、編集できませんでした。
- 監査ログは、種別や絞り込みを切り替えた直後に遅れて届いた前の結果を表示しません。CSV出力も、常に表示中の種別の行だけを出力します。
- 患者情報や部屋の情報画面から開いたMCSの部屋は、再読み込みやリンクの開き直しで患者情報または情報画面へ戻り、部屋と患者の対応を確かめてから開き直せます。これまでは対応付けが変わっていても部屋がそのまま開くことがありました。患者一覧や通知から直接開いた部屋は、従来どおり部屋へ復帰します。
- サーバーからの応答が本文の途中で切れたときも、接続の待機と自動の読み直しが始まります。
- 同じ患者で投稿の詳細を開き直しても、中断の監視が患者の切替まで残り続けません。
- MCSの部屋の応答で部屋IDの組が不正な値のとき、単室の患者として扱わずに読み直しを案内します。
- 通知の初回確認が終わっていないタブでは、バッジだけの確認で初期化済みとみなしません。タブを再び開いたときに過去の通知がまとめて新着として表示されることがありません。
- 通知の「すべて既読」は、並び替えを変えている間や重要度・検索語で絞り込んでいる間は押せず、理由をヒントに表示します。対象が表示の範囲と一致するときだけ使えます。
- まとめ配信・横断集計の検索で、入力欄を空にして検索し直したとき、先に始めた検索の結果が後から入力案内を上書きしません。
- まとめ・職員管理・監査ログのタブをキーボードで切り替えたとき、選択したタブにフォーカスが残り、矢印キーでそのまま移動できます。
- 退職した職員を在籍に戻す確認では、退職時に終了した当番と外部IDは無効のままであること、終了していないものだけが再び有効になることを案内します。
- 事業所の運用構成カードが案内する設定確認コマンドを、実際に使える形（python3 mcs/ops/mcs_setup.py settings）に直しました。
- 運用画面でMCS依頼の一覧を読み込めなかったとき、内部の記号ではなく状況を説明する文を表示します。
- MCS登録データで複数の表があるとき、最初の表でも横スクロールの案内とキーボード操作が使えます。
- 共有PCで画面がいったん隠れてから戻ったときも、ロック前の警告が表示されます。
- 訪問の日のカンファレンス・会議が読み込めなかったとき、0件のときと区別して読み直しの操作を表示します。
- 根拠: mcs/views/local_chat/organizations.js、mcs/views/local_chat/staff.js、mcs/views/local_chat/summary.js、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/notifications.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/office_status.js、mcs/views/local_chat/operations.js、mcs/views/local_chat/panels.js、mcs/views/local_chat/resident_session.js、mcs/views/local_chat/schedule.js

#### 訪問時刻だけ保存できたときも薬歴の未保存入力を保護

- 訪問の時刻だけを保存した段階では、送信した時刻だけを保存済みとして扱います。保存中に変更した値は未保存のままです。
- 薬歴の下書きや訂正を開く際に、訪問番号・患者・訪問の版を照合します。一致を確認できない場合は入力を残して再読み込みを案内し、画面を読み直す前に未保存の入力を破棄してよいか確認します。
- 薬歴から訪問時刻を訂正する際に、変更前の実際の時刻も確認できます。
- 根拠: mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/record_forms.js、tests/views/local_chat_dom_checks.js

#### 訪問の実績を消した後に以前の時刻や翌日の印が残る問題を修正

- 実績の入力欄を隠したとき、非表示の時刻の入力エラーで保存が止まらないようにしました。
- 実績を訂正するときの確認画面に変更前の実際の時刻も表示し、変更前の予定日時の重複を解消しました。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/patient_visits.js

#### 訪問ごとの変更履歴で一括操作と個別の実績訂正を区別

- 訪問を更新する共通処理でも訪問番号を検査し、実績や履歴が別の患者に移る変更を拒否します。
- 根拠: mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_history.py

#### 薬歴で入力途中の時刻を保存すると実績が消える問題を修正

- 終了が翌日の訪問でも、入力途中の時刻は空欄として扱いません。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/pharmacy_records.js

#### 日別予定の訪問カードに訪問日の入居先を表示

- 日別予定と日付別の訪問一覧では、閲覧範囲内の患者の訪問だけを表示します。
- 根拠: mcs/homecare/core/homecare_api.py

#### 訪問エピソードと作業項目の台帳の土台（画面はまだありません）

- 1つの訪問（pharmacy.home_visit）には高々1件のエピソードを作れ、患者は入力を信用せず訪問からサーバー側で導出する。患者の食い違いはAPIだけでなくSQLite triggerでも拒否される。
- エピソードの作成は計画中（planned）の訪問だけに限られ、種別が違う・すでに終了済みの訪問・二重作成は固定の error（invalid_visit_kind・visit_not_planned・episode_exists）で拒否される。
- エピソードの履歴（episode_events）は append-only で、UPDATE・DELETE はデータベースが拒否する。業務履歴であり監査の代替ではない。
- 作業項目の create/update/assign は非臨床メタデータの操作だけで、確定・完了・blocked 等の業務状態を代理で変更できない（status・blocked_reason・completed_by・completed_at は入力すると invalid_fields で拒否）。
- 作業項目の種別は entry・packaging・audit・stapling・set・delivery・drug_history・report・plan_review・dispensing_exception・remaining_medication の固定語彙。kind ごとの詳細表や source id は後続の課題で追加される。
- すべての書き込みは版の一致（expected_version）を要し、作成・更新・担当変更は監査に記録される。
- 根拠: #447、#432、#446

#### 訪問履歴の読み込み中に更新があれば再読み込みを案内

- 日付を絞った場合も更新を検出し、変更前後の一覧をつなげて同じ訪問が重複したり、訪問が抜けたりするのを防ぎます。
- 根拠: mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/patient_visits.js

#### 訪問日まで投稿を取得できていない部屋を未取得に数える

- 履歴の下限が未記録のときも、投稿がなかったとは扱いません。閲覧範囲と個別の部屋の判定は従来どおりです。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py、tests/homecare/test_homecare_post_suggestions.py、tests/views/test_patient_channels.py

#### 訪問予定案の再送時に患者・時刻・操作者を照合

- 同じ操作者が同じ予定案を再送した場合は、これまでどおり訪問を重複登録しません。
- 根拠: mcs/homecare/core/homecare_visit_batches.py、tests/homecare/test_homecare_proposals.py

#### 構造化薬歴の編集・確定・訂正で、整数でない版を受け付ける問題を修正

- 版の照合を、同じ API の報告書の確定・提供の記録と同じ共通の照合にそろえました。整数でない版（true・false・小数・文字列・未指定）は version_conflict になります。
- 訪問の版、記録の版、記録の状態の順に照合する順序と、エラーコードは変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_records_reports.py、tests/homecare/test_pharmacy_records_reports.py

#### 施設巡回の実績時刻と、予定に戻す訪問の担当や時刻を確認

- 実施や中止から予定に戻すとき、巡回と予定が合わない場合や巡回が実施済み・中止の場合は、確認画面で巡回から外れることを示し、個別の予定として保存します。
- 不在期間中の一括取り消しを元に戻すときも、巡回と予定が合わない訪問は個別に戻します。実施済みや中止の巡回は、これまでどおり一括復元の対象外です。
- 確認後に巡回から外れるかどうかが変わった場合は、保存を止めます。
- 根拠: mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_visit_batches.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/schedule.js

#### 繰り返し条件の変更時に対象外の予定を残さず、元に戻した日を再び予定にする

- 過去の実績、手で変更した予定、入院や個別の操作で取り消した訪問は変えません。
- 予定の点検では、除外日や取り消した日だけで「訪問予定あり」と判断しません。
- 根拠: mcs/homecare/core/homecare_series.py、mcs/homecare/core/homecare_checks.py、tests/homecare/test_homecare_series.py、tests/homecare/test_homecare_checks.py

#### 繰り返し予定で変更した訪問の種類を次の予定にも反映

- 繰り返し予定の更新には停止と同じ版の確認を使い、整数以外の版は受け付けません。
- 根拠: mcs/homecare/core/homecare_series.py、tests/homecare/test_homecare_series.py

#### 繰り返し予定の確認や変更から別の患者の訪問を除外

- 予定の生成、変更、停止では、繰り返し予定と患者が一致する訪問だけを対象にします。
- 根拠: mcs/homecare/core/homecare_series.py、tests/homecare/test_homecare_series.py

#### 別の患者の繰り返し予定に訪問が紐づくのを防止

- 訪問と繰り返し予定の患者が一致しない場合、登録や更新は入力エラーになります。
- 根拠: mcs/homecare/core/homecare_visits.py、tests/homecare/test_homecare_series.py

#### 繰り返し訪問の担当や時刻を再度変更したときも予定に反映

- 訪問の最新版を同じ系列が自動で更新したかを一括変更の履歴で確かめます。過去の訪問、実施済み、中止済み、個別に変更した訪問は書き換えません。
- 訪問の作成時と今の患者と系列が一致するときは、作成時の日付も生成済みとして扱います。追加候補の表示にも同じ条件を使います。
- 根拠: mcs/homecare/core/homecare_series.py、tests/homecare/test_homecare_series.py

#### 患者シートの「最近の訪問」に実際の時刻を表示

- 実際の開始時刻がない場合は、従来どおり予定時刻だけを表示します。
- 根拠: mcs/views/local_chat/homecare.js

#### 前回の訪問からの変化を実際の開始時刻から表示

- 実際の開始が未入力の場合は従来どおり予定時刻を使い、両方が未入力なら当日の午前0時から表示します。予定や保存済みの訪問記録は変更しません。
- 根拠: mcs/homecare/core/homecare_visits.py、tests/homecare/test_homecare_visit_actual_times.py

#### WebKitを使うブラウザで端末を登録し、台帳の入力を保存できるようにします

- 台帳の更新、添付の保存、出力や承認操作の送り先は、この画面と同じ接続先の所定の処理に限ります。外部サイトへの送信や転送を許可しません。
- 端末登録時の接続元と職員の確認、書き込める範囲、承認条件、通知、既読の扱いに変更はありません。結果が不明な操作は自動で再送しません。
- 端末登録の入力欄は、項目名を押しても選びやすくしました。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/enroll.html、tests/views/local_chat_dom_checks.js、tests/homecare/test_homecare.py、tests/views/test_local_chat.py、tests/ingest/test_no_auto_write_path.py

</details>
