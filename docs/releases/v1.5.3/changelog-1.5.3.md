## [1.5.3] — 2026-12-29

**訪問前の確認から処方入力、報告書の作成までを患者ごとに**

患者情報から、前回の指導以降の変化や未解決の課題を確認し、根拠の投稿や記録に移れます。訪問中は処方と聞き取りを切り替え、帰局後は同じ患者の記録を参照しながら報告書を仕上げられます。

| これまで | v1.5.3 | 確認できること |
| --- | --- | --- |
| 直近の訪問を起点に経過を確認 | 配薬だけの訪問と前回の薬学的指導を区別 | 途中で寄せられた相談 |
| 処方の入力方法ごとに操作が分かれる | 患者の処方欄にQR・手入力・前回Doを集約 | 読み取れなかった欄や前回からの変更点 |
| 報告書の入力と仕上がりを別々に確認 | PCでは左に編集欄、右に入力に合わせて変わる書面を表示 | 確定前の宛先や記載内容 |

> **新規導入・Macでの再導入専用の正式版です**
>
> 台帳の形式が変わるため、自動更新の対象外です。
> - v1.5.2からはMCS単独・Hermes連携ともに[配信元のMacで再導入](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/UPGRADE_AGENT.md#v153-へ更新するとき)します。画面からは予約できません。旧名で公開版を確認できない場合は[取得元を確認](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/UPGRADE_AGENT.md#repository-rename)してください。
> - [在宅台帳の検査](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/UPGRADE_AGENT.md#homecare-153)と、添付を含むバックアップ、空き容量の確認が必要です。移行後の台帳は旧版で開けません。更新前のコピーに戻すと、その後の入力が失われます。
> - 参加メンバーの事業所と職種は、未設定なら更新後に取得を始めます。取得しない場合は[更新前にオフを保存](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/SETUP_QUESTIONNAIRE.md)してください。すでにオフの場合はそのままです。
> - 意味解析で `fact_source=canonical` を使う場合は、[再評価と再承認](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/specs/SEALED_CANDIDATE_EVALUATION.md)が済むまで処理が止まります。
> - 最初の集計で過去35日分の緊急の印を見直します。本人の緊急状態を確認できない旧印は集計から外れます。急ぎの連絡は印の有無にかかわらずMCS本体で確認してください。

更新時には、巻戻しの記録を確認できなければ結果の確定を保留します。取り下げた添付も、古いバックアップが参照し、原本が残っていれば、同じサイズの破損を調べて写し直します。

![スマホのマニュアルの比較。v1.5.2の検索欄の上に、v1.5.3では使い方ダイジェストを読むボタンが加わります](https://github.com/127yuta/machisoi/releases/download/v1.5.3/manual-start.png)

エラーコードが分かるときは、検索欄の下の「エラーコード集」から対処を調べられます。AIに説明を頼むときは、患者情報やログを渡さず、利用中の版と操作、コードだけを伝えてください。

[全変更の説明と更新時の注意](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/releases/v1.5.3/changes-1.5.3.md)

### 新機能

- **訪問前に、引き継ぐことと介入後の経過を確認できます**
  次回処方の見込みを待たずに、直近の確定記録を表示します。処方への反映、患者の実際の使用、状態の再評価を分けて記録でき、申し送りがなくても評価予定日を確認できます。

- **患者ごとに薬学的課題と根拠をたどれます**
  関連する投稿や処方、記録を課題ごとに整理できます。患者を指定した検索で原文を確認しても、その内容が報告書に自動で入ることはありません。

- **同じ患者の処方欄で、入力方法を選んで修正できます**
  QRで読み取れなかったときは手入力に移れます。前回の処方を使うときは処方元と変更箇所を確認してください。薬をまとめて変更した場合は、登録前に取り消せます。

- **入力中の報告書と仕上がりを見比べられます**
  PCでは右側のプレビューに編集内容が反映されます。プレビューを見ただけでは確定も提供もされません。患者や家族の発言を引用するときは、共有範囲と転記する内容を確認してください。

- **導入後も管理者が機能ごとに設定を見直せます**
  「事業所」→「設定」で、訪問予定やタスクの期限は「業務設定」、収集や通知、バックアップの点検は「導入・運用」から探せます。「導入・運用」は、常駐版にログインして事業所全体を閲覧・編集できる管理者だけが使えます。変更の理由を添えて依頼し、保存結果を確認してください。[設定の一覧と使い方](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/SETTINGS.md)に、認証情報や送り先などMacで行う設定もまとめています。

- **患者ごとに連携先の変化を確認できます**
  患者の「関係機関」で、登録内容とMCSの投稿を比べたり、参加者名簿の変化を調べたりできます。名簿で確認できない人も、自動で担当から外れません。担当者と電話番号は別々に確認してください。

- **他職種一覧で、連携先の事業所やスタッフを探せます**
  「事業所」の「他職種一覧」では、追加設定なしでMCSの投稿者を氏名や職種で絞り込めます。参加メンバーの事業所と職種の取得は、新規導入時も更新時も未設定ならオンです。以前にオフを選んだ場合は、更新後もオフのままです。MCSの本人IDを照合できた場合だけ、個人の部屋ごとに前回の試行から24時間以上あけて取得します。この取得では氏名や連絡先を保存せず、担当者の自動登録も行いません。

- **使い方とエラーの対処をマニュアルの先頭から探せます**
  まず「使い方ダイジェスト」で一日の流れを確認できます。「エラーコード集」には、利用者が試せる操作と、AIや管理担当者が原因を調べるときの確認事項、GitHubの参照先をまとめました。

### 改善

- **訪問中の処方と聞き取りを横に切り替えられます**
  スマホでは「到着・受取」「処方」「聞き取り」を画面下で切り替えられます。下書きの保存と記録の確定を分け、通信が途切れて保存結果が分からないときは、再送の前に結果を確認できるようにしました。

- **調剤ボードの一覧を広く使えます**
  工程や配達予定日は「絞り込み」で選びます。閉じても適用中の条件と件数、期限を過ぎた指図を確認できます。

- **導入と更新で必要な機能を一つずつ選べます**
  CodexやClaude Codeと一緒に[質問票](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/SETUP_QUESTIONNAIRE.md)を使えます。回答だけでは設定は変わりません。1台のMacに登録できるのは1テナントで、現在のテナント種別は「薬局」のみです。登録後はテナント種別、事業所、共有MCSアカウントを切り替えられません。

- **医薬品辞書で投稿の薬名を照合できます**
  新規導入では初めから「オン」が選ばれています。利用条件と採用方針を確認し、照合を承認すると、厚生労働省の医薬品マスターをもとに配信元のMacで薬名の候補を探します。「参照のみ」も選べます。処方や服薬記録は変わりません。

- **過去に解析できなかった投稿を順に再確認します**
  抽出や意味解析に失敗した投稿は、再試行できるものから処理します。待機中の投稿が先頭に並んでも、後続の候補を探します。通常の更新で、保存済みの要約や患者の概況をすべて作り直す必要はありません。

- **ローカルAIがモデル名や利用枠を理由に拒否したときの再送を見直しました**
  ローカルAIの応答からモデル名や利用枠が拒否の理由だと判別できた場合、形式を変えたり本文を分割したりして同じ内容を送り直す処理を止めます。長すぎる本文の分割や、対応していない形式の切り替えは続けます。

- **訪問準備で読み込めなかった投稿だけを取り直せます**
  「投稿だけ更新する」を押すか、欄を閉じて開き直してください。残薬を数える前の空欄で「−」を押しても、数量は0になりません。残薬がない場合は0を入力してください。

- **患者情報、調剤、訪問予定で、次の操作に必要な情報をまとめました**
  患者情報では画面幅に合わせて操作ボタンを並べ、連絡先や次の訪問を見やすくしました。広い画面ではMCSのやりとりと連絡・タスクを左右に表示します。調剤の操作欄でも患者名、患者ID、工程、処方ID、指図番号を確認できます。スマホの訪問予定では、時刻の下に訪問先と注意事項を広く表示します。

- **収集が長引いたときも、巡回の操作を集計前に取り込めるようにしました**
  通常の操作が待っていないことや、更新や復元の状態、残り時間を確認してから取り込みます。ロックの待ち時間の上限は変わりません。

- **一覧や通知で同じ記録を繰り返し読む処理を減らしました**
  患者や職員の一覧、訪問履歴、処方の確認、通知先の照合などが対象です。

### 不具合修正

- **Slackで外部共有が判明したときに送信を止めます**
  送信の準備中や再試行を待つ間に外部共有が判明した場合も、送信の直前に止めます。共有を解除した後、カード通知を再開するためにどのサービスを再起動するかを案内します。

- **本人の希望に結び付いた引用を検索結果から除きます**
  共有を撤回した内容が検索結果の抜粋に出る問題を修正しました。検索結果への再掲を防ぐため、撤回前も引用部分を除きます。元の記録は残ります。

- **処方箋のQRコードで確かめられない指示を示します**
  漸減の段階や粉砕の可否が未確定のときは、「差分・確認」で理由を確認し、対象の薬名や用法の欄に戻れます。

- **新しい投稿が続いても、古い投稿の解析を進めます**
  再評価だけが残った要約は未完了のまま、条件が整うまで別の解析に順番を譲ります。患者一覧の再集計が制限時間に達した場合は、残りを次回の収集に回します。収集が続いている間に別の処理が始まっても、実行中と確認した収集を中断扱いにしません。

- **Slackの通知先の種別を送り先ごとに記録します**
  MCS単独で、記録がない通知先や照会に失敗した通知先を自動で再確認します。確認のために通知を再送することはありません。

- **Macの診断で、FileVaultがオフの場合と台帳が1GB以上の場合の注意を見直しました**
  どちらも、それだけでは注意を表示しません。FileVaultの状態が不明な場合や、台帳を読み取れない場合の注意は残ります。

- **更新が完了したか分からないときは、成功の通知を保留します**
  更新ツールと更新先がともにv1.5.3以降の通常更新では、設定と更新履歴を照合してから成功の通知を登録します。過去に失われた更新履歴は復元しません。

- **コピーや一時ファイルの整理先を限定しました**
  設置先の名前に角括弧などの記号が含まれていても、収集台帳のコピーと一時ファイルはその設置先のものだけを整理します。保存期間と世代数は変わりません。

- **本人の緊急の印と、過去の確認履歴を区別します**
  家族についての記述などで本人に緊急の印が付く問題を直しました。投稿を訂正した日も、保存期限を過ぎた緊急以外の確認履歴を保護します。元の件数を確かめられない場合は推測で加算しません。

- **手順の保存中に書いたメモと、画面に収まらなかった通知を確認できます**
  同じタスクを開いている間に保存結果が届いても、入力中の完了メモを残します。同時に届いた通知が4件以上なら、残りの件数と一覧を開くボタンを表示します。

- **巻戻しの結果を確認できないときに誤った通知を防ぎます**
  手動でも予約でも、開始時の記録と復元の保留状態が一致しなければ、結果を確定せず復旧に引き継ぎます。退避した台帳を読み取れない場合も、復旧済みとは扱いません。

- **訪問や患者の範囲を切り替えたときの表示を直しました**
  訪問を選び直したときに残薬の確認欄が消えたり重複したりする問題と、報告書の確認画面が重なる問題を直しました。

### 更新時の注意

- v1.5.2からは、MCS単独でもHermes連携でも、画面で予約せずMacで更新します。別の更新や復旧が保留中なら、結果を確認するまで新たな更新を始めないでください。再導入では前回の除外設定を維持します。手動で起動した処理は更新計画に従って止めてください。
- 在宅台帳のバックアップ検査で異常がある場合は、更新せず管理担当者に知らせてください。共通の表は0085、薬局の表は0081まで移行します。登録元の部屋を特定できない人は履歴に残し、現在の担当者として表示しません。
- 参加メンバーの事業所と職種を取得しないときは、更新前にオフを保存して反映を確認してください。質問票で保留にしても取得は止まりません。コマンドで設定を保存すると、停止中の常駐サービスが起動することがあります。
- MCS単独の標準構成では、設定ファイルの変更を検知すると、収集や通知の常駐処理が再起動します。その間は通知が遅れることがあります。保存後に次の収集や通知で反映を確かめてください。
- 意味解析の判定条件が第4版から第6版に変わります。開発中の第5版を含め、以前の承認は引き継ぎません。`canonical` では再承認が必要です。`shadow` では結果と品質確認を取り直します。`legacy` に再承認は不要です。
- 独立復旧ツールを使う場合は、更新後に本体と復旧ツールの版を確認してください。古い版が残るときは、承認を得て[復旧ツールを再導入](https://github.com/127yuta/machisoi/blob/v1.5.3/docs/guides/UPGRADE_AGENT.md#recovery-tool-153)します。更新時に再導入済みなら繰り返しません。
- カード通知を使う場合、MCS単独では独立ホストを再起動します。LINE WORKSのアダプターは子プロセスとして起動するので、稼働を確認してください。Hermes連携では使用中の各プロファイルのgatewayを再起動し、LINE WORKSを使う場合は接続を点検してアダプターも別に再起動してください。
- 巡回操作を受け付けるすべての処理を更新してから「やり直す」を使ってください。旧版の処理が残ると現在の担当が外れることがあります。更新前に記録した担当は新版の「やり直す」では取り消せません。
- 取り下げた添付は、原本が消えると復元できないことがあります。期限前に `data/backups/` が読めることを確認してください。保管物を手で消したり、空き容量の下限を下げたりせずに空きを確保し、拒否された登録はやり直して結果を確認してください。
- 版を確認できない場合は、導入先の版と更新記録を照合してから復旧してください。保留が続く場合は `data/` の中を変えずに管理担当者へ相談してください。復旧後は端末から再起動してください。常駐のまちそいは登録が有効なら自動で再試行します。
- 旧形式の設定を初めて移行する際は、対象の処理を停止してください。バックアップの設定保存が途中で止まった場合は `config.json` の `backup` 欄と作成済みの policy JSON を確認し、再作成には新しいファイル名を使ってください。
- 料金を確認できず処理が止まった場合は、利用記録を確認し、これまでと同じ承認操作で再開してください。過去の通知の自動再送はありません。

### 技術詳細

<details>
<summary>技術詳細・根拠を表示</summary>

#### 公開前に導入した版への巻戻し

- 戻り先の実行ファイル一式を照合し、提供元設定を読む6ファイルが現在の版とすべて一致する場合に限り、この版を巻戻し先として認めます。設定の移行には使いません。
- 根拠: mcs/ops/update/update_lifecycle_context.py、tests/ops/test_provider_rollback_source_witness.py

#### Slackの共有記録が容量上限に達したときの送信保留

- 記録が読取り上限の65,536バイトを超える場合は上書きせず、前の記録と新しい保留の印を残します。
- 根拠: adapters/slack/channel_kind_store.py、tests/adapters/slack/test_slack_channel_guard.py

#### Slackの外部共有を再確認したときの送信保留

- メモリとファイルに残した保留を別々に照合します。保存済みの共有記録には確認ごとに識別子を付け、以前の記録も引き続き読み取れます。
- 根拠: adapters/slack/channel_kind_store.py、tests/adapters/slack/test_slack_channel_guard.py

#### Slackの照会中に追加された送信保留を維持

- 照会を始める前の共有記録と保留の印を、保存時に照合します。照会前の記録を読めなかった場合や、新しい保留が増えた場合は、該当する送り先の保留を維持します。
- 根拠: adapters/slack/channel_kind.py、adapters/slack/channel_kind_store.py、tests/adapters/slack/test_slack_channel_guard.py

#### 報告書検索の時間制限と引用範囲の扱いを修正

- 検索対象の報告書をまとめて読み、照合と表示は1通ずつ行います。引用の履歴が壊れている場合、その文書の対象欄を除外し、別の文書の検索は続けます。
- 根拠: mcs/homecare/pharmacy/pharmacy_search.py、tests/homecare/test_pharmacy_withdrawn_search.py、tests/homecare/test_pharmacy_visit_report.py

#### 時計のずれや保存失敗でSlackの外部共有の保留が外れる問題を修正

- 通常の保存に失敗したら、送り先ごとに空の保留ファイルを直接作成します。これも保存できない場合、検知した処理は保留をメモリに残します。別の処理は保存先の書き込み権限や空き容量がない間、今回の送信で非共有を確認できなければ送信を保留します。
- 何も保存できないまま検知した処理が終了すると、その結果は引き継げません。別の処理から分からない一時的な保存障害でも同じ制限があります。Slackへの照会だけが失敗し、既知の保留がない場合の送信条件は変わりません。
- 根拠: adapters/slack/channel_kind_store.py、adapters/slack/delivery.py、adapters/slack/standalone.py、tests/adapters/slack/test_slack_channel_guard.py

#### 患者一覧の集計で有効期限の異常を見逃す問題を修正

- 患者一覧の読み取りと再集計の対象選びに、集計元と同じ有効期限の上限を適用します。
- 根拠: mcs/patients/patient_list_stats.py、tests/patients/test_patient_list_stats.py

#### 受領番号で記録したマージの追補

- 以前の受領番号を保持し、記録されたマージ先が実際のコミットかを確認します。承認、タグの有無、マージ履歴の照合は引き続き必要です。
- 根拠: scripts/development/release_readiness.py、tests/release/test_release_readiness.py、docs/development/RELEASE_NOTES.md

#### 訪問報告書で本人の希望の前に追記した文を検索できるように修正

- 保存履歴から引用位置を確認し、採用時の内容と照合できない場合や位置が一つに定まらない場合は、その欄を検索から除外します。
- 根拠: mcs/homecare/pharmacy/pharmacy_search.py

#### Slackの送り先の初回判定を訂正した

- 初めて保存用のロックができた場合だけ、ロックを取得して保留の印と記録を読み直します。
- 根拠: adapters/slack/channel_kind_store.py、mcs/ops/setup/setup_check_warnings.py、tests/adapters/slack/test_slack_channel_guard.py

#### Slackの保留の更新中も送信前と診断の判定をそろえる

- 保存と同じロックを使って保留の印と保存記録を一緒に読みます。通信中はロックを保持しません。
- 根拠: adapters/slack/channel_kind_store.py、mcs/ops/setup/setup_check_warnings.py、tests/adapters/slack/test_slack_channel_guard.py

#### Slackの保留解除中に再検知した共有を保持

- 各処理が引き取った保留の印だけを片付け、新しく届いた保留は次の処理に残します。
- 根拠: adapters/slack/channel_kind_store.py、tests/adapters/slack/test_slack_channel_guard.py

#### 話者を訂正した後も、希望の引用を検索結果から除外

- 訪問ごとに発言の訂正履歴をたどり、連絡記録からの引用や、メモの追記前にプロフィール・計画書に写した内容も照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_search.py、tests/homecare/test_pharmacy_withdrawn_search.py

#### Slackの外部共有を検知した時点で通知を保留

- 診断記録を開く前に、外部共有を確認した通知先に保留の印を付けます。共有状態を再確認できない間は保留を続けます。
- 根拠: adapters/slack/channel_kind_store.py、tests/adapters/slack/test_slack_channel_guard.py、docs/guides/USER_GUIDE.md、docs/guides/INSTALLATION.md

#### 受信箱と日別集計の更新が収集の制限時間を超える問題を修正

- 各処理の開始前と保存前に残り時間を確認します。照合中に制限時間を迎えた場合は、その処理の未確定の変更を取り消します。
- 根拠: mcs/ingest/run_derive.py、tests/ingest/test_derive_followup_deadline.py、tests/ingest/test_health_stalls.py

#### 報告書への自動転記や訂正前の引用も検索結果から除く

- 原文のどの部分を引用したかを照合します。薬局機能が入っていない場合は、訪問種別の変更前までさかのぼって、メモとプロフィール回答を検索できるかを判断します。
- 根拠: mcs/homecare/core/homecare_search.py、mcs/homecare/pharmacy/pharmacy_search.py、tests/homecare/test_pharmacy_withdrawn_search.py

#### Slackの共有状態を保存できないときも送信を保留

- 設定の確認には、保存できた保留の印と共有状態を表示します。どちらも保存できない場合は、実際の保留が表示に反映されないことがあります。受領記録の保存に失敗したカードは、同じ試行の結果がすべて同じ未送信の記録だった場合だけ再開します。
- 根拠: adapters/slack/channel_kind_store.py、adapters/slack/delivery.py、mcs/ops/setup/setup_check_warnings.py、tests/adapters/slack/test_slack_channel_guard.py

#### 新着が続くと古い投稿の抽出が始まらない問題を修正

- 抽出結果を保存したときや保存を待つ結果ができたときから、古い投稿を優先する回までの回数を数えます。意味解析を優先する時間は延ばしません。
- 根拠: mcs/extract/llm/extract_llm_resident.py、tests/semantic/test_semantic_backlog_budget.py、docs/guides/CLOUD_LLM.md

#### 紙の処方箋で確認が必要な指示を表示

- 「差分・確認」から薬名や用法の欄に戻れます。剤を分けたときも、該当する剤に確認内容を示します。原本の指示を自動で確定することはありません。
- 根拠: mcs/views/local_chat/pharmacy_read_focus.js、mcs/views/local_chat/pharmacy_read_review.js、tests/views/local_chat_dom/suites/rx_read_focus.js、docs/guides/manual/prescriptions.md

#### 本人の希望に結び付いた引用を検索結果から除く

- 共有先に検索画面を含めていないため、撤回前も希望に結び付いた引用を検索の対象と件数から外します。薬局機能を含まない構成で過去の引用を確認できない場合は、該当する訪問のメモと患者のプロフィール回答を検索に使いません。
- 根拠: mcs/homecare/core/homecare_search.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_evidence.py、mcs/homecare/pharmacy/pharmacy_search.py、tests/homecare/test_pharmacy_withdrawn_search.py

#### Slackの送信準備中に判明した外部共有を反映

- 確認結果は送り先ごとに記録します。カードは同じ送信の記録から未送信を確認できた場合だけ再開します。送信済みの本文や結果が不明な添付は自動で送り直しません。
- 根拠: adapters/common/worker.py、adapters/common/worker_journal.py、adapters/slack/channel_kind.py、adapters/slack/channel_kind_store.py、adapters/slack/delivery.py、adapters/slack/standalone.py、adapters/slack/wire.py、tests/adapters/slack/test_slack_channel_guard.py

#### 外部共有を解除した後の手順を通知方法ごとに案内

- 運用専用の送り先で送信を保留していると誤解しないよう、患者情報を載せる通知と分けて案内します。送信結果が不明な通知の再送や承認の条件は変わりません。
- 根拠: mcs/notify/notify_recovery_guidance.py、mcs/ops/setup/setup_check_warnings.py、tests/notify/test_notification_delivery_guidance.py、tests/ops/test_setup_check_slack_channels.py、docs/guides/INSTALLATION.md

#### タグ作成前の追加修正を同じ版の履歴に記録

- 前回と今回の承認、マージの履歴、タグがないことを確認します。結果が不明な操作があれば照合が済むまで記録を切り替えません。
- 根拠: scripts/development/release_readiness.py、scripts/development/release_readiness_git.py、tests/release/test_release_readiness.py、docs/development/RELEASE_NOTES.md

#### 並行処理中に終了した収集の原因を記録

- 別の処理が実行中と判定した収集の診断記録は整理せず、次の収集で実行番号と開始時刻を照合して終了原因を記録します。
- 根拠: mcs/ingest/run_check.py、mcs/ingest/run_interrupt.py、tests/ingest/test_run_interrupt.py

#### 実行中の収集を中断として記録する問題を修正

- 実行ごとの診断ファイルで収集が続いているかを確認します。制限時間による打ち切り、更新による停止、実行ロックの喪失、端末の再起動を確認できた場合は、診断ファイルにロックが残っていても中断として記録します。
- 根拠: mcs/core/ledger.py、mcs/ingest/run_interrupt.py、tests/ingest/test_run_interrupt.py

#### 要約の再評価待ちで後続の解析が遅れる問題を修正

- 要約の再評価を省略して完了扱いにすることはありません。処理を再開するときに評価の可否を改めて確認します。
- 根拠: mcs/semantic/semantic_job_audit.py、mcs/semantic/semantic_job_promotion.py、mcs/semantic/semantic_drain_accounting.py

#### 新しい投稿が続くと古い解析が後回しになる問題を修正

- 常駐処理の古い投稿を選ぶ回は、患者ごとの最終活動日時による並べ替えを外します。意味解析では既存の順番でアーカイブ済みの患者にも処理枠を割り当てます。
- 根拠: mcs/extract/llm/extract_llm_selection.py、mcs/extract/llm/extract_llm_resident.py

#### 患者一覧の再集計対象を選ぶ処理に制限時間を適用

- 集計の有効期限や設定を先に調べ、集計が必要な患者だけを最新の投稿日時順に並べます。時間切れの場合は処理を先送りしたことを記録します。
- 根拠: mcs/patients/patient_list_stats.py、mcs/ingest/run_derive.py

#### FileVaultがオフのときと台帳が1GB以上になったときの注意を見直し

- FileVaultの状態の取得に失敗した場合や、スリープと停電後の自動再起動に問題がある場合の注意は残します。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py、mcs/ops/setup/setup_check_warnings.py

#### Slackの通知先の種別が未記録に戻る問題を修正

- 設定済みの送り先だけを照会します。確認のために通知を再送することはありません。外部共有を確認済みの送り先では、照会に失敗しても患者情報の送信を保留します。
- 根拠: adapters/slack/channel_kind_store.py、adapters/slack/channel_kind.py、adapters/slack/delivery.py、adapters/slack/standalone.py、mcs_standalone/config.py、mcs/ops/setup/setup_check_warnings.py

#### 医師との同時訪問を確認する期間を暦月に修正

- 前回の実施日を表示し、同意や主治医の在宅時医学総合管理料の確認は引き続き個別に扱います。算定の可否は判定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_requirements.py、docs/specs/facility-home-care-primary-sources.md

#### 体験版でQRの訂正内容と下書きの種類を取り違えないようにしました

- 処方箋とお薬手帳の両方のQRを読み取れる版だけに見本を表示します。非対応の版でも処方履歴を確認できます。
- 一般公開版の通信量を測るときは、認証付きのプレビューを対象から外します。
- 根拠: scripts/development/careboard_demo/demo.js、scripts/development/careboard_demo/scenarios.py、scripts/development/careboard_demo/site_server.mjs

#### 処方入力で調剤方法と確認が必要な指示を区別

- 一包化の対象や時点が異なる場合は、剤全体の指示にまとめず、該当する薬の行で区別します。
- 処方登録画面の差分索引（#1644）のうち、#1719 に関係する表示を変更しました。
- 根拠: #1644、e6277367c、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_prep.js

#### 麻薬PCAの基礎流量を比較できない理由を表示

- 流量と基礎流量を別々に確認し、記録した単位をそのまま表示します。
- 根拠: mcs/views/local_chat/pharmacy_lines.js

#### 処方の入力中に調剤別や服用・投与時点別に見直す

- 入力、登録・変更の確認、処方履歴、服用期間の確定、調剤ボードで同じ表示処理を使います。対象の薬を特定できない指示や、編集中でまだ反映していない指示には案内を表示します。
- 用量を自動で配分しません。時点や包みの記録がない場合は、同じ包みとみなしません。
- 処方登録画面の差分索引（#1644）のうち、#1718・#1721・#1722・#1731・#1734 に関係する表示を変更しました。
- 根拠: #1644、e6277367c、mcs/views/local_chat/pharmacy_dose_view.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/index.html、mcs/ops/local_chat/local_chat_assets.py

#### 混合する薬の抜けと注射の投与指示の矛盾を確認

- 混合番号を指定した内訳は、明示された希釈液の行を含めて混合する薬の明細と照合します。
- 注射の明細に経路が未記入でも、追加指示の経路を同じ版の用法マスターと照合します。
- 注射、持続注射、麻薬PCAの指示は、種類が違っても同じ剤で期間と時点が重なる場合に投与経路を照合します。PCAの対象を薬の行や剤で指定した場合も、混合比、薬の組み合わせ、表の順番が変わると薬剤師の再確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_directions.py、mcs/homecare/pharmacy/pharmacy_instruction_complex.py、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/views/local_chat/pharmacy_prep.js

#### 体重当たりの流量とPCAの追加上限を調剤前に確認

- 体重の記載がない場合、調剤工程と追加指示の比較結果に同じ確認条件を適用します。指示の転記と過去の記録の閲覧は引き続き可能です。
- 以前の確認記録があっても、体重当たりの基礎流量に体重の記載がない場合や、追加1回量が上限量を超える場合は、入力画面、登録前の確認画面、処方履歴に再確認が必要な理由を表示します。
- 根拠: #1642、mcs/homecare/pharmacy/pharmacy_instruction_complex.py、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_instruction_diff.py、mcs/views/local_chat/pharmacy_lines.js

#### 前回Doと履歴からの複製を処方の監査記録で区別

- 登録方法は従来どおり copy です。写し元の版番号を照合した場合に限り、登録時の監査記録と処方の取得結果に copy_origin を加えます。
- 処方を訂正しても登録時の由来は変わらず、調剤作業は増えません。
- 処方履歴を開くと、表示する処方と比較に使うページ外の前回処方をまとめて取得します。複製した処方の由来は従来どおり登録時の監査記録で照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_do_latest.py、tests/homecare/test_prescription_timeline.py、docs/specs/pharmacy-prescription-entry.md

#### 配布物を添付した直後に応答が途切れても、同じファイルを再送しません

- 対象の版やファイルの内容を確認できない場合は公開作業を止めます。受信した応答の番号が添付成功を示す201以外の場合や、返されたデータに不一致、項目の重複、形式の誤りがある場合も、添付一覧だけで成功とは判定しません。
- 応答の途中で接続が切れても、受信済みの添付番号は一覧と照合します。番号の一部しか届いていない場合や、受信した内容に形式の誤りがあれば、公開を止めます。
- 添付や公開が成功したことを示す応答で、本文の最初の値を受け取る前に接続が切れた場合は、同じ操作中にGitHubで結果を確かめます。
- 根拠: scripts/development/prepare_install_release.py、scripts/development/release_publish_api.py

#### 未解消のシグナルを51件目以降も確認できるように修正

- 初回は従来どおり、部屋ごとに新しい順で最大50件を表示します。統合した部屋では閲覧できる部屋の件数を合計し、読み終えた部屋の投稿を次のページで繰り返しません。
- 「連絡・返答の確認」で統合した部屋の続きを開いたときに、先頭からの件数が誤って表示される問題も修正しました。
- 公開済みの記録を使います。MCSの取得範囲、解析、通知、既読化、承認条件に変更はありません。
- 根拠: mcs/views/patient_brief.py、mcs/views/local_chat_view.py、mcs/views/local_chat/panels.js、mcs/views/local_chat/patient_sheet.js

#### 報告書の点検から同じ訪問の宛先欄を開けるように修正

- 患者、訪問番号と訪問の作成時刻を照合し、該当する確定記録と宛先をそれぞれ1件に絞れる場合だけ移動します。
- 作成欄が表示されているときも、訪問を切り替えて読み込んでいる途中でも、移動前に宛先を照合し直します。事業所や担当者が変わっていたら、入力を残して移動を止めます。
- 下書きを作成できたか分からないときは「作成状況を更新する」を残します。
- 別の訪問の入力が残っているときは切り替えません。複数の宛先が不足していても、点検の回答は承認済みの行ごとに1つです。
- 根拠: mcs/homecare/pharmacy/pharmacy_checklist_rules.py、mcs/views/local_chat/document_review.js、mcs/views/local_chat/pharmacy_documents.js、mcs/views/local_chat/pharmacy_reports.js、tests/homecare/test_pharmacy_checklist_rules.py、tests/views/local_chat_dom/suites/document_review.js

#### 混合指示の仕上がり量と注射の交付量・混注の対象を照合

- 外用薬の配合量を省いても、市販チューブの1本分の量と使用本数が分かれば全量を照合します。チューブの内容量を全量で入力した場合は本数を掛けず、製剤の配合本数と使用本数は別に照合します。配合量とチューブの量を両方入力しても二重に加算しません。同じ単位と基準で、調製量がチューブ全量と合わない場合や1回量がチューブ全量を超える場合は止めます。原薬量と製剤量を同じ量として比べません。
- 「等量」では各製剤の量や指定した比率が等しいかを確かめます。質量比や体積比を指定したときは、配合量がその比率に合うかを確かめます。単位・基準・量の意味が同じものだけを比べ、分かっている分だけで指定量を超えた場合も登録を止めます。
- 1回の包数が総包数を超える指示は登録できません。均等分包では1包の量と包数から全量を求め、1回の包数が分かれば1回量も照合します。不均等な分包では1包の量から全量や1回量を求めません。
- 散剤や液剤の1日量と全量は、服用日数が同じで適用期間や服用時点の限定がない場合に照合します。定時の内服で1日の回数も共通し、均等に分ける場合は、1回量や1回の包数も全量や総包数と照合します。
- 別包の薬は混合量に含めず、すべて別包のときは賦形剤だけで全量を決めません。製剤量が分からない場合も、加える賦形剤だけで仕上がり量を超えていれば登録を止めます。
- 原薬量や力価だけの行も含めて溶解前後の指定を確かめ、溶解前と溶解後の量は合算しません。両方の指定があるときは、溶解後の量に賦形剤がすでに含まれる場合があるため、それぞれが仕上がり量を超えないかを別々に確かめます。別の行で溶解前や溶解後を指定しても、溶解区分を指定していない製剤の量は照合します。服用回数と1回の包数から総包数を確かめられる場合は照合します。
- 散剤・液剤は、対象の薬ごとに製剤量か原薬量・力価が必要です。規格だけの行も数量の不足として扱います。
- 同じ剤を指定した混合は、服用時に混ぜる場合も対象の薬が同じ剤にあるかを確認します。注射の希釈液は、加える量と仕上がりの液量を区別します。採取量が一部しか分からないときも、分かっている分が仕上がりの液量を超えないかを確かめます。
- 調製量と仕上がり量は、単位、量の区分、対象が同じなら互いに照合します。希釈液を追加する場合は、成分欄に入力した希釈液も採取量と合わせて検算します。
- 以前の指示に矛盾や数量の不足があっても、対象と指示を変えずにメモを訂正できます。指示を訂正するまで、調剤では包装以降の工程を止めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_instruction_complex.py、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、tests/homecare/test_pharmacy_mixture_quantities.py

#### 在宅協力薬局の初回文書と緊急時の連絡先文書を別々に確認

- 緊急時の連絡先文書は、共通の交付台帳に有効な記録がなければ計画書の日付を参照します。在宅協力薬局の初回文書の記録は使いません。
- 利用患者一覧、訪問シート、事業所の統計では、協力薬局の制度利用に記録した交付の印か交付日で初回文書の記録を確認します。
- 交付の記録が見つからない場合も、訪問の確定や記録の保存を妨げません。
- 根拠: #1344、mcs/homecare/core/homecare_delivered_documents.py、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/homecare/pharmacy/pharmacy_cooperation.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_statistics.py、mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/statistics.js

#### v1.5.3の体験版を切り替える前に正式版の配布物と検査結果を照合

- 更新の準備時、アップロード前、配信の切り替え前に、変更できない正式版の添付ファイルと、同じタグで実行したCIと新規導入の検査結果を照合します。
- 根拠: scripts/development/careboard_demo/cloudflare/deploy.py、scripts/development/release_install_only.py

#### 端末への保存が制限されていても体験版を起動できるように修正

- 空き容量の推定値だけで保存を諦めたり、保存済みの地図を削除したりしません。
- 開発用の検査では、見本データと地図の再転送をファイルごとに確認します。
- メモリ計測時だけ、端末内で配信するページと地図を展開するWorkerを隔離し、両方の隔離状態と展開開始の通知を確認します。地図の展開中に観測した最大値と表示後の使用量を分け、値を取得できなければ未計測とします。公開版の配信設定は変わりません。
- 根拠: scripts/development/careboard_demo/worker.js、scripts/development/careboard_demo/site_server.mjs、scripts/development/careboard_demo/measure_browser.mjs、scripts/development/careboard_demo/measure_probe.mjs、scripts/development/careboard_demo/measure_results.mjs、scripts/development/careboard_demo/update_check.mjs

#### 体験版で状態監視の設定を読み込めるように修正

- 体験版と本体で自動復旧の既定値を共有し、体験版には常駐サービスを含めません。
- 根拠: mcs/core/runtime/health_policy.py、mcs/ingest/health_recovery.py、mcs/ops/setup/install_monitoring.py

#### 体験版の自動配信で中央に登録した版を照合

- 登録に成功したジョブと同じ試行の記録を確認し、Release ID、タグ、タグの参照先、コミットを照合します。
- 配信計画の作成時、アップロード前、配信先の切り替え前に同じ条件で確認します。
- 根拠: scripts/development/careboard_demo/cloudflare/deploy.py、tests/meta/test_careboard_deploy.py

#### 体験版で見つからないファイルの応答を長期保存しないよう修正

- 長期保存の対象を、内容に応じてURLが決まる配布済みのファイルに限定しました。
- 旧GitHub Pagesの案内と地図・出典・版情報への直リンクを、保存済みの旧配布物と照合する検査を追加しました。旧配布物を確認できない場合は未確認として扱います。
- 根拠: scripts/development/careboard_demo/site_layout.py、scripts/development/careboard_demo/http_check.mjs、scripts/development/careboard_demo/cloudflare/legacy_check.py

#### 投稿の詳細と患者の経過で、選び直したときの読み込みを整理

- 投稿の照合、添付と背景情報、投稿や返信ごとの薬剤、患者の経過から開く原文に共通の読み込み処理を使い、選び直す前の応答が遅れて届いても表示しません。
- 根拠: #1295、mcs/views/local_chat/panels.js、mcs/views/local_chat/app.js、mcs/views/local_chat/chat_patient.js

#### 退院から初回訪問までの未照合と担当未定を退院ごとに集計

- 実際の退院日以降に同じ患者を訪問した薬局の実績を対象とします。予定、中止、配達、オンライン対応は初回訪問に含めません。
- handoff_counts の unchecked は未照合の件数、unassigned は未解決のうち担当が未設定か当時無効だった件数です。薬剤名、職員名、本文は含めません。
- 初回訪問前は現在の記録を使います。訪問後は訪問終了時点の退院記録と薬剤の版、担当の在籍状況を使います。退院記録の現在の版は transition_version、集計に使った版は counted_version で確認できます。
- 処方、退院時の会議、照会、訪問先での現物確認とその対象について、照合時に参照した版が訪問終了時に有効だったかを確認します。訪問後の訂正や担当変更は過去の件数に反映しません。
- 終了と同じ分の変更など、先後が分からない薬剤は unknown に数えます。照会の元の記録、投稿の変更履歴、台帳復旧時の在籍履歴などがなく、当時の状態を確かめられない場合も同様です。未照合と分かる薬剤は、担当だけが不明でも unchecked に含めます。
- 再入院などで対象の訪問を特定できない場合は件数を空欄にして理由を区別します。
- 根拠: #929、mcs/homecare/pharmacy/pharmacy_discharge.py、tests/homecare/test_pharmacy_discharge.py

#### 追加指示から開く処方の版を照合

- 今回の処方と比較元のリンクには、それぞれ追加指示が参照する版を指定します。
- 指定した版と登録画面の候補の版が異なる場合は、処方の詳細を開きません。
- 根拠: mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/search_all.js

#### 古い処方とお薬手帳の照合で、一包化などの指示を別の薬と取り違える問題を修正

- 指示を比較するときだけ、処方の保存番号を明細の表示順に読み替えます。画面に表示しているページの外にある対応も含めます。
- 指示や調製グループの対象行が失われた処方は、履歴の一覧と詳細に照合結果を表示せず、照合の確定を止めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing_api.py、tests/homecare/test_pharmacy_dispensing_ordered_pairs.py

#### 薬の年表で指定日の間や漸増・漸減の段階の間まで塗られる問題を修正

- 年表・日別一覧・詳細・比較表・印刷では原本の段階番号と明記された1回量を保ちます。複数の薬に共通する指示で服用時点が省かれている場合も、薬ごとに分けられない1日量・総量・回数は原本での確認を促します。
- 段階の開始日か終了日だけが分かる場合は、その日付で表示範囲を区切ります。表示期間中に交付され、その薬の段階が期間の後に始まる場合は、交付日の印から開始予定を確認できます。
- 漸増・漸減の暦日数は指示全体の開始日から数えます。途中の段階で数え直さず、同じ薬で別の指示が続く場合も、それぞれの指示の期間を区別します。
- 指定日と毎日の指示がある場合、詳細・比較表・印刷でも毎日分の期間を示します。開始日と日数から求めた終了日も表示します。
- 日数や交互投与の順序から服用日を補いません。別の処方の同じ薬をまとめたり、空白の日を休薬とみなしたりしません。
- 表示には処方の指示を使います。服用実績の記録、薬切れの見込み、残薬の計算、薬剤師が服用期間を確定する条件は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_drug_timeline.py、mcs/views/local_chat/pharmacy_drug_timeline.js、tests/homecare/test_pharmacy_timeline_schedule.py、tests/views/local_chat_dom/suites/rx_drug_timeline.js

#### 処方の記録がない場合と、プロフィールに未着と記録した場合を区別

- 「発行済・未着」は患者ごとの記録です。処方元ごとの受取を判定する根拠には使いません。プロフィールの記録を変更すると人数に反映します。
- 取込で登録した処方からは、現在の取込が止まっているかは分かりません。経過日数や会計の有無で取込停止や未着を判定しません。
- 処方の版や見込み日が変わると、変更前の確認済みの記録は引き継ぎません。従来のお知らせに対する返信待ちの連絡は、同じ患者の同じ処方について確認が続く間は残ります。
- 根拠: #627、mcs/homecare/pharmacy/pharmacy_notices.py、mcs/homecare/core/homecare_notices.py

#### 訪問前や施設の1枚、処方の履歴で追加指示だけの変更も表示

- 処方行の変更点と追加指示の比較結果を分けて表示します。追加指示の本文や確認者の情報をこの案内に載せません。報告書の指示欄は変わりません。
- 同じ薬が複数行にある場合は、日数も含めて対応する行を探します。全行の日数が変わっても、用量や用法で区別できれば追加指示を比較します。用法や用法補足の数字が全角か半角かという違いだけで対応を決めません。補足の原文や順序は変えずに表示します。行を特定できない場合は確認を促します。交互服用の一部や混合の成分に変更と記載漏れがあれば、変更と確認が必要な項目を両方示します。
- 薬の年表では、薬を並べ替えても対象の薬に変更点を表示します。前回にしかない指示は別の薬に結び付けず、処方全体の確認事項とします。変更を確認できた項目と、比べられない項目があれば、どちらも表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/homecare/pharmacy/pharmacy_facility_sheet.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、mcs/homecare/pharmacy/pharmacy_instruction_diff.py、tests/homecare/test_pharmacy_prior_instructions.py、tests/homecare/test_pharmacy_facility_instructions.py

#### 薬局の台帳の件数と施設基準の数字を分けて表示

- 会議の出席と出欠未定、オンライン指導と同じ患者の同日2件目以降を内訳で示します。提供済みの訪問報告書は新旧の様式を通じて1通ずつ数えます。
- 月報では各期間の末日までの12か月の台帳記録を比較します。統計では基準の適用日、出典、初回と届出後の実績期間を区別し、地域連携薬局の新しい回数は施行前に表示しません。
- 更新前から開いている統計画面でも割合の条件と未確認の値を区別します。文書の下書きだけに対応した旧台帳でも、従来の訪問報告書を検索・集計できます。移行後に確定版の表が欠けている場合は、旧様式だけを使った不完全な集計を防ぎます。
- 根拠: mcs/homecare/pharmacy/pharmacy_facility_standards.py、mcs/homecare/pharmacy/pharmacy_statistics.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_visit_report.py、mcs/views/local_chat/pharmacy_interventions.js

#### 処方履歴と調剤で追加指示を表示し、注射の内容量と交付総量を確認できるように修正

- 訂正後はその処方に記録された指示を表示し、未確認の指示や取消し済みの処方はその状態を明記します。入力のない数量は計算して補いません。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_lines.js、tests/views/local_chat_dom/suites/rx_issue_history.js

#### 注射薬の1容器分と交付総量を区別

- 保存前の確認、処方履歴、調剤ボードでは、内容量の欄に記録された全量を1本分と表示せず、「要確認」と示します。
- 交付総量だけを入力する場合は、内容量の各欄を空にしてください。片方の数量からもう片方を自動入力することはありません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_preparation_fields.js

#### Macで導入する正式版と自動更新の公開条件を分けて確認

- GitHub Actions が作成した下書きの本文と配布元を照合します。担当者が添付した画像と検証記録の2点がそろい、内容が一致したら、公開後に変更できない設定で公開します。
- 添付時に返ったIDと内容の照合値を記録します。その後に通信が途切れても、次の添付操作で両方が一致すれば残りのファイルだけを送ります。添付と公開の操作記録を同じ場所に残し、結果が分からない間は書き込みを止めます。体験版とマニュアルの配信結果は別々に確認します。
- マニュアルの自動公開設定が未設置と確認できた場合に限り、承認とアカウントの照合を経て担当者が配信します。明示的に無効にしている場合や設定を確認できない場合は配信を保留します。
- 根拠: scripts/development/prepare_install_release.py、scripts/development/release_publish_api.py、scripts/development/release_readiness.py、scripts/development/release_readiness_github.py、scripts/development/release_readiness_policy.py、scripts/development/release_readiness_publication.py

#### ローカルAIのモデル取得を再開するときの通信を削減

- 取得途中のファイルが別のファイルへのリンクなどの場合は、書き込まずに停止します。
- 照合用のハッシュを明示的に上書きした場合は、従来どおり配布元に容量を問い合わせます。
- 根拠: install.sh、deployment/install/runtime.sh

#### 薬の並びや服用時点が変わったときの追加指示の照合を修正

- 各剤に含まれる行を版ごとに確かめ、対象の全行が一対一で対応する場合に指示を比較します。
- 訪問票と報告書は比較対象の前回処方、調剤ボードは各指図の作業を始めた時点の処方と比べます。薬と指示が一緒に移動しただけなら、指示の変更とは扱いません。
- 訪問報告書の根拠には、原本と一意に対応する明細に補った時点コードを各回の順に含めます。薬局のメモや原本の有効期限だけの訂正では、下書きの作り直しは不要です。
- 指示の記録がない調剤資料でも、履歴の取得後に同じ指示を読み直さないようにしました。
- 根拠: mcs/homecare/pharmacy/pharmacy_instruction_diff.py、mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_visit_report.py

#### 処方の保存前に追加指示も照合できるよう修正

- 追加指示がない場合や、訂正で全件を削除した場合は、従来どおり応答に追加指示の項目を含めません。
- 処方のメモだけを訂正するときは、保存済みの指示を引き継ぎます。薬剤師の確認条件や保存形式は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_instruction_preview.py

#### 処方の登録前確認と履歴で追加指示の一部が抜ける問題を修正

- 1回量・1日量・全量・1調製分・1容器分を区別し、記録された数値と単位を換算せずに表示します。
- PCAの指示や、同じ薬で適用期間と服用時点が重なる注射指示が変わると、薬剤師の再確認を案内します。同じ薬剤師が同じ根拠の版と確認日で確認し直すには、いったん未確認で保存してください。
- 調剤グループが見つからないときも先頭の薬の操作に戻れます。希釈液の加え方や対象の薬が指示と合わない場合は、確認する項目を表示します。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_history.js

#### 処方の確認から、選んだ調剤方法や追加指示を直接開けるように変更

- 指示が7件以上あるときは一覧で選びます。戻るだけでは登録されません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_prep.js

#### メモを訂正してもお薬手帳から登録した処方を照合候補に表示

- お薬手帳の調剤日を交付日に使い、その日が紙の処方箋の交付日より後で使用期限内の場合が対象です。
- 患者や処方元、施設コードの一致を確かめる条件は変わりません。処方内容が変わって照合が失効した場合は候補に出しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 行番号が飛んだ処方でも調剤開始時の指示と比較

- 保存された行番号が飛んでいる場合に、表示順との対応をその時点の監査記録に残します。過去の記録や調剤の進行状況は書き換えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_receipts.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、tests/homecare/test_pharmacy_legacy_portion_codes.py

#### 旧形式の処方で、履歴や写す前の確認に時点コードが出ない問題を修正

- 「この処方から作る」で薬を並べ替えても、元の行に対応する時点コードを引き継ぎます。
- 旧形式の処方で詳細の照合が必要なときは、照合が済んでから写す操作や下書き作成に進めます。
- 「訪問候補」などの別の作業から戻ったときや、操作者が変わった後に処方の内容を開いたり写したりするときは、詳細を読み直します。
- 根拠: mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom/suites/rx_dose_table.js

#### 追加指示の対象が見つからない処方をほかの処方から分けて表示

- 行の対応が分からないまま、別の薬に指示を付け替えたり、さらに古い処方を前回Doに選んだりしません。
- 明細を確認できない処方は、訂正や服用期間の確認、取消の撤回も止めます。閲覧だけでは保存内容は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、mcs/homecare/pharmacy/pharmacy_life_timeline.py、mcs/homecare/pharmacy/pharmacy_prep.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_sources.py、tests/homecare/test_pharmacy_legacy_portion_codes.py

#### 旧形式の処方で、メモの訂正や転記の際に服用時点が変わる問題を修正

- 同じ薬が紙の処方箋に複数回載っている場合は、行の除外で変わる剤番号に頼らず、服用日数や用法、各回の量を照合します。
- 明細や原本を訂正するときの確認手順は変わりません。
- 旧形式の処方で行番号が飛んでいても、訂正時に服用時点と粉砕や一包化の対象を保ちます。年表でも、該当する薬に変更点を表示します。行番号が変わった調剤資料は、従来どおり再照合が必要です。
- 服用スケジュールや混注の成分、希釈液も元の薬に対応させます。追加指示が指す薬の行が見つからないときは、別の薬に割り当てず訂正を止めます。
- 登録時に原本との対応を保存した処方では、これまでどおりその対応を使います。
- 根拠: mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_prep.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_life_timeline.py、tests/homecare/test_pharmacy_legacy_portion_codes.py

#### 追加指示の対象薬が分からない処方に原本確認の案内を表示

- 対象の薬を推測して表示しません。該当する処方は訂正、服用期間の確定、複製、書き写し、調剤指図の作成ができず、取り消した後は元に戻せません。
- 前回Doの候補から対象薬が分からない処方を除いたときは、候補が1件でも処方元を選んでから写します。
- 直近の処方で対象薬が分からないときは、いつもの調剤方法を古い処方から写せないようにしました。直近の処方が履歴の最初のページにない場合も、原本の確認を案内します。
- 該当する指図では入力を含む工程の進行、再開、確認表の出力を止めます。差し戻し、予定変更、取消し、抜薬の条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/pharmacy_defaults.js、tests/views/local_chat_dom/suites/rx_copy_usage.js、tests/views/local_chat_dom/suites/dispensing.js、tests/views/local_chat_dom/suites/rx_defaults.js

#### 新規導入・Mac再導入専用のv1.5.3に合わせて公開マニュアルを更新できるように

- 公式リポジトリで指定されたRelease IDが最新の正式版v1.5.3と一致した場合だけ、公開された導入用の記録を検証します。
- 配備先を既存の利用者マニュアルに限定し、切り替えの直前にも配布物、配備先、公開中の版を照合します。書き込みの結果が不明な場合は再送しません。
- 根拠: .github/workflows/machisoi-manual.yml、scripts/development/manual_site/publish.py、scripts/development/manual_site/install_operator.py

#### 配信停止中にv1.5.3のマニュアルを手動で公開できる問題を修正

- アップロードと切り替えの直前にそれぞれ変数を確認します。off、on、その他の値が設定されている場合や、設定の有無を確認できない場合は処理を止めます。
- 変数の一覧に不正な名前があれば、配信の設定を確かめられないため停止します。配信の準備と公開済みの内容の確認は引き続き実行できます。
- 根拠: scripts/development/manual_site/install_operator.py

#### 前回の処方で対象薬が分からないときも新しい処方を入力

- 古い処方を代わりに選んだり、対象が分からない指示を写したりしません。登録前に比較の相手が変わった場合は、もう一度確認が必要です。
- 同日の別の処方との照合、前回Doの転記元の確認、登録済みの処方を訂正するときの確認は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_missing_target_prep.py、tests/views/local_chat_dom/suites/rx_registration.js

#### 施設の申し送りとチャットで、処方の指示の対象薬が不明なときに原本の確認を案内

- 同じ処方元の直前の処方を読み取れなくても、さらに古い処方に置き換えません。チャットでは読めない行を含む処方も前回との比較から外します。
- 根拠: mcs/homecare/pharmacy/pharmacy_facility_sheet.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/views/local_chat/pharmacy_history.js

#### 追加指示の対象行が欠けた処方を前回Doと調製変更の比較から除外

- 同じ処方元の古い処方を代わりに選ぶことはありません。ほかの処方元の候補や、比較できる処方同士の変更は引き続き確認できます。
- 処方履歴の先頭がすべて取消済みでも、直近の処方を写せるかどうかは、対象薬が分からない処方を候補から外す前に確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_prep.py、tests/homecare/test_pharmacy_missing_target_prep.py

#### 狭い画面で使える処方の入力方法を案内します

- 広い画面で入力を始めた後に端末を回転しても、入力内容や下書きはそのまま表示します。
- 読取設定や処方を登録できる職員の条件は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_history.js

#### 通知先を --set で変えたときも通知経路の世代を更新

- 同じ項目を複数回指定した場合は最後の --set を使います。notify 全体とその中の項目に異なる値を指定した場合は保存前に止めます。保存済みの通知先に戻した場合や、表示や許可リストの並び順だけを変更した場合は世代を増やしません。
- 対象IDを手動で指定すると、Hermes連携でも自動選択がオフになります。notify 全体を指定して世代を省略した場合は保存済みの世代を使います。通知先を変えずに --set notify.route_epoch=null を指定した場合は、世代の設定を削除します。
- 外部AI、ローカルAI、文字認識の設定を専用のオプションと --set の両方で指定しても、保存前に最終的な変更の影響を確認できます。
- plan と apply で通知先が空でない文字列かを確認します。運用通知の送信先は削除できます。患者通知の送信先は必須のため、通知を止める場合は --notify-text off を指定してください。
- 保存済みの世代が不正な場合や上限に達している場合は、plan と apply のどちらでも通知先の変更を止めます。
- 通知の反映が中断した場合は、同じ操作IDと引数で再開できます。実行者、承認理由と設定を台帳で照合し、後から別の設定変更が承認されていれば反映を止めます。まちそいの切替で設定が変わった後は、同じ承認で再開できません。
- 根拠: mcs/ops/settings_cli.py、mcs/ops/settings_ops.py、tests/ops/test_settings_cli.py、tests/ops/test_settings_ops.py

#### 外部AIの未精算分を照合するときの読取り上限を明記

- 照合の上限、送信の条件、費用の上限は変わりません。
- 根拠: mcs/ops/cloud_cli.py

#### 調剤ボードから開く処方の版と、訂正後の照合状態を正しく表示

- 調剤資料履歴を開くと一覧を読み込みます。詳細で再照合が必要と分かった資料には「要再照合」と表示し、当時の照合先と区別します。
- 根拠: mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/pharmacy_flow.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_read_matches.js、mcs/views/local_chat/pharmacy_read_review.js

#### 紙の処方箋の訂正とお薬手帳の再照合を修正

- 照合した時点の紙の指示と現在の指示を比べ、分割回などが変わっている場合は、以前の行の対応を引き継ぎません。
- 同じ手帳をいったん解除して再び関連付けた場合も、訂正前の確認を使って保存できません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_api.py、mcs/homecare/pharmacy/pharmacy_dispensing_sources.py、mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing_lifecycle.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 処方箋とお薬手帳の照合で追加指示の違いを表示

- 不均等用量には空欄を含む時点コードを添えます。登録時の行の対応が保存されている場合は、並べ替えた行の元の位置、追加した行、除外した原本の行も表示します。
- 旧方式の照合値だけが一致する登録済み処方は、交付日が異なる場合も両方の日付を示し、別処方として登録する理由を確認します。
- 根拠: mcs/views/local_chat/pharmacy_read_matches.js、mcs/views/local_chat/pharmacy_read_review.js、mcs/views/local_chat/pharmacy_registration.js

#### 紙の処方箋QRの試験で、2ページの連接と訂正後の値を確認できます

- 印刷用の正解を解析処理から分け、分割調剤の今回量、薬品ごとの変更制限、重複や版の混在を検査します。
- 紙と手帳の試験票を分け、読み取りを止めた後の手入力と再照合の手順を記載しました。
- 根拠: scripts/development/check_pharmacy_qr.py、scripts/development/pharmacy_qr_answers.py、docs/guides/PHARMACY_QR_FIELD_TRIAL.md

#### 紙の処方箋と登録処方の比較で分割回や変更制限の誤判定を修正

- 登録前の確認と保存後の表示で、登録側の版にある指示と実際の処方明細を照合します。対象の薬を特定できない場合や、登録側に紙の記録がない場合は、原指示から補いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py

#### 紙の処方箋で採用・除外した薬と服用時点を登録後も確認できるように修正

- 前回の処方を複写する際は、指定した薬の各回の量と用法を再確認し、対応する服用時点を引き継ぎます。
- 紙とお薬手帳を一緒に登録する際と履歴の両方で、追加指示のどの項目が異なるか、または比べられないかを確認できます。訂正により再確認が必要なときは以前の照合結果を表示しません。
- 旧方式でのみ一致する候補も、別の受付として登録した理由と対象件数を監査履歴に残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_read_matches.py、mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing_api.py

#### 患者や職員を切り替えた後の接続案内と、曜日別の分担の再表示を修正

- 分担の追加や訂正履歴の表示では、ほかの期間も読み込みます。表示後に分担や根拠が変わった場合は、最新の記録を確認できます。
- 前日から続く変更と、期間を短くする前に登録した例外を引き続き表示します。保存時には患者ごとに全期間の版を照合します。
- 根拠: mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_home_observations.js、mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/pharmacy_life.js、mcs/homecare/pharmacy/pharmacy_life.py

#### 持続注射や混注を変更したときにPCAの確認も見直す

- 登録前と保存時に照合します。別の薬や期間の重ならない指示を変更しても、元の確認は維持します。
- 根拠: #1642、mcs/homecare/pharmacy/pharmacy_instructions.py、tests/homecare/test_pharmacy_pca_confirmation.py

#### 同じ薬の別の行にPCAや加工の確認が移る問題を修正

- 薬を並べ替えたときは、紙の処方箋の同じ行を特定できるかを確かめます。薬を削除して別の行に同じ番号が付いても、行番号の一致だけでは以前の確認を引き継ぎません。
- 根拠: mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_pca_transfer.py

#### 不均等な用量の時点コードだけが変わった場合も、前回の処方との差を表示

- 一部のコードが空欄でも、量との対応を保ちます。すべて空欄のときは従来どおり量と単位だけを示します。旧形式の処方では、同じ版の紙の記録と一意に照合できた内訳だけにコードを添えます。
- 処方の履歴で変更が表示上限を超えるときは、追加指示の案内と時点コードの変更を優先し、変更の総件数も示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、tests/homecare/test_pharmacy_portion_compare.py

#### 処方を写す前に各回の用量と時点コードを確認できます

- 一部にコードがなければ、その回に「空欄」と表示します。登録した処方で全回ともコードがなければ、従来どおり量と単位だけを表示します。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_read_review.js

#### 追加指示の数量を補い、処方の変更に合わせて再確認できるように修正

- 画面に表示できない項目を含む指示は、内容が欠けたまま反映されないよう引き続き保護します。
- 前回の処方や調剤記録から引き継いだ指示は、今回の用法や日数などに合わせて確認し直すと、訂正した指示として扱います。
- 根拠: mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_preparation_fields.js、tests/views/local_chat_dom/suites/rx_preparation_routes.js

#### 散剤・液剤の仕上がり量と注射経路の矛盾を保存前に確認

- 別包を除く各薬の製剤量と、加える賦形剤の量を照合します。1日量と全量の比較には、対象の内服薬に共通する服用日数を使います。期間や服用時点を限定した指示、溶解前後の指定、単位の異なる量、原薬量だけの記録では全量を推定しません。
- 以前の指示で一部の薬の量が省略されていても、対象の処方行と指示が変わらなければ、元の記録を維持できます。注射経路の記載がない処方行には経路を自動で補いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_instruction_complex.py、mcs/homecare/pharmacy/pharmacy_instructions.py

#### 薬を入れ替えたときに以前の薬剤師確認が残る問題を修正

- 加工と麻薬の追加投与の指示で、新たな薬剤師確認は保存する操作者本人に限ります。未確認の間は調剤を進められません。
- 薬の並べ替えでは、登録時と今回の処方で対象の薬、分量、投与経路、服用時点などを照合します。新たに指定する由来は従来どおり患者と版を確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_instructions.py

#### 処方の確認画面と編集欄で混合と追加指示の番号を統一

- 解除の確認が必要な組には「元の混合」と元の番号を表示し、今回の混合と区別します。
- 訂正欄を開いても入力内容は変わりません。混合の解除や薬剤師の再確認に必要な操作は従来どおりです。
- 根拠: mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_rx_batches.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/rx_prep.js、tests/views/local_chat_dom/suites/rx_review.js、tests/views/local_chat_dom/suites/rx_batches.js

#### 処方の追加指示を開いても次の履歴と重ならないように修正

- 追加指示を反映できないときは、直す欄に移動します。キーボードで操作するときも、同じ欄で理由を確認できます。
- 根拠: mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/rx_preparation_routes.js

#### 散剤の対象追加と注射の投与経路を指示の反映前に確認

- 入力済みの分数や指示は保持します。前回の処方から複写した場合は、過去に省略された成分も再確認します。
- 既存の注射指示で経路が食い違う場合は、指示を開いたまま経路を訂正できます。
- 根拠: mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_preparation_fields.js、mcs/views/local_chat/pharmacy_infusion_fields.js、tests/views/local_chat_dom/suites/rx_preparation_routes.js

#### 調剤グループを変更したときに以前の薬剤師確認が別の薬に移る問題を修正

- 以前の麻薬持続注射の指示に開始日時、器具、基礎流量、濃度のいずれかがない場合は、当時の記録を残したまま、調剤には薬剤師の再確認が必要と表示します。
- 追加指示を入力している間に処方が変わった場合は、「やめる」で戻り、原本と照合してから指示を開き直す手順を案内します。
- グループ番号が同じでも、グループごとに対象の薬と服用時点を照合します。
- 指示の種類や状態を読み取れないときは、元の指示を残して原本を確認するよう案内します。対象の薬や分量が変わったときとは案内を分けます。
- 処方履歴にも、投与速度が体重あたりの指定なら「/kg」を表示します。加工方法や確認状態も入力時と同じ日本語で表示します。
- 確認画面では、1容器分や1調製分と全量を区別します。配合順、比率の基準、希釈液量、仕上がり量、段階ごとの日数と服用時点も表示します。
- 前回の処方から引き継いだ指示を再確認し、登録後にメモだけを直すときは、元の処方と版を維持します。
- 根拠: #1642、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js、tests/views/local_chat_dom/suites/rx_prep.js

#### 処方を訂正したときや前回の処方を使ったときも、服用時点を元の薬と照合

- 複写した処方に元の処方箋の原本を添付しません。服用時点は、対応する元の行と用法・用量を照合して引き継ぎます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js

#### 処方の登録結果と操作欄が重なる問題を修正

- 案内があるときは、内容に合わせて処方入力欄の高さを調整します。登録や再送の条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.css

#### 体験版のPRプレビューで承認した版と最新の変更を再確認

- Cloudflare Accessの保護を調べる前後に、リポジトリとPR番号、現在の先頭とマージ候補のSHAをGitHubの応答と照合します。
- 承認したSHAが先頭と異なる場合や、マージできるか判定できない場合は停止します。
- 根拠: #1470、.github/workflows/careboard-demo.yml、scripts/development/careboard_demo/cloudflare/preview.py

#### 体験版のPRプレビューで準備と失効候補の照合を手元で試せます

- main からの手動確認で、PR番号、承認した先頭コミット、マージ候補と照合記録を突き合わせます。保護の確認後にもPRを調べ直します。
- 有効期間は既定24時間、最長72時間です。上限は同時に3件、1件25 MiB、合計60 MiBです。
- PRを閉じたときや定期確認では、引き継いだ台帳から期限切れ、終了、コミット変更の候補を調べます。Accessの設定は変更しません。
- 根拠: #1470、scripts/development/careboard_demo/cloudflare/preview.py、.github/workflows/careboard-demo.yml

#### 前回Doの転記前に追加指示の対象を確認

- 用法にも確認が必要な場合は、まず対象の薬を特定できないことを知らせます。
- 対象の薬が分からない処方を除いて候補が1件になったときは、処方元を選んでから写します。読み込み中に別の処方元が増えた場合も、勝手に転記せず選び直すように案内します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom/suites/rx_previous_do.js

#### 前回の処方から追加指示だけが変わったときも、保存前に違いを表示

- 処方プレビューのAPIは、前回の処方を選べて、前回か今回に追加指示がある場合に限り、比較結果と対象行、比較した項目名を返します。前回の指示本文や確認者の情報は比較結果に含めません。
- 剤、調製の組、混合は、それぞれの処方で対象の薬を確かめてから照合します。
- 根拠: #1658、#1643、#1644、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_instruction_diff.py、mcs/homecare/pharmacy/pharmacy_api.py、tests/homecare/test_pharmacy_prior_instructions.py

#### 課題の原文で処方の該当行と変更理由を確認できるように修正

- 関連付けた後に追加した評価は当時の変更理由に含めません。
- 引用元を訂正した場合や理由を撤回した場合は、以前の引用文を表示しません。
- 根拠: #1580、mcs/homecare/pharmacy/pharmacy_problems.py、mcs/views/local_chat/pharmacy_problems.js

#### 公開結果が分からないときに同じ実行から照合を再開

- 公開前の記録と公開結果を中央登録に引き継ぎます。再取得した各添付ファイルを、署名済みの計画とGitHubの証明の両方で照合します。
- 保存記録がない再試行では、それまで一度も公開処理を始めていないことをGitHubの実行履歴で確認できる場合だけ、下書きの作成や公開に進みます。
- 根拠: .github/workflows/release-publish.yml、scripts/development/release_publish.py、scripts/development/release_publish_artifacts.py

#### 正式版の公開後に中断した検証と中央登録を再開できるよう修正

- 下書きの全添付を確認し、署名済みの計画と予約にRelease IDを結び付けてから公開します。公開結果が不明な場合は、そのIDを1回だけ読み直します。公開を拒否された場合は停止します。
- タグ、コミット、公開状態とすべての添付ファイルの名前・ID・サイズ・SHA-256を照合します。注釈付きタグは8段までたどり、循環や参照先の変更を拒否します。
- 正式版と下書きの一覧を10件ずつ取得し、5,000件まで同じタグの重複を調べます。上限を超えた場合は停止します。
- 確認結果に含まれる計画のハッシュ、予約ID、Release ID、確認時刻を中央登録の前に照合し、中央から返された登録記録も照合してから保存します。
- Gitの作業ディレクトリが切り替わっても、作成時と検証時に同じ配布用ファイルを参照します。
- 根拠: scripts/development/release_publish.py、scripts/development/release_publish_api.py、tests/meta/test_release_publish.py

#### 処方箋とお薬手帳の本人確認を分け、調剤資料を選び直せるように修正

- 処方箋を訂正する際も、関連付け済みの手帳を確認できます。調剤に関わる内容が変わる場合は、訂正前の薬の対応を新しい処方に引き継がず、再確認を案内します。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_api.py、mcs/views/local_chat/pharmacy_registration.js

#### 紙の原指示・登録処方・お薬手帳の調剤内容を分けて照合

- 候補だけでは登録できません。薬剤師が対応する行と未対応の理由を選び、再表示した内容を確認すると、処方と調剤資料をまとめて保存します。
- 後から紙を読み取った場合は、患者・処方元・手帳の出所を照合し、紙に明記された期限内に調剤日を交付日として登録した処方も候補に示します。日付の変更や自動の関連付けは行いません。
- 分割調剤の回数は原指示の記載から確認し、手帳内の区切り番号からは推定しません。紙の原指示が変わらない訂正では原指示の版を増やしません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_dispensing_api.py、mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py、mcs/homecare/pharmacy/pharmacy_read_matches.py

#### 処方箋とお薬手帳の違いを確認して一緒に登録

- 未照合の患者は原本で本人を確認します。事務職員による処方の転記と調剤資料の関連付けを区別します。
- 処方履歴では関連する調剤資料ごとに対象の版と違いを表示します。後から届いた紙と同じ処方は、履歴から訂正するよう案内します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_registration.js、mcs/views/local_chat/pharmacy_history.js

#### 処方箋QRの1回量・服用ごとの内訳と調剤の対象を登録前に確認

- 1回量と回数の積、服用ごとの量の合計を分数も含めて正確に照合します。1回量と1日量を同時に変更した場合も、原本の1日量と回数に合わなければ登録を止めます。服用時点や回数を内訳の並びから推測しません。
- 薬を並べ替えたり除外したりした後も、元の明細と照合します。粉砕の可否を確認する条件は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_jahis_rx.py、mcs/homecare/pharmacy/pharmacy_read_context.py、mcs/homecare/pharmacy/pharmacy_read_session.py

#### QR読み取り後の確認で、追加指示とグループの不足を辿れるように変更

- 確認中に削除した指示や、同じ位置に新しく入れた別の指示には、前の指摘を表示しません。
- 根拠: mcs/views/local_chat/pharmacy_read_focus.js、mcs/views/local_chat/pharmacy_prep.js

#### 処方量と薬価単位に換算した量を併記

- 登録する用量に単位変換係数を1回だけ掛けます。分割調剤の今回数量や日数は重ねて掛けません。
- 紙の原指示に換算先の単位がない場合は係数だけを示します。お薬手帳の調剤結果には処方の換算を適用しません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_read_review.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_registration.js

#### v1.5.3 を新規導入・Mac再導入専用の正式版に限定

- タグ CI の成功後に読み取り専用のジョブで対象を確認し、v1.5.3 では中央の受入登録と発行を開始しません。署名済み受入票を使う手動復旧でも同じ版を除外します。
- ほかの版で中央へ渡す発行要求の作成時刻を、契約どおり Unix ミリ秒に修正しました。再試行時の要求 ID は変わりません。
- 根拠: .github/workflows/release-publish.yml、scripts/development/build_request.py、scripts/development/collect_release_acceptance.py

#### GitHubの正式公開に合わせて体験版とマニュアルを更新

- 体験版では、配信中の地図と配備する地図の版をそれぞれ資産一覧と照合します。端末の空き容量が足りないときは、前の版を消さずに、読み込んだデータをそのまま使います。
- タグだけの作成やプレリリースでは配信しません。同じ版を配信済みのマニュアルは再配信しません。
- 体験版では、更新の計画時と配信を切り替える直前に、公開通知のRelease IDと最新の正式版のIDを照合します。GitHubのAPIに公開情報がまだ反映されていない場合も、旧版を再配信しません。
- v1.5.3 の中央登録を省いたという通知だけでは、両サイトとも旧版を再配信しません。体験版を旧リポジトリ名で更新する場合も、現在の配布元で v1.5.3 の公開を確認します。
- 根拠: #1469、#1473、scripts/development/careboard_demo/asset_store.js、.github/workflows/careboard-demo.yml、.github/workflows/machisoi-manual.yml、scripts/development/careboard_demo/cloudflare/deploy.py、scripts/development/release_site_publisher.py、scripts/development/manual_site/publish.py、docs/development/RELEASE_SITES.md

#### 既存処方との照合で、選び直した行の差を確認画面に表示

- 行の対応や理由を選び直すと前の比較結果を消し、すべての行を照合し直してから確認画面を開きます。患者や照合先が変わった場合は、前の確認内容で記録しません。
- 根拠: mcs/views/local_chat/pharmacy_read_matches.js

#### 報告書の下書きで点検前の案内を表示し、緊急訪問の依頼の空欄を両方確認できるように修正

- 依頼の空欄が2つでも、出力時の回答は承認した行ごとに1つです。
- 根拠: mcs/homecare/pharmacy/pharmacy_report_review.py、mcs/homecare/pharmacy/pharmacy_checklist_rules.py、mcs/views/local_chat/document_review.js

#### 処方の対象薬を特定できないときも訪問と報告書で未確認の指示を表示

- 対象を特定できない場合は指示の追加や削除を断定しません。比較元の対象が不明なときは比較元の処方も開けます。
- 一包化などの調製グループで構成薬の行が欠けた場合も、原本の確認を促します。
- 初回の処方で指示の対象薬が分からないときも、訪問画面、日別・月別の報告一覧、報告書の詳細に同じ注意を表示します。
- 比較元のない処方でも、未確認の指示が指す行を表示順に合わせます。
- 根拠: mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_instruction_diff.py、mcs/views/local_chat/pharmacy_dispensing.js、tests/homecare/test_pharmacy_instruction_correspondence.py、tests/homecare/test_pharmacy_work_instructions.py、tests/views/local_chat_dom/suites/dispensing.js

#### 患者の範囲を切り替えられなかったときも、元の処方を開けます

- 範囲の確認中は移動を待ちます。確認が終わった後に改めて押すと、職員、表示範囲、画面と対象の処方を確かめてから開きます。
- 根拠: #1645、mcs/views/local_chat/homecare_registry.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_dispensing.js、tests/views/local_chat_dom/suites/dispensing.js

#### 処方入力の比較で未測定の時間を空欄に

- 推計と明示した時間は中央値やP90の対象から外し、試行の結果と安全上の問題は集計に残します。
- 実機試験と職員の試行を分け、同じ条件で測った職員の正答時間だけを短縮目標と照合します。
- 根拠: scripts/development/compare_rx_entry_ui.mjs、scripts/development/score_rx_entry.py

#### 処方の剤ごとの要入力件数と、文字拡大時のタブの重なりを修正

- 登録前に確認する欄を剤ごとに数えます。交付日など処方全体の欄は、各剤の件数に含めません。
- 「候補にない薬」を選ぶと、コード種別と薬品コードをすぐに要入力に数え、F8で移動できます。
- 処方を訂正するとき、医療機関や同じ薬のコメントを変えても、分量のエラーは消えません。分量を直しても日数が空欄なら、エラー一覧から日数の欄に移動できます。
- 単位や分量を直して換算係数や1回使用量のエラーが解消すると、ほかに空欄が残っていても、直した項目はエラー一覧から消えます。薬の分量と同じ単位で書いた1回使用量が合わない場合は、換算係数だけを変えてもエラーが残ります。
- 登録できる「不明（要確認）」の追加指示は、要確認の表示を残し、要入力には数えません。
- 幅が足りないときは、タブの下で薬剤数と要入力の内訳をまとめて表示し、服用時点の表や原本を開く操作を次の行に移します。
- 処方履歴の「直す」で文字を拡大したときも、「処方内容」などのタブと「服用時点の表」を重ねずに表示します。入力エラーをすべて直して一覧が閉じた後も、同じ配置を保ちます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_read_focus.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/rx_read_focus.js

#### 処方の入力中に、薬ごとの追加指示の変更点を表示

- 数量の変更と比較できない項目が同じ薬にあれば、両方を表示します。処方日を消したり入力を変えたりしたら、古い比較結果を消します。
- 入力した追加指示が確認結果から欠けていたら、登録へ進まず、入力内容を残します。
- 狭い画面で一つの薬の欄が表示領域より高いときは、入力欄と変更理由が収まる範囲で表示位置をそろえます。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/rx_support.js、tests/views/local_chat_dom/suites/rx_prep.js、tests/views/local_chat_dom/suites/rx_marks.js、tests/views/local_chat_dom/suites/rx_review.js、tests/views/local_chat_dom/suites/rx_pagination.js、mcs/views/local_chat/pharmacy_rp_table.js

#### QRから読み取った処方の入力不足と再確認を区別

- 力価区分が読み取り時から空欄のままの場合や、手動で空欄にした場合は「不足」に数えます。
- 薬品の変更で入力済みの力価区分が消えた場合は「再確認」に数えます。
- 入力不足が0件でも、再確認が残っている間は登録できません。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_read_focus.js、tests/views/local_chat_dom/suites/rx_read_focus.js

#### 手入力とQR読み取りを切り替えたときに、選んだ処方だけを表示

- 「手入力に戻る」「訂正に戻る」「下書きに戻る」「QR読み取りに戻る」で、再開する入力を区別します。手入力をたたんだときに、同じ処方に戻るボタンが二つ並ぶ問題を修正しました。
- 入力を中断している間は、カメラが使えなくても、新しい手入力や前回Doへの切り替えを案内しません。中断した入力がない場合は手入力を選べます。前回の処方があれば前回Doも選べます。
- QRで読み取った処方がまだ残っているときは、次に入力する処方を選べます。最後の1件を登録すると「登録した処方を調剤ボードで開く」に移ります。登録を待つ間に「訂正に戻る」や「下書きに戻る」に移った場合は、そのボタンにフォーカスを残します。
- 手入力で登録すると、QR読み取りを中断しているときも、続けて前回Doを使えるときも、登録結果にフォーカスを移します。登録を待つ間に「手入力に戻る」などへ移った場合は、そのボタンにフォーカスを残します。
- 根拠: mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_scan.js、tests/views/local_chat_dom/suites/register_prescriptions.js、tests/views/local_chat_dom/suites/rx_reception.js、tests/views/local_chat_dom/suites/rx_u09_u12.js

#### 処方の数量と単位を入力後も読みやすく

- 狭い画面でも、剤形、用法、日数や回数の並びをTabキーで移る順にそろえました。横向きでは選んだ入力欄の下端まで見える高さを確保します。
- 文字を拡大したときは処方日と入力欄を折り返し、工程タブと薬剤の操作が重ならないようにしました。狭い画面では訂正の案内も欄の下で折り返します。登録する値や確認手順は変わりません。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/pharmacy_lines.js、tests/views/local_chat_dom/suites/rx_usage_flow.js

#### 持続注射の流量を比較できない理由を処方確認と履歴に表示

- 入力した流量、単位、適用日時、出典はそのまま表示します。体重の推定や単位の自動換算は行いません。
- 根拠: mcs/views/local_chat/pharmacy_lines.js、tests/views/local_chat_dom/suites/rx_prep.js

#### 服用開始日が未確定の追加指示で交付日から日数を数える問題を修正

- 保存前の確認、保存後の見込みと補正、薬の年表、残薬の計算、薬の照合で、処方全体・処方グループ・薬ごとの追加指示を同じ条件で参照します。
- 服用日程の追加指示がない通常の処方は、これまでどおり開始日がなければ交付日を代用し、その旨を示します。
- 根拠: #1633、mcs/homecare/pharmacy/pharmacy_expected.py、tests/homecare/test_pharmacy_schedule_period.py

#### 服用スケジュールがある薬のお知らせと訪問時の申し送りを修正

- 服用スケジュールの終了日、最後の指定日、漸増・漸減の最終段階の終了日、服用開始日と暦日数のいずれを使った場合も、薬局のお知らせを取得できます。
- 朝と夕で服用期間が違うときは、それぞれの開始日と終了日を使います。同じ朝の指示が複数の期間に分かれている場合も、期間の合間には朝の予定を表示しません。
- 朝の指示がない日も、夕の分が残る薬は確認できます。朝夕で量が違う薬や夕だけの外用薬は、引き続き確認が必要な薬として表示します。
- 同じ日に朝と夕の頓用指示が確定していても、薬は処方行ごとに1件だけ表示し、その日の使用記録と照合します。
- 頓用の指示に開始日と終了日があれば、両日を含む期間に表示します。未確定の指示に日付がなければ、処方行に記録した期間外に確認を求めません。開始日が分からない薬は、交付日から服用予定を補いません。
- 根拠: #1633、mcs/homecare/pharmacy/pharmacy_notices.py、mcs/homecare/pharmacy/pharmacy_life_timeline.py、tests/homecare/test_pharmacy_schedule_notices.py

#### 服用スケジュールに基づく見込み日と訪問候補の計算外表示を修正

- 同じ薬の朝と夕で計算した終了日と記録上の終了日が重なったときは、指示の順序にかかわらず記録上の終了日を優先します。開始日が不明な期間を年表や残薬の計算に補いません。
- 服用スケジュールが未確定の行や終了日を特定できない行を除いた見込みでは、訪問日を自動で提案しません。薬剤師が補正した日付の扱いは従来どおりです。
- 根拠: #1633、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_visit_candidates.py、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_routes.js、mcs/views/local_chat/pharmacy_drug_timeline.js

#### 朝夕で服用期間が異なる薬の年表・見込み日・残薬の計算を修正

- 年表では服用が続く範囲を最初の開始日から表示し、服用期間が離れている場合は間の日を含めません。各時点の終了日が分かる場合は、最後の終了日の翌日を次回処方の見込みに使います。
- 開始日が「不明」の指示には処方行の開始日を当てはめません。朝夕で早い方の終了日が分かり、別の薬だけで残薬を計算すると薬切れの見込みが遅くなる場合は、その日を表示せず、残薬に基づく補正にも使いません。
- 夕の指示が未確認でも、朝の終了日が分かれば、その日を残薬の計算に反映します。朝夕の服用期間が同じ場合は、従来どおり残薬の計算でその期間を一度だけ数えます。
- 朝の開始日が分からなくても、夕の開始日と日数から期間が分かるときは、その期間を年表で空白と扱いません。計算した終了日は入力した日付と区別します。
- 根拠: #1633、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_matching.py、mcs/homecare/pharmacy/pharmacy_supply_observations.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、tests/homecare/test_pharmacy_schedule_spans.py、tests/homecare/test_pharmacy_schedule_period.py

#### 薬の年表で交付日と服用開始日を区別

- 日付別の一覧では、開始日が不明な薬を服用期間が分かる薬と分け、記録上の終了日を過ぎたら表示しません。
- 残薬から見込みを計算できない理由として、服用スケジュールが未確定の場合と、服用期間を特定できない場合を区別します。
- 根拠: #1633、mcs/views/local_chat/pharmacy_drug_timeline.js、mcs/views/local_chat/pharmacy_previsit.js

#### リリース前の照合で、履歴のIssue番号とPR番号を区別

- 履歴の照合にはGitHubの issueOrPullRequest が返す __typename、number、url を使います。対象リポジトリや番号との不一致、重複、照合資料との矛盾があればリリース判定を止めます。
- 履歴のために調べたIssueを今回の対象一覧に追加したり、今回の変更やレビューの根拠に使ったりしません。
- 根拠: scripts/development/release_readiness_scope.py、scripts/development/release_readiness_git.py、tests/release/test_release_readiness_scope.py

#### 設定の保存後に、常駐処理の稼働状態を確かめる方法を案内

- 通知の接続を更新する場合は、再起動が終わったかどうかをまだ確認していないことも表示します。診断だけで試験通知を送ることはありません。
- 根拠: mcs/ops/settings_cli.py、tests/ops/test_settings_cli.py

#### 設定を保存したときの案内を一度だけ表示します

- 通知の再起動を確認する手順や、保存後の反映に失敗したときの案内は引き続き表示します。
- 根拠: mcs/ops/settings_cli.py

#### スタンプ送信やまとめ配信の設定が画面移動後に反映された場合も利用可否を更新

- 反映を確認した項目だけ未保存の表示を消し、ほかの項目の入力は残します。別の項目を保存しても、確認が済んでいない変更は「保存状態を確認」で引き続き確かめられます。
- 結果の確認中にタブを切り替えても、設定に戻ると拒否された理由と次の操作が分かります。受付後に結果を取得できない間は、同じ項目への再送を防ぎます。
- 配信元の再起動で変更を受け付けられなかった場合は、設定を開き直して選び直せます。利用可否の確認に失敗した場合は「利用可否を確認」で設定を再送せずに確かめられます。
- 変更の結果をキーボードで再確認すると、結果の案内に移動します。確認中に辞書などの別の欄に移った場合は、そちらで操作を続けられます。
- 根拠: mcs/views/local_chat/install_settings.js、mcs/views/local_chat/resident_session.js

#### スタンプとまとめ配信の設定を再確認できるように修正

- 同じ管理者がログインしている間に画面の有効期限が更新されても、配信元が変更を拒否したときは、設定を開き直して選び直せます。
- 利用可否を確認しても、保存結果が分からない別の項目は保留のままです。入力内容を残し、その項目の結果を確認するまで再送を防ぎます。
- 根拠: mcs/views/local_chat/install_settings.js

#### 導入・運用のテナント種別を、初期設定で固定した職種の表示名に統一

- 種別の表示名を設定一覧と一緒に取得し、共通画面に職種固有の名称を持たせないようにしました。
- 根拠: mcs/ops/local_chat/local_chat_install_settings.py、mcs/views/local_chat/install_settings.js、tests/views/test_local_chat_install_settings.py、tests/views/local_chat_dom/suites/facilities.js

#### 同じ薬が複数の処方元から出た場合も、年表にそれぞれの終了日を残します

- 追加指示の開始日が不明なときは、別の欄の開始日で埋めず、服用期間の長さも推定しません。別の処方が先に終わっても、記録された終了日までの期間に重なる空白を年表に描きません。
- 根拠: mcs/homecare/pharmacy/pharmacy_drug_timeline.py

#### 「今日」の詳細から依頼やシグナルの元の投稿を開けるように修正

- 一覧の項目と照合でき、現在の閲覧範囲にある投稿だけを開きます。詳細を表示する権限がないときは、元の行に案内を表示します。
- 記録する前に操作を取り消すと、元の状態を再び表示します。記録の結果が分からないときは、一覧での確認を案内します。
- 狭い画面で文字を拡大しても本文を広く読めるよう、職員名と閲覧範囲を上下に並べ、下部メニューの6項目を1段にまとめました。長い職員名は名前を押すと全文を確認できます。
- 「自分の担当」などに絞ると、「今日の対応」の見出しに範囲外の緊急件数を表示します。集計できないときはその状況を知らせます。狭い画面で文字を拡大すると、緊急件数とMCSの投稿に未取得がある部屋の数を見出しの下にまとめて表示します。
- MCSからの取得範囲、解析、通知、既読化、記録の承認条件に変更はありません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/boot.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/homecare.js

#### 「今日」の一覧でMCSの確認項目と訪問業務の詳細を表示

- 詳細を閉じたときや職員を交代したときは、その詳細から開いた長い見出しの全文も閉じます。
- 患者名や用件を押すと、これまでどおり元の投稿やMCSの部屋、訪問の記録を直接開けます。記録の結果が分からない間は、行から別の画面へ移る前に結果の確認を促します。
- MCSの根拠は「詳細」を押したときだけ保存済みの情報から読み込みます。詳細を見ても既読や対応済みにはなりません。MCSからの取得範囲、解析、通知、承認条件に変更はありません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/pharmacy_visit_tasks.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/boot.js

#### Macでの更新準備にかかる時間を短縮

- 一度に読み込む量は合計2MiB、件数は256件までです。2MiBを超えるファイルは1件ずつ読み込みます。
- 更新の計画時、適用時、適用後にそれぞれファイルを検証します。
- 根拠: mcs/ops/update/update_preflight.py、scripts/mcs_upgrade.py

#### 更新前の質問票で今の設定を維持する機能をまとめて選択

- 既存の設定を確認できた機能だけを候補にします。他職種情報の取得、外部通知の送り先、外部AIや医薬品辞書の利用は引き続き個別に確認します。
- CodexやClaude Codeでも候補は同じです。本人が選んだ項目だけを引き継ぎます。更新や外部送信、費用が発生する処理に必要な確認は変わりません。
- 根拠: mcs/ops/setup/setup_survey.py、tests/ops/test_setup_survey.py、tests/ops/test_survey_entry.py

#### 調剤の追加指示で、薬ごとの量と根拠を確認してから反映

- 指定日、交互投与、漸増・漸減の段階、別包の理由と服用時点を入力できます。処方の行を並べ替えても薬と配合量の対応を保ちます。
- 持続注射の時間単位、濃度、体重あたりの指定と、麻薬の追加投与量・間隔・交付形態を区別して表示します。
- 加工や麻薬の追加投与で確認済みの指示を変更する場合は、薬剤師の確認状態を選び直します。前回の処方から薬剤師の確認や交付時の安全確認を引き継ぎません。
- 根拠: mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_preparation_fields.js、mcs/views/local_chat/pharmacy_schedule_fields.js、mcs/views/local_chat/pharmacy_infusion_fields.js

#### 訪問回数の集計対象を職種ごとの宣言と照合

- 週と月の集計区分、その対象となる訪問の種類を職種モジュールの登録時に確認します。
- 根拠: mcs/homecare/core/homecare_modules.py、tests/homecare/test_homecare_modules.py

#### 患者情報が変わったときは、古い画面から訪問の進みを保存しない

- 薬剤師の訪問で、出発・到着・中断・再開や、往診への同行、処方箋の「受け取りなし」、訪問の実施を記録するときに患者情報の変更を確かめます。「今日の訪問」から出発や到着を記録するときも同じです。
- 患者情報が変わって保存できなかったときは、「保存しています…」の表示を消し、訪問の画面に入力内容を残します。保存の結果を確かめられないときは、未保存と断定しません。
- 根拠: #435、mcs/homecare/pharmacy/pharmacy_visit_run.py、mcs/views/local_chat/pharmacy_flow.js、docs/specs/pharmacy-visit-run.md

#### 追加指示から処方の該当行を開く

- 患者、処方ID、版、行番号が一致する場合に限り、該当行に移動します。訂正後の別の版や、比較元と同じ位置にある今回の薬には移動しません。
- 処方を開いても、薬剤師による確認や調剤の工程は記録されません。
- 根拠: mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/search_all.js

#### 紙の処方箋の訂正と追加指示の確認漏れを防ぐ

- 粉砕を確認した期間や服用時点を明記しても、処方の対象範囲をすべて確認できれば包装へ進めます。確認が一部に限られる場合や、量・単位の対応が分からない場合は止まります。QRの薬名が空欄なら、該当する行の品目を選び、量を照合した後で粉砕指示を確認できます。
- 処方箋QRから対象を確定できた粉砕の指示は未確認として取り込みます。以前に登録した処方も、粉砕する薬や服用時点が確認の範囲から外れていれば、調剤工程を先に進めません。
- 使用期限だけの訂正では再監査を求めません。紙の原指示を持たない処方の変更判定と、記録済みの工程・監査の履歴を維持します。
- 訪問日までに交付された直近の有効な処方から、担当者用の確認事項を表示します。確定済みの報告書や提供記録は書き換えず、確認欄の内容は印刷に加えません。
- 根拠: tests/views/local_chat_dom/suites/rx_read_focus.js、mcs/views/local_chat/pharmacy_prep.js、#1635、#1647、mcs/views/local_chat/pharmacy_editor.js、tests/homecare/test_pharmacy_crush_dispensing.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/views/local_chat/pharmacy_report_outputs.js

#### 自局の調剤記録と旧版で関連付けた紙の処方箋の照合を修正

- 関連付けたときに有効だった紙の原指示と、現在の原指示を照合します。各薬の行が一致することと、処方の版・取消状態を引き続き確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing_lifecycle.py

#### 旧版で着手した調剤指図に不要な再監査を求める問題を修正

- 旧版の調剤指図、残薬利用、疑義照会の反映先は、登録内容に加えて、その時点で有効だった紙の原指示と照合します。当時の指示を確認できない場合、現在の指示で補いません。
- 取消済みの指図を含む履歴で同じ追加指示を参照している場合は、その版をまとめて読み込みます。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_change_impact.py

#### 設定画面を離れた後もスタンプ送信とまとめ配信の利用可否を確認

- 導入・運用の設定を変更した後、開いていた送信者一覧に戻ると最新の状態を表示します。
- 変更依頼を受け付けられなかった場合は再び操作できます。結果が分からない場合は再送せずに確認します。
- 根拠: mcs/views/local_chat/install_settings.js、mcs/views/local_chat/settings.js、mcs/views/local_chat/resident_session.js

#### キーボードで利用可否を確認した後に結果を案内

- 操作位置を戻すために画面をスクロールしたり、設定の変更を依頼し直したりすることはありません。
- 根拠: mcs/views/local_chat/install_settings.js

#### 質問票から初期設定を再開するときに導入方法を再確認

- 再開用のコマンドには実行方法と導入時の選択から作った照合値を付けます。ログインIDやパスワードは使いません。
- 初期設定がすでに済んでいる場合は、変更する項目を mcs update survey で確認するよう案内します。
- 根拠: mcs/ops/setup/setup_survey.py、mcs/ops/setup/setup_config_snapshot.py、mcs/ops/mcs_setup.py

#### 延期した初期設定を保存しても旧版の実行方法を維持

- 保存前に導入時の選択が変わった場合は、設定の書き込みを止めます。
- 新規導入の既定は引き続きMCS単独です。
- 根拠: mcs/ops/mcs_setup.py、mcs/ops/setup/setup_config_snapshot.py、mcs/ops/setup/setup_survey.py

#### まとめ配信とスタンプ送信の設定をメニューにも反映

- 設定が保存されたことと、ログイン中の職員が機能を使えることを別々に確認します。
- 利用可否を確認できない場合は元の送信ボタンを残しません。再確認で設定を再送することはありません。
- 根拠: mcs/views/local_chat/resident_session.js、mcs/views/local_chat/install_settings.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/office_status.js

#### 確認中のスタンプ送信者の変更に、別の画面から戻れるように修正

- 反映に時間がかかる場合も「導入・運用」に戻ると送信の設定を更新します。自分の送信権限を変更したときは設定画面を離れていても確認します。
- 確認中の情報は画面を開いたタブのメモリーだけで扱い、別のログインに引き継ぎません。
- 根拠: mcs/views/local_chat/settings.js、mcs/views/local_chat/install_settings.js

#### 患者情報と月間予定表から対象期間を引き継いで文書を開ける入口を配線

- patient_documents.js の patientDocumentsCard に対象月の切替・全期間復帰・入力中エディタの離脱保護・切替取消時の旧要求無効化を追加しました。
- patient_sheet.js の completeSheet と recipient_output.js の患者向け月間予定表を接続し、対象月（月初〜月末）を保ったまま文書カードへ遷移できるようにしました。
- 患者切替・職員交代・閲覧範囲変更で対象期間が残らないことと、起動のみで書込みが起きないことを DOM 結合テストで検証しました。
- 根拠: mcs/views/local_chat/patient_documents.js、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/recipient_output.js

#### 「システムのお知らせ」で版の更新以外の案内も表示できるように拡張

- local_chat_news.KINDS に policy_change・usage_guide・maintenance・office_notice を追加し、mcs/ops/local_chat/system_notices.json から読み込む経路を追加。
- modules による有効モジュール絞り込み（空なら全職種共通）、published_on/expires_on による掲載期間、active/corrected/retracted の状態、安全な https:// 出典 URL 検証を追加。
- system_news.js で新種別のバッジ・適用日・掲載終了・訂正/取消表示・出典リンクを HTML 非解釈で表示し、既存の版更新お知らせ表示を維持。
- 公開前チェック（#1165）として v1.5.2→v1.5.3 の台帳更新資料・migration 整合を確認し、docs/ 内のアクティブな次版表記の齟齬を v1.5.3 へ整理。
- 根拠: #1313、#1165、mcs/ops/local_chat/local_chat_news.py、mcs/ops/local_chat/system_notices.json、mcs/views/local_chat/system_news.js、tests/ops/test_local_chat_news.py、tests/views/local_chat_dom/suites/operations_ux.js

#### 汎用交付文書台帳・連絡先文書点検・同時/複数名訪問確認・体制基準年間実績の目安を追加

- 訪問前の案内では、初回の訪問で渡す文書が緊急時の連絡先文書だと分かるようにしました。協力薬局の初回文書とは別に確認します。
- 全職種共通の交付文書台帳（delivered_documents）と API（delivered-documents / delivered-documents.redelivery / delivered-document.record / delivered-document.reverse）を追加し、設定変更時に文書の版番号を自動更新して旧版患者のみを渡し直し候補として抽出します。
- 算定の確認・訪問前の1枚・計画書・在宅協力薬局の各画面に、連絡先文書の交付状態と交付記録導線を配線しました。
- 医師との同時訪問（6か月以内の前回有無・同日併算定不可種別・単一建物人数・同意/在総管確認/医師訪問日の出所）および複数名での訪問（同行職員・同日併算定不可種別・単一建物人数・処方医必要性確認と理由・同意）の確認項目と人確認記録（pharmacy_joint_multi_confirmations）を追加しました。
- 適用開始日つきの体制基準表（在宅薬学総合体制加算1・2、地域連携薬局の目安基準）による12か月集計を既存の統計画面および事業所レポートの統計寄与口へ接続しました。未記録項目は0回にせず「台帳に記録がありません」と表示します。
- 根拠: mcs/homecare/core/homecare_delivered_documents.py、mcs/homecare/core/homecare_delivered_routes.py、mcs/homecare/core/migrations/0085_delivered_documents.sql、mcs/homecare/pharmacy/migrations/0081_joint_multi_confirmations.sql、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/homecare/pharmacy/pharmacy_facility_standards.py、mcs/homecare/pharmacy/pharmacy_statistics.py、mcs/views/local_chat/pharmacy_requirements.js、mcs/views/local_chat/pharmacy_plans.js、mcs/views/local_chat/pharmacy_cooperation.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/statistics.js

#### Agent control の定期全件見直しを有効化し、head 特定の実行で不要な API 呼び出しを削減

- agent-control.yml の gate job で schedule の除外を外し、schedule 実行時に空になる default_branch を github.ref / github.ref_name で補うようにした。
- ci/pr_branch_sync.py に --head 引数を追加し、workflow_run・workflow_dispatch 実行時は対象 head の PR だけ古い CI を確認するようにした。
- Reconcile current PR heads に TARGET_HEAD を渡し、workflow_run・workflow_dispatch 実行時は対象 head の PR だけを照合するようにした（pull_request_target と schedule では全件照合を維持）。
- ci/rate_limit.py を追加し、ci/merge_gate.py・ci/pr_branch_sync.py・ci/auto_merge.py で 403/429 rate limit・secondary rate limit・残量しきい値到達時に例外クラッシュせず rate_limit_deferred として安全に見送りログを出力するようにした。
- 根拠: #1358、.github/workflows/agent-control.yml、ci/rate_limit.py、ci/merge_gate.py、ci/pr_branch_sync.py、ci/auto_merge.py、docs/development/AUTOMATION.md

#### 旧様式の訪問報告書も印刷のたびに共有範囲を確認します

- 「印刷する」を押したときも、キーボードで印刷するときも、報告の版、元の訪問記録、宛先を含む書面の内容、閲覧権限と共有範囲を確認します。
- 確認できない場合は印刷画面を閉じます。元の記録と共有範囲を確認し、書面を開き直してください。
- 同じ権限で同じ版の書面を再印刷しても、出力記録は増えません。
- 根拠: mcs/views/local_chat/pharmacy_reports.js、mcs/views/local_chat/homecare.js、tests/views/local_chat_dom/suites/documents.js、tests/homecare/test_pharmacy_record_disclosure.py

#### 報告書を後任に引き継ぐ前に下書きの変更を確認できます

- 引き継ぐ下書きの文書番号と版を画面に表示し、作成時に照合します。番号や版が異なる場合や、古い画面から版を指定せずに引き継ごうとした場合は、同時に選んだほかの宛先も含めて作成を始めません。
- 照合が済んだ後に一方の報告書だけ作成に失敗した場合は、これまでどおり成功した報告書を残し、失敗した分を再試行できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_report_set.py、mcs/views/local_chat/pharmacy_documents.js、tests/homecare/test_pharmacy_visit_report_set.py、tests/homecare/test_pharmacy_report_handoff.py、tests/views/local_chat_dom/suites/documents.js

#### 確認結果を訂正した後、報告書を作り直せます

- 訂正前の版で元の発言を照合し、残っている引用は文ごと自動転記から除きます。訂正前の内容を照合できない欄は引き続き自動で転記しません。
- 確定済みの報告書と提供記録は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/pharmacy_records_reports.py

#### 体験版のCloudflare静的配信構成とHTTP配信検査を補強

- http_check.mjs で application/gzip 資産に Content-Encoding が付いた場合に content_encoding として失敗させる検査を追加。
- cloudflare/local.mjs に静的専用 Worker 設定（動的エントリ・KV/D1/R2・run_worker_first・SPA fallback・preview URL・observability の禁止）を検証する validateWorkerConfig を追加。
- http_check.test.mjs と cloudflare_config.test.mjs に更新後の新規200・Content-Encoding異常・固定版CLI/lockfile整合のNode単体テストを追加。
- 根拠: #1467、scripts/development/careboard_demo/http_check.mjs、scripts/development/careboard_demo/http_check.test.mjs、scripts/development/careboard_demo/cloudflare/local.mjs、scripts/development/careboard_demo/cloudflare_config.test.mjs

#### 体験版のPRプレビューで認証と片付け対象を事前確認

- scripts/development/careboard_demo/cloudflare/preview.py で対象のコミットと認証を確認します。外部のフォークは除外します。管理台帳の件数には上限があります。
- site_layout.py と asset_store.js・worker.js・demo.js にプレビュー専用の Cache-Control: private, no-store、Cache Storage無効化、同一origin資格情報（認証失効・ログインHTMLの拒否を含む）を追加した。
- .github/workflows/careboard-demo.yml の preview と preview-cleanup は事前確認に限ります。PRを閉じたときと定期実行時にも、候補を調べるだけで削除しません。
- 根拠: #1470、.github/workflows/careboard-demo.yml、scripts/development/careboard_demo/cloudflare/preview.py、scripts/development/careboard_demo/cloudflare/deploy.py、scripts/development/careboard_demo/site_layout.py、scripts/development/careboard_demo/asset_store.js

#### 体験版で入院の候補を採用するか判断できます

- 候補を見るだけでは入院期間も訪問予定も変わりません。入院日は空欄から始まり、採用しても訪問予定は変わりません。
- 架空の投稿と見本の解析結果を使います。実際のAIは動かさず、実際のMCSへの接続や外部への送信もありません。
- 根拠: scripts/development/careboard_demo/scenarios.py、scripts/development/local_chat_demo.py、scripts/development/careboard_demo/acceptance.py

#### 体験版で合成QR解析の確認・修正と体験版文書ドラフトの受け渡しを試せます

- 採否や訂正内容を変えると、前の下書きと作成ボタンを隠します。変更した内容をもう一度確認すると、採用した項目だけで下書きを作れます。
- scenarios.py と board_gateway.py・browser.py・worker.js に Worker 専用の合成QR確認・文書ドラフト受け渡し経路（POST api/demo/qr-practice）を実装し、見送り・未確認候補の下流転記と実配送（403 demo_delivery_refused）を拒否するようにした。
- demo.html・demo.js・demo.css・README.md に「合成QR解析と文書ドラフトを試す」導線、体験版透かし表示、未処理範囲の明示、実配送拒否の確認導線を追加した。
- 根拠: scripts/development/careboard_demo/exercise.mjs、#1471、scripts/development/careboard_demo/scenarios.py、scripts/development/careboard_demo/board_gateway.py、scripts/development/careboard_demo/demo.js、scripts/development/careboard_demo/demo.html、scripts/development/careboard_demo/README.md

#### 体験版で訪問の流れをたどり、19項目から試す操作を選べます

- 見本の患者とMCSの部屋の対応が変わると、依頼の案内が止まり、その投稿を使ったタスクや事業所内の連絡を「試し方」から開けなくなります。読み込み中に別の患者を開いても、前の患者の連絡画面には移りません。
- 投稿の補足を閉じても案内は続きます。訪問の行を閉じた場合は、書きかけのメモを保ったまま案内を再開できます。
- 本体の版に合わせて使える項目だけを表示します。道路の地図は開いたときに読み込みます。
- 実際のMCSへの接続、AIの実行、外部への送信はありません。実際の業務画面での既読、通知、承認の条件は変わりません。
- 根拠: scripts/development/careboard_demo/demo.html、scripts/development/careboard_demo/scenarios.py、docs/guides/manual/practice.md

#### 体験版で訪問の案内を中断した後のキーボード操作を修正

- 案内から開いた投稿の詳細に戻り先を指定し、ブラウザーによるフォーカス解除のタイミングの違いに対応しました。
- 根拠: #1472、scripts/development/careboard_demo/demo.js

#### 薬局の初回登録前に定期収集が起動すると設定を進められない問題を修正

- 通常の定期収集とバックグラウンドの取得処理で、初回設定待ちをほかの本人確認エラーと区別して記録します。
- 設定を読み取れない場合や本人IDが不正な場合は、初回設定待ちとして扱いません。登録後は引き続き、同じ端末で別の事業所や共有アカウントに切り替えられません。
- 根拠: mcs/core/tenant_database.py、mcs/ingest/run_check.py、mcs/ingest/session_recovery.py

#### 管理者が設定画面で医薬品辞書の使い方を選べます

- 照合をオンにするときだけ、操作した職員を承認者として記録します。
- 確認後に辞書や同梱の原本、採用方針が変わった場合や日付が変わった場合は、再確認が必要です。
- 根拠: mcs/ops/setup/install_dictionary.py、tests/ops/test_install_dictionary.py

#### まちそいで管理者が導入後の運用設定を変更できます

- 運用設定を開いた後にログインし直したり、別の管理者が先に設定を変更したりした場合は、最新の設定を確認してからやり直してください。
- 変更を受け付ける前に管理者の権限を再確認します。受付後に保存処理が続きます。反映された値は運用設定で確認してください。
- 根拠: mcs/ops/local_chat/local_chat_install_settings.py、mcs/ops/local_chat/local_chat_admin.py、mcs/ops/mcs_local_chat.py

#### 導入後も管理者がまちそいで収集や通知の設定を変更できるように

- 患者ごとのまとめは以前の形式で保存した設定も引き継ぎます。
- 患者ごとに通知カードを使う場合、急ぎでない投稿をまとめる時間と夜間の保留時間を変更できます。まとめをオフにすると保留中の投稿も次の送信処理で送ります。
- 外部AIを使わず、このMacのAIで抽出結果を照合する設定では、承認済みの評価に影響しない場合に監査注記の有無を選べます。
- 外部Jevへの依頼上限は引き下げられます。上限の引き上げや外部送信の対象変更は配信元のMacで確認してください。
- この設定一覧には認証情報や患者のIDを表示しません。
- 変更内容が空の場合や辞書、通知先、文字読取りの設定を確認できない場合などは、入力値を記録せず、原因を区別できるエラーコードを残します。
- 根拠: mcs/ops/setup/install_settings.py、mcs/core/error_codes.py、mcs/ops/setup/install_dictionary.py、mcs/ops/settings_cli.py

#### 朝のまとめ配信に情報を加えても単独の通知を維持

- 送り先がない場合も、すでにオンの朝のまとめ通知はオフにできます。
- 根拠: mcs/ops/setup/install_settings.py

#### 事業所の業務設定と導入後の運用設定を分けました

- 別の項目を開いても作業中の入力を保持します。運用設定の変更は確認した項目だけを受け付け、保存の記録と現在値を照合します。結果が不明な場合は再送せずに確認できます。
- 医薬品辞書は「照合する」「参照のみ」「使わない」から選べます。加工の際は利用条件と加工方針を確認します。照合で処方や服薬記録は変わりません。
- 根拠: mcs/views/local_chat/settings.js、mcs/views/local_chat/install_settings.js、docs/guides/SETTINGS.md

#### 監査ログに別の職種の項目名が出る問題を修正

- 患者の基本情報を変更した履歴では、監査ログとCSVの両方に「医療機関」「受付者」「初回訪問希望日」など、入力画面と同じ項目名を表示します。
- 「状態」「備考」など全職種に共通の項目名は変わりません。保存済みの記録や閲覧できる範囲も変わりません。
- 根拠: mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_profile_fields.py

#### 訪問準備と聞き取り整理の開始前に台帳と承認を再確認

- 準備できる用途がないときは台帳を書き込み用に開きません。処理に使うモデルと送信先、費用の上限に変更はありません。
- 根拠: mcs/homecare/core/homecare_inference_contract.py、mcs/homecare/core/homecare_inference_runs.py、mcs/homecare/core/homecare_store.py、mcs/ingest/run_check.py

#### 薬局のMCSアカウントが未設定なら専用Chromeを開く前に初期設定を案内

- 以前のスタンプ設定にMCSの本人IDを登録した端末でも、そのIDでログイン中のアカウントを照合します。
- 設定が読めない場合や、登録した本人IDに食い違いがある場合も、専用Chromeを開く前に停止します。
- 根拠: mcs/core/mcs_account.py、mcs/ops/setup/browser_setup.py

#### 判定先を自動で選ぶ場合も、承認済みの意味解析を一時停止できるように修正

- 停止中も評価報告と人の承認記録を照合します。別の判定規則に変更した場合は、元の承認を使って再開できません。
- 新たに解析結果を採用する際の承認条件、外部送信の条件、費用の上限は変わりません。
- 根拠: mcs/semantic/semantic_policy.py、mcs/semantic/semantic_candidate.py、tests/semantic/test_fact_source.py

#### MCSに参加するメンバーの事業所と職種を既定で取得

- 本人IDを照合できた場合だけ、個人の部屋ごとに前回の試行から24時間以上あけて取得します。失敗した部屋も同じ間隔をあけます。日次取得で氏名や電話番号は保存しません。
- 事業所を固定していない従来の端末でログインIDだけが設定されている場合は、名簿の取得を保留します。薬剤・検査値の取得は有効にしてあれば継続します。
- 既存の通信枠と閲覧権限を引き続き適用します。オフからオンに戻しても以前の名簿や電話確認は引き継ぎません。
- 根拠: mcs/core/ledger/member_epoch.py、mcs/ingest/project_metadata.py、mcs/ingest/run_check.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/setup/config_edit.py、mcs/ops/setup/setup_config_snapshot.py

#### クラウドLLMの自動設定と既定の費用上限を正しく表示

- 管理者は「LLM稼働状況」で送信先と適用中の上限を確認できます。
- 根拠: mcs/ops/local_chat/local_chat_system.py、mcs/views/local_chat/office_status.js

#### タスクと事業所内の連絡から元の投稿を開くときに患者を照合

- 患者に2つの部屋があるときは、元の投稿がある部屋を含めて照合します。部屋だけに紐付いた連絡は従来どおり開けます。
- 職員や担当範囲が変わると投稿の詳細を閉じます。あとから届いた元の投稿や返信も表示しません。患者の登録、既読、通知の条件は変わりません。
- 通知から投稿を開く途中で職員や表示範囲が変わったときも、照合を止めて元の通知を開き直すよう案内します。
- 根拠: mcs/views/local_chat/collab.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js

#### 横向きのスマホで設定の変更をその場で確認

- 入力を直すときや画面の向きを変えたときも、同じボタンで変更を確認できます。検索中は先頭の候補を見せ、入力を続けられるようにします。
- 根拠: mcs/views/local_chat/settings.js、mcs/views/local_chat/homecare.css

#### 体験版で訪問の会話と要約を見比べられます

- あらかじめ用意した11欄の要約から選んだ内容を、同じタブで読み返せます。訪問記録や文書には反映されず、外部への送信もありません。
- 見本の同意を取り消すと要約は使えません。文字起こしと確認済みの内容は引き続き読めます。初期化や再読み込みをしたり、タブを閉じたりすると確認結果は消えます。
- 根拠: scripts/development/careboard_demo/conversation_practice.py、scripts/development/careboard_demo/demo.js、scripts/development/careboard_demo/exercise.mjs、docs/guides/manual/practice.md

#### 体験版の訪問案内でEscキーを押すと投稿が閉じて「試し方」に戻れます

- スマートフォンとPCの幅を切り替えるときは、見出しの高さを測った後、次の描画で「試し方」を移動します。
- 投稿の詳細が画面を覆っているときは、案内を中断してからEscキーで投稿を閉じた場合も「試し方」に戻れます。
- WebKitで投稿を閉じた直後に、非表示の「閉じる」ボタンにフォーカスが残る場合にも対応しました。
- 根拠: scripts/development/careboard_demo/demo.js、scripts/development/careboard_demo/exercise.mjs

#### 初期設定で1台のMacを1つの薬局専用にする

- 初めてログインIDを登録する対話では、打ち間違いを防ぐため、画面に表示せず2回入力します。init ではオプション名を省略せずに指定してください。
- 初期設定前の接続失敗だけが残る場合も登録できます。台帳が使用中なら少し待ち、処理が終わらない場合は保存を止めます。
- 新しい収集台帳の作成中に中断した場合は、同じ共有アカウントで初期設定を再開してください。事業所を確認できない台帳は開きません。
- 標準のMacでは、利用者別の設定と端末共通の登録を照合します。端末共通の登録には、無作為に発行した識別子だけを保存します。
- 職員の交代、同じアカウントのパスワード変更、連携先の他職種の表示には影響しません。
- 登録後の地域地図の作成と、在宅管理でのクラウド推論に使う台帳の照合を修正しました。送信の承認、対象範囲、費用上限は変わりません。
- 在宅台帳だけを読み取れないときも、取得できた範囲の定期まとめを作成します。
- 根拠: mcs/ops/setup/tenant_enrollment.py、mcs/core/mcs_tenant.py、mcs/core/tenant_record.py、mcs/core/tenant_database.py、mcs/core/ledger.py、mcs/homecare/core/homecare_store.py、mcs/homecare/core/homecare_map_builder.py、mcs/homecare/core/homecare_inference_cloud.py、mcs/notify/notify_homecare.py、mcs/ops/mcs_setup.py、mcs/ops/setup/config_edit.py、mcs/ops/setup/browser_setup.py

#### 初期設定の再開と医薬品辞書の選択を分ける

- 質問票では辞書を選択するだけです。利用条件の確認中に原本の情報が変わったときは、設定を確定せずに再確認を案内します。
- 辞書には厚生労働省の医薬品マスターを加工したことと、利用条件の確認日を記録します。
- 根拠: mcs/ops/setup/setup_survey.py、mcs/ops/setup/setup_wizard.py、mcs/ops/mcs_drug.py

#### 送り先のない朝の通知を送信待ちにせず、朝の配信予定を時刻表に合わせて表示

- 設定の確認と日次サマリーの登録に、同じ送り先の判定を使います。Slackのチャンネルが作成待ちで、カードの送り先もない間は登録しません。
- mcs settings list と mcs setup check は、日本時間の平日・休日と最初の午前の配信時刻を確認します。まとめ配信のほうが日次サマリーより遅い場合は両方の予定を表示します。実際に単独配信を省く条件は変わりません。
- 根拠: mcs/notify/notify_digest.py、mcs/ops/settings_cli.py

#### 報告書の抜粋と計画書の改訂で確認漏れを防止

- 保留した短縮案は、確認して採用するまで書面に反映しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_report_shorten.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/core/homecare_document_review.py

#### 連絡先文書の交付記録に確認時の版番号を保存

- 保存した版番号が無効なときは、3画面とも交付を記録できません。事業所設定で版番号を確認してください。「算定の確認」では前回の交付日と交付時の版を引き続き表示します。版番号が未設定なら従来どおり第1版です。
- 「算定の確認」で開いた連絡先の下書きが表示中の版と違うときや、版が分からないときは交付を記録できません。画面を更新して連絡先を確かめてください。
- 連絡先や注意事項に加え、文書に載せる事業所名を変更したときも版が進みます。
- 版を管理する文書の交付記録には第1版から現在の版までを指定できます。版を管理しない文書の版番号は0です。
- 設定で版番号を直接変更するときは、今より大きな番号だけを指定できます。保存値が壊れている場合も、過去の設定や交付に使った版を超える番号で訂正してください。連絡先文書の上限は100000です。版を進められない場合は、連絡先を含めて今回の変更を保存しません。
- 根拠: mcs/homecare/core/homecare_delivered_documents.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/pharmacy/pharmacy_requirements.py、mcs/homecare/pharmacy/pharmacy_settings.py、mcs/views/local_chat/pharmacy_requirements.js、mcs/views/local_chat/pharmacy_plans.js、mcs/views/local_chat/pharmacy_cooperation.js

#### 通信が戻った後に下書きの破棄をやり直せるように変更

- 連絡の宛先を元に戻すと、切り替えている間に届いた下書きを復元できます。
- 職員の切り替えを確認する間に処方のコピーが開いたら、その入力も確認するまで元の職員のままにします。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/collab_composer.js

#### 施設の編集中に操作者を切り替えるときに未保存の入力を確認

- 入力の破棄を選ぶと、一時保存した内容を破棄できたことを確認してから操作者を切り替え、同じ施設とタブを開き直します。
- 根拠: mcs/views/local_chat/facilities.js、tests/views/local_chat_dom/suites/facilities.js

#### 生活の分担、使用後の評価、次回確認で対象日を確認しやすくしました

- 次回確認では、訪問日より後に始まる支援の適用期間を保存し、申し送りでも確認できます。
- 根拠: mcs/views/local_chat/pharmacy_life.js、mcs/homecare/pharmacy/pharmacy_goals.py、mcs/homecare/pharmacy/pharmacy_reuse.py

#### 訪問記録の画面で薬局業務のメニューを1か所にまとめました

- 「登録内容」で訪問記録と報告書を別々に開くときは、各欄から引き続き薬局業務に移れます。
- 処方の変更や報告書の確認中に「この患者の文書を探す」を押すと、同じ患者の「患者情報」にある「作成した文書」が開きます。
- 根拠: mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_flow.js、tests/views/local_chat_dom/suites/dispensing.js

#### 希望に沿った目標と、聞き取りを使った先を履歴に残せます

- 希望に沿った目標は、根拠にした発言とその版をたどれます。
- 薬を持参した記録や服薬を手伝った記録は、本人が服用した回数に含めません。
- 根拠: mcs/homecare/pharmacy/migrations/0065_wish_goals.sql、mcs/homecare/pharmacy/migrations/0066_hearing_uses.sql、mcs/homecare/pharmacy/migrations/0067_life_events.sql、mcs/homecare/pharmacy/migrations/0068_problem_choices.sql

#### 聞き取りの保存履歴で確定後も欄名を確認できます

- 現在の編集候補から外れた欄にも、保存先の種類に応じた欄名を表示します。
- 根拠: mcs/views/local_chat/pharmacy_reuse.js、mcs/homecare/pharmacy/pharmacy_reuse.py

#### 狭い端末で初期設定のコマンド例が途中で切れる問題を修正

- bashとzshで入力や比較のコマンドが途中で切れないように改行位置を調整し、起動パスを導入手順と同じ ~/.local/bin/mcs にそろえました。
- 根拠: b0a5edad6、mcs/ops/mcs_setup.py、tests/ops/test_setup_japanese.py

#### 初回の共有アカウント確認を待つ間の警報を修正

- 初回の期限は監視が最初に確認した時点から数え、収集記録ができる前の待ち時間も含めます。一度でも収集に成功した後は、本人を確認できなければすぐに警報を出します。
- 取得制限が続く間は動作確認を正常と判定しません。ほかに対処が必要な問題があれば、期限を待たずに修正依頼を作ります。
- 根拠: mcs/ingest/health_watch.py、mcs/ops/setup/postinstall_watch.py、docs/guides/COLLECTION_DIAGNOSTICS.md

#### 導入後の運用設定を目的別に整理

- スタンプの送信を一括で止めたり再開したりできるのは、共有アカウントと操作者が設定済みの場合です。送信できる人や送信時の確認手順は変わりません。
- 候補をまとめる間隔と新着の通知が遅れたと知らせるまでの時間を調整できます。円換算の設定は費用の試算だけに使い、外部AIの送信先や費用上限は変更しません。
- 根拠: mcs/ops/setup/install_settings.py、mcs/ops/local_chat/local_chat_install_settings.py

#### 質問票を使った導入で、再実行時に元の指定を保つよう案内

- 初期設定を保留した導入で、指定を失う引数なしの再導入コマンドは表示しません。
- 根拠: deployment/install/runtime.sh

#### 導入前に前回のソフト選択と実際に使うPythonのSQLiteを確認

- MacでSQLiteの安全条件を満たさないときは、導入を止め、対象のPythonの場所と対処方法を表示します。
- 事前確認と本導入で同じ追加ソフトを対象にします。確認中に記録された選択が変われば、ソフトの準備を始めません。
- 既存のPythonを使い続けるときはその環境を確認します。環境を作り直すときは退避前と作成後に確認し、本体と同じSQLiteの判定を使います。
- 根拠: install.sh、deployment/install/runtime.sh、tests/meta/test_install_sh_standalone.py

#### 薬局でまちそいを使い始めるまでの手順を工程ごとに案内

- 基本ソフトの準備から更新時の復旧までの6段階に沿って、Chrome、Tailscale、追加OCR、ローカルAI、定期収集の準備と省略する項目を案内します。
- 根拠: install.sh、deployment/install/runtime.sh

#### 質問票で選んだ初期設定をMCSへの初回ログインより先に案内

- 新規導入で使う --defer-setup は今回限りの指定で、更新時に再利用する設定に含めません。定期収集の登録を省く --no-services とは別の指定です。
- 根拠: install.sh、deployment/install/runtime.sh、mcs/ops/setup/setup_survey.py、tests/meta/test_install_sh_config.py、tests/ops/test_setup_survey.py

#### ローカル判定への切り替え後に過去の投稿の解析が進まない問題を修正

- Jevのキーがなく、意味解析の動作モードと判定方法を指定していない環境では、更新後にローカル判定へ切り替わります。
- 同じ処理世代の回答を再利用できる場合、その処理をやり直す必要はありません。
- クラウドの利用を手動で一時停止している間は、対象範囲の変更で以前の回答を破棄した投稿も、意味解析の再開を待ちます。
- 対象範囲の変更で以前の回答を破棄した投稿も、手元で解析をやり直せます。同じ投稿と処理について、すべての予約に確定した結果と破棄の記録が1件ずつ対応している場合に限ります。
- 以前の判定方法での要求が失敗し、利用量が届かなかった場合は、待機時間が過ぎてから手元でやり直します。費用は引き続き予約した上限額で集計します。
- 以前の判定方法での要求に結果の記録がない場合や、予約と結果が一致しない場合は保留を続けます。
- 根拠: mcs/core/error_codes.py、mcs/semantic/semantic_transport.py、mcs/llm/cloud_request_guard.py、mcs/llm/cloud_inference.py

#### 旧版で延期した初期設定を質問票から再開できるよう修正

- 省略する項目がない場合も、保存済みの選択として扱います。記録を読み取れない場合や新旧の記録が食い違う場合は、質問票を開く前に設定の確認を案内します。
- 根拠: mcs/ops/setup/setup_survey.py

#### 生活や服薬の支援、薬剤変更の根拠、現地での確認を別々に保存

- 支援者の不在など日付を指定した変更は、別の週の予定に反映しません。
- 訪問先の現物を確認した記録と、家族などから聞いた内容を分けて残します。
- 根拠: mcs/homecare/pharmacy/migrations/0061_life_rules.sql、mcs/homecare/pharmacy/migrations/0062_change_reasons.sql、mcs/homecare/pharmacy/migrations/0063_onsite_checks.sql、mcs/homecare/pharmacy/migrations/0064_hearing_indexes.sql

#### まちそいの送信案内に意味解析の新しい既定値を反映

- Jevのキーがあるか semantic.mode を指定した場合、semantic.judge の既定は引き続き jev です。semantic.mode が off なら意味解析を停止します。
- 在宅台帳の送信にもMCSと同じ施設確認の条件が適用されます。APIキーの登録に加え、台帳の送信設定と用途ごとの有効化・評価の承認が必要です。
- 根拠: mcs/views/cloud_llm_status.py、mcs/ops/local_chat/local_chat_llm.py、mcs/ops/local_chat/local_chat_llm_keys.py、mcs/views/local_chat/llm_keys.js

#### ローカル判定を使うときは意味解析の未処理分もこのMacで処理

- ローカル判定の実行中にJevキーを登録しても、その処理はこのMacで続けます。判定先と動作モードがどちらも未指定なら、次の処理からの判定先はJevです。
- 送信範囲や費用上限などの条件を満たすと、未処理のまま残っている過去の投稿や要約もAnthropicまたはOpenAIに送られることがあります。対話式のAPIキー設定では入力前にこの点を案内します。mcs setup --yes で環境変数からキーを登録するときは、この案内は表示されません。
- 判定先がJevキーの有無で決まる場合は、予算と見積りにその条件を表示します。見積りが0件でも、ローカル判定のため集計を省いたのか、集計して送信対象がなかったのかを区別できます。
- 保存済みの回答を再送せずに復旧できるのは、処理世代が同じで、過去の要求と入力が一致し、回答が参照できる範囲にある場合だけです。施設の確認、送信先、費用上限と承認条件は変わりません。
- 根拠: #851、mcs/llm/cloud_policy.py、mcs/llm/cloud_backlog_pool.py、mcs/llm/cloud_inference.py、mcs/semantic/semantic_transport.py、mcs/ops/diagnostics/cloud_budget_cli.py、mcs/ops/cloud_cli.py、mcs/ops/setup/api_key_setup.py、tests/semantic/test_semantic_cloud.py

#### 意味解析の停止中は未処理分をクラウド費用の見積もりから除外

- budget、plan、estimate で意味解析の送信を妨げる設定を示す semantic_backlog_blockers にも semantic_off を表示します。semantic_backlog_until を null にして送信を止めた場合は、従来どおりこの欄は空です。
- 根拠: mcs/ops/cloud_cli.py、mcs/ops/diagnostics/cloud_budget_cli.py、tests/ops/test_cloud_cli.py、tests/ops/test_cloud_budget_cli.py

#### 状態監視・自動復旧・更新候補の設定を管理者画面に追加

- 動作記録の遅れや文字読み取り用の原本について警告する基準を変えても、収集や監視の実行間隔、添付ファイルの保存期間は変わりません。
- バックアップの設定が有効な場合だけ、前回の検証や復元訓練からどれだけ時間がたつと警告するかを変更できます。保存先や実行時刻は変わりません。
- 自動復旧がオンのときは、指定した期間内に常駐処理の再起動を試す回数を制限します。
- 根拠: mcs/ops/setup/install_monitoring.py、mcs/ops/setup/install_settings.py

#### 朝の通知の設定を端末でも配信条件に合わせて表示

- 明示して保存した値と既定値は区別して表示します。
- 根拠: mcs/ops/settings_cli.py

#### 事業所の設定を業務ごとに分類

- 共通の26項目と薬局の30項目に分類名を付けました。分類名がない職種の設定も従来どおり利用できます。
- 根拠: mcs/homecare/core/homecare_settings.py、mcs/homecare/pharmacy/pharmacy_settings.py

#### 意味解析を停止すると合格済みの患者概要が表示されなくなる問題を修正

- semantic.judge が未指定で semantic.mode が off のときは、停止前に自動で選ばれた判定先の条件でも、患者概要と元資料の合格記録を照合します。semantic.fact_source が shadow の場合も、自動で選ばれたJevの合格記録を確認できます。照合時にJevのAPIキーを調べたり、新たに判定したりすることはありません。
- 根拠: mcs/patients/patient_context_refresh_state.py、tests/patients/test_context_quality_identity.py

#### 調剤ボードの条件を折りたたみ、画面の広さに合わせて患者情報を表示

- 患者を選んで調剤ボードを開くと、絞り込みと一覧の更新を見出しの近くで操作できます。指図から一覧に戻って画面を回転したり文字を大きくしたりしても、選んだ行を見失いにくくなります。
- 患者別の調剤ボードで「絞り込み」を同じ位置で開閉できます。タブレットで一覧をスクロールしても、操作欄が患者名や警告に重なりません。
- 訪問中に保存をやり直すときは、処方と記録のうち開いていたタブに戻ります。横向きの小さな画面でも、注意事項を先に読めるようにしました。
- PCでは「絞り込み」と工程の選択欄、処方登録から報告書までのタブが文字の長さに合う幅になります。画面の幅に余裕があるときは、患者名の右側に「一覧に戻る」を表示します。
- 文字を大きくすると、患者名とタブが横に収まらないときは縦に並びます。MCSチャットで個別の患者の投稿を広げているときは、取得の警告を閉じると、その患者の列の見出しにフォーカスが戻ります。
- スマートフォンなどの下部バーでは「MCSチャット」を「MCS」と表示します。開く画面と読み上げの名前は「MCSチャット」のままです。
- 「絞り込み」をもう一度押すか、欄の中でEscキーを押すと閉じます。開閉だけでは一覧を再取得しません。「一覧を更新」を押すと、選んだ条件のまま最新の指図を取得します。
- 小さな画面を横向きにすると、一部の画面で見出しと更新ボタンを左側に配置します。MCSチャットでは一覧や更新の操作を投稿の近くに置きます。
- 患者や職員の閲覧範囲、処方の保存、調剤の監査、MCSの取得と既読の条件は変わりません。
- 根拠: DESIGN.md、mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/pharmacy_visit_run.js、mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/dispensing.js、tests/views/local_chat_dom/suites/visit_run.js

#### 破棄した下書きが通信の遅れで戻る問題を修正

- 別の画面で下書きが変わったときは、破棄を止めて新しい内容を残します。
- 前の下書きを選ばずに連絡やタスクの追加を取りやめると、前の下書きを残して閉じます。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/collab_composer.js

#### 聞き取りや現物の記録を患者と担当に合わせて表示

- 聞き取りを整理する推論は既定で無効です。用途別の評価と承認が済むまで、設定だけでは有効にできません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/pharmacy/pharmacy_change_reasons.py

#### 訪問準備の指図と照会時の処方の版を正しくたどれるように修正

- 同じ工程に複数の指図がある場合は、指図番号が最も小さいものを開きます。
- 根拠: mcs/homecare/pharmacy/pharmacy_preparation.py、mcs/homecare/pharmacy/pharmacy_change_impact.py、mcs/views/local_chat/pharmacy_change_impact.js

#### 初期設定で使う職種を薬局に固定

- 新しい職種の機能を共通基盤に組み込んでも、既存の端末で使える職種は変わりません。過去の台帳は削除しません。
- 根拠: mcs/core/mcs_config.py、mcs/homecare/homecare_catalog.py、mcs/ops/mcs_local_chat.py

#### 薬局の会議参加の集計から欠席と他職種だけの会議を除外

- 対象は退院前カンファレンスとサービス担当者会議です。薬剤師が複数いても同じ会議は1回とし、出席者が未登録の会議は除きます。
- 会議を記録できない旧台帳では件数と基準との差を表示しません。出欠欄だけがない場合は出欠未定として扱います。
- 月報と印刷プレビューで、狭い画面でも項目名や数値を読みやすくしました。表の幅が足りないときは、列の見出しと値を組にして縦に並べます。印刷用紙の配置は変わりません。
- 月報では、文字を大きくしても開始日と終了日の「日」まで読めるように入力欄の幅を調整しました。
- 月報の「職員別の負荷」では、数値が縦に並ぶ狭い画面でも、職員名が行の見出しであることを読み上げソフトに伝えます。
- 根拠: mcs/homecare/pharmacy/pharmacy_facility_standards.py、mcs/views/local_chat/homecare.css、mcs/views/local_chat/statistics.js

#### 常駐モードで報告書の印刷直前の点検を修正

- 職員番号を受け取った場合は、サインインした職員と一致することを確かめます。
- 共有許可を撤回した書面が含まれるときは、選んだ書面すべての印刷を中止します。
- 根拠: mcs/homecare/core/homecare_document_routes.py

#### お薬手帳や院外処方箋のQRコードを検出しても内容を読み取れない問題を修正

- macOSが返したデータが誤り訂正後の符号語と一致した場合だけ、型番と誤り訂正レベルに応じた長さを照合してから本文を取り出します。未対応のモードや破損を検出したコードは、読めた部分も含めて使いません。
- 確認用の道具では、同じ内容のQRコードが複数あっても、読み取った数だけを照合します。院外処方箋も元のバイト列と照合できます。self-test では合成画像11枚で読み取りと文書の解析を確かめます。
- 根拠: mcs/ops/local_chat/local_chat_qr.py、mcs/ops/local_chat/local_chat_qr_payload.py、scripts/development/check_pharmacy_qr.py

#### MCS単独で手動再導入する際も復旧用Pythonの不一致を確認

- 復旧監視の設定が一致しない場合、導入済みのMCS単独の更新ツールでは --install-arg=--no-recovery を指定しても再導入できません。
- 独立復旧ツールと監視を導入していない環境では、引き続き導入を省略できます。移行先から取り出した更新ツールの手順は変わりません。
- 根拠: mcs/ops/update/update_planning.py、mcs/ops/update/update_execution.py

#### 独立復旧ツールで在宅台帳を戻せない原因を区別して案内

- 提供元設定の形式により独立復旧ツールが巻き戻しを保留する場合も、在宅台帳の確認で見つかった問題をあわせて表示します。
- 在宅台帳を戻す途中で検査に失敗しても、収集・通知を担う常駐処理を再起動しません。まちそいの画面を起動する条件は変わりません。
- 根拠: deployment/recovery/mcs_recover.py、deployment/recovery/mcs_recovery_database.py

#### 退避した在宅台帳を戻す必要があるか判断できないときは独立復旧を保留

- 中断した統合を取り消す前は旧版でも、取り消した後に版を確認できなければ復旧を保留します。台帳の確認で問題が見つかったときは、その内容も案内します。
- 台帳を戻せた場合と、旧版が動いていて台帳を戻す必要がないと確認できた場合は復旧を続けます。まちそいの起動条件は変わりません。
- 根拠: deployment/recovery/mcs_recover.py

#### MCS単独の更新で復旧用Pythonの修復が必要なときの案内を修正

- 復旧監視の設定が一致しない場合は再導入を始めません。移行先から取り出した更新ツールで復旧監視を修復するときの指定は従来どおりです。
- 根拠: mcs/ops/update/update_planning.py、scripts/mcs_upgrade.py

#### 再導入の中断後に更新時だけの指定を保存してしまう復旧案内を修正

- 更新前の導入設定と現在の設定が一致し、更新時だけの追加指定がなければ、従来どおり手動で再導入する手順を表示します。
- 根拠: mcs/ops/update/update_apply.py

#### 管理者がまちそいで緊急の再確認とまとめ配信の時間を調整できるように

- まちそいでは緊急通知は最初の同期時刻から、緊急でない依頼はMCSの投稿時刻（不明なら同期時刻）から数えます。依頼は共通と依頼用の待ち時間がともに過ぎてから再確認します。
- 通知カードでは初回の配送確認時刻が基準です。配送後に判定が付くと、共通の待ち時間が過ぎる前に知らせる場合があります。
- 再確認の通知には、SlackかDiscordのスレッド付きの通知カード、またはLINE WORKSの通知カードが必要です。送り先や操作できる人は変わりません。
- 根拠: mcs/ops/setup/install_reminders.py

#### 報告書の作成と履歴をまとめ、入力中の書面を右側に表示

- 従来の様式と新しい様式の履歴を訪問ごとに表示し、下書きと訂正中の報告書だけに絞れます。
- 別の訪問に切り替えて下書きを作ると、工程と履歴もその訪問に移ります。訪問日や元の記録が変わった場合は、画面を更新してから選び直します。
- 訪問番号と版が同じでも、選んだときと訪問の作成時刻が異なれば下書きを作りません。従来の様式では、確定時や提供の記録時にも訪問を照合します。
- 報告書を閲覧できなくなると、入力欄と書面を閉じます。一括印刷の点検中に閲覧できなくなった場合は、その日の一覧と開いている印刷用の書面も閉じます。
- 複数の宛先の確定や提供記録の途中で接続情報が変わると、そこで処理を止めます。完了した分は一覧に反映し、残りの宛先に入力した提供方法や日付を残します。通信が途切れた場合も、提供記録の入力を残して一覧を更新できます。
- 訪問が未実施のため新しい報告書を作れない場合も、確定済みの報告書には引き続き提供を記録できます。
- 画面の幅が変わっても、入力していた宛先欄や書面の続きを確認できます。従来の様式でも、作成前に報告書に載る内容だけを確認できます。
- 複数の宛先を選んだ場合は、作成する宛先を変えずに、書面で確認する相手を切り替えられます。
- 作成前の書面は下書きを作成できる職員だけが確認できます。入力のたびに書面を取り直したり、プレビューを開いて保存、確定、印刷、送信を行ったりすることはありません。
- 根拠: mcs/views/local_chat/pharmacy_reports.js、mcs/views/local_chat/document_paper.js、mcs/views/local_chat/document_delivery.js、mcs/views/local_chat/pharmacy_report_outputs.js、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_visit_report_set.py、mcs/homecare/pharmacy/pharmacy_report_status.py、mcs/homecare/core/homecare_documents.py、mcs/ops/local_chat/local_chat_homecare.py、docs/guides/manual/reports.md

#### GitHubの取得元を machisoi に変更

- 日次の確認、更新予約の照合、Macからの更新で、公式の旧名だけを読み替えます。Gitに保存した取得元は書き換えません。
- 旧URLの認証情報は引き継ぎません。読み替えたURLがGitの設定でさらに変わる場合は、その取得先に接続しません。取得時の転送も拒否します。正式公開とタグの照合、更新の承認条件は従来どおりです。
- 旧名を読み替える場合を除き、ユーザー名や認証情報、クエリ、フラグメントを含むHTTP(S)の取得元からはタグを取得しません。取得元を確認できなければ、予約済みの更新は保留し、期限付きの一回限りの承認は終了します。
- 根拠: mcs/ops/update/update_discovery.py、scripts/mcs_upgrade.py、scripts/install_local.py、mcs/ops/setup/postinstall_watch.py、docs/guides/UPGRADE_AGENT.md

#### 依頼を再通知しても待ち時間と48時間の期限を延ばさないように修正

- 期限内に元の通知が見つからない職員には再通知しません。過去の再通知は引き続き上限の判定に使います。
- 根拠: mcs/homecare/core/homecare_notifications.py

#### 巻戻し後の再導入で以前の設定を引き継げるか確認

- 復旧ツールの版が異なり巻戻しを開始できないときは、担当者に導入設定の照合と復旧ツールの更新を依頼するよう案内します。
- 根拠: mcs/ops/update/update_apply.py、mcs/ops/update/update_preflight.py、mcs/ops/update/update_restore.py、mcs/ops/update/update_lifecycle_context.py

#### 患者ごとに聞き取りと生活の記録を参照できる画面を追加

- 処方変更の影響や介入の振り返りには、担当と閲覧範囲に応じた記録を表示します。
- 根拠: mcs/views/local_chat/index.html、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/contact_topics.js、mcs/ops/local_chat/local_chat_assets.py

#### 処方元と服用間隔を含めて登録済みの処方を照合

- 診療科が不明な場合は、統合した施設の名前や、同じ原本から確認できる施設コードでも候補を探します。
- 調剤日しか分からないときは、その日の候補すべてを比べてから表示する5件を選びます。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_matches.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_sources.py

#### 読み取った処方に近い登録済みの処方や調剤資料を見つけられます

- 同じ交付日と処方元の記録は、薬がすべて変わっていても確認対象にします。調剤日だけが分かるときは、同じ処方元の過去の処方や同日の調剤資料を参考にできます。
- 薬・用法・日数はそれぞれ照合し、比べられない項目を明示します。候補を見るだけでは処方や調剤資料を登録・変更せず、自動で紐付けません。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_matches.py、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_read_session.py、tests/homecare/test_pharmacy_read_matches.py、tests/homecare/test_pharmacy_read_register.py、#1609

#### 薬の多い処方でも登録前の確認画面を開きやすくしました

- 画面の大きさが変わらないときは、同じ内容でページを作り直しません。表示しきれない長い指示は、全文を読めるようにします。登録内容や確認の手順は変わりません。
- 根拠: mcs/views/local_chat/ui_kit.js、tests/views/local_chat_dom/suites/rx_confirmation_pages.js、#1654、#1657

#### 処方と調剤資料の明細を照合する仕組み

- 片側に記載がない薬や、単位が異なり換算できない量は、差がない場合と区別します。
- 調剤日数が短くても、残薬を使ったとは判断しません。
- 手帳の用法補足や薬の規格を正確に比べられない場合は、一致と表示しません。用法の正式名称は候補を探す手掛かりに限り、薬の対応付けは確定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_dispensing_sources.py、mcs/homecare/pharmacy/pharmacy_read_context.py、tests/homecare/test_pharmacy_read_supplement_match.py

#### 処方を訂正・取消したときに調剤資料との対応を再確認

- 処方との対応を外す操作と、資料の取消・復元を区別し、変更した職員と理由を履歴に残します。
- 処方と調剤資料が同じ原本を使う場合、どちらか一方を取り消しても、もう一方が有効な間は同じ原本を再登録できません。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_lifecycle.py、mcs/homecare/pharmacy/pharmacy_dispensing_sources.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_read_sources.py、tests/homecare/test_pharmacy_dispensing_lifecycle.py

#### 自局の調剤資料を処方と分けて保管する準備

- 薬局の移行0077で調剤資料、明細、関連の履歴、行の対応を保存する4表を追加し、バックアップで件数を照合します。
- 処方を訂正しても照合当時の版番号と行の対応は変わりません。読み取りを無効にしても、保存済みの履歴は閲覧範囲内で参照できます。読み取りの設定、承認の条件、通知先は変更しません。
- 根拠: mcs/homecare/pharmacy/migrations/0077_dispensing_sources.sql、mcs/homecare/pharmacy/pharmacy_dispensing_sources.py、mcs/homecare/pharmacy/pharmacy_tables.py、tests/homecare/test_pharmacy_dispensing_sources.py、tests/ops/test_mcs_backup_homecare.py

#### 処方入力は右隣のタブへ。薬が多いときは画面に収まる分ずつ表示

- 上部には患者名やアレルギーを残し、前回の処方を使う操作は処方内容の近くにまとめました。
- 薬の選択肢は規格が分かるように表示します。文字を変換している間は薬を決めず、薬品のコードを直接入力した場合も、規格と用量の確認を求めます。
- 確認画面でも処方が長いときはページを送って読めます。長い指示を開いたときなどは欄内をスクロールして全文を確認できます。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js

#### お薬手帳の調剤日と処方箋の交付日を分けました

- 処方箋のコードに交付日があるときは、その日付を表示します。
- 同じ日を手入力した場合と、調剤日を使う操作をした場合を区別して保存します。訂正前の調剤日と、訂正した交付日の決め方を確認してから保存できます。
- 交付日を変えると、変更前の重複のお知らせを消します。ほかの下書きに移っても、戻ると入力に合わせて比較を再開できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_sources.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_read_register.py、mcs/views/local_chat/pharmacy_read_review.js、tests/views/local_chat_dom/suites/rx_read_review.js、#1608

#### キーボードで同じ剤に薬を追加するときの操作が変わります

- 日本語の変換を確定するときや Enter を押し続けたときに、別の候補を選んだり行を余分に追加したりしないようにしました。登録前の確認は引き続き必要です。
- 日本語の変換に時間がかかった場合でも、確定した入力で前回との違いを計算し直します。
- 高さが限られる画面では、薬と用法を一緒に見られるように、追加のキーをボタン内に表示します。
- 根拠: mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom/suites/rx_keyboard.js、#1653

#### 横向きの低い画面でも薬の入力欄を確保

- 複数のお薬手帳を切り替える操作と登録済みの処方を確認する操作を、入力欄の上に並べました。
- 根拠: mcs/views/local_chat/homecare.css

#### 処方の入力を続けながら、登録済みの候補と見比べられます

- 「処方を見る」を選ぶと、同じ患者の処方か、候補に挙がった版から変わっていないかを確かめて表示します。候補を開いている間に次の照合が終わっても、閲覧中の内容を入れ替えません。
- 根拠: mcs/views/local_chat/pharmacy_read_matches.js、mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom/suites/rx_read_matches.js、#1609

#### QRの薬品と用法を原本に照らして確認

- 用法を記憶するのは、職員が元の剤に対応する正式な用法を選び、処方を登録したときだけです。別の職員が登録した対応を上書きしません。
- QRを撮り足すときに、読み取り済みの番号で別の内容を検出した場合は、混在として入力を止めます。同じ内容を撮り直しても保持期限は延びません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_jahis_rx.py、mcs/homecare/pharmacy/pharmacy_read_context.py、mcs/homecare/pharmacy/pharmacy_read_draft.py、mcs/homecare/pharmacy/pharmacy_read_mappings.py、mcs/homecare/pharmacy/pharmacy_read_session.py、mcs/homecare/pharmacy/pharmacy_rx_products.py、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_read_review.js

#### QRから入力した処方の未入力欄と原本との差へ移動

- F8で次の欄、ShiftとF8で前の欄に移動できます。
- 剤を移動した場合も、薬の位置を確かめてから該当する欄を開きます。
- 根拠: mcs/views/local_chat/pharmacy_read_focus.js、mcs/views/local_chat/pharmacy_read_review.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom/suites/rx_read_focus.js

#### 複数の処方を読み取ったときは、入力する順番を選択

- 元の薬を入れ替えたときや外したときは、登録前に確認できます。お薬手帳から処方に転記しなかった項目は種類と件数を表示します。
- 登録結果が分からない場合は続けて別の処方に進めません。登録後に履歴だけが読み込めなかった場合は、登録を繰り返さずに履歴を更新できます。
- 根拠: mcs/views/local_chat/pharmacy_read_review.js、mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_editor.js

#### QRからの登録結果が分からないときの二重受付を防止

- 確認時の処方が訂正・取消された場合や職員の権限が変わった場合は、以前の登録結果をそのまま表示しません。
- 登録結果が分からないまま再送できなくなったときは、処方履歴で確認してください。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_editor.js、tests/views/local_chat_dom/suites/rx_scan.js、tests/homecare/test_pharmacy_read_retry.py

#### 分割したQRコードが揃うまで、同じ撮影に含まれる処方の入力を保留

- 続けて撮れるのは、処方の入力を始める前、最後の撮影から10分間です。発行から30分が経つと、撮り足した場合も元の読取結果は使えません。
- 氏名や生年月日が一致しない場合は撮影全体を止めます。患者を照合できない資料を他の資料とまとめて入力することはできません。
- お薬手帳の続きに版と分割番号しか残っていないときは、読み取った分だけで処方を作らず、撮り直しを案内します。
- 写真ごとに検出した数と、揃った資料の処方数・剤数・薬品の行数を区別します。写っていない別のコードは判別できないため、原本と照合してください。
- 同じ部分の撮り直しは重複して取り込みません。処方と関係のないURLは対象外として数え、開きません。患者の照合と登録前の確認はこれまでどおりです。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_session.py、mcs/homecare/pharmacy/pharmacy_read_context.py、mcs/homecare/pharmacy/pharmacy_jahis.py、mcs/homecare/pharmacy/pharmacy_jahis_rx.py、mcs/homecare/pharmacy/pharmacy_techo.py、mcs/views/local_chat/pharmacy_scan.js

#### 撮り足したQRの取り違えと、読み取った薬をすべて外したままの登録を防止

- 手帳を分けて撮った場合は、分割番号と連番を照合します。同じ手帳を撮り直したときに、読み終えた部分を未完了のまま数えません。
- 用法の対応を解除して撮り直した場合は、改めて入力内容の確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_session.py

#### 小さなQRを必要な分だけ撮り足せます

- 入力を開始できたか分からないときは、対象の処方を保ったまま開始結果を確認できます。
- 患者・職員・閲覧範囲が変わった場合は、後から届いた結果を新しい画面に表示しません。
- 根拠: mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/homecare.css

#### 同じ交付日の別処方を登録前に確認

- 診療科が分からないときは、同じ医療機関の処方も確認の対象です。他の施設で薬だけが一致した場合は参考として表示します。
- 同じ原本をもう一度登録することはできません。別処方として登録した場合は、担当職員と理由、確認した対象件数を履歴に残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_copy.py、mcs/homecare/pharmacy/pharmacy_registration.py、mcs/views/local_chat/pharmacy_registration.js、tests/views/local_chat_dom/suites/rx_registration.js、tests/homecare/test_pharmacy_registration.py、tests/homecare/test_pharmacy_registration_race.py

#### QRで読んだ同じ資料の重複登録を、取消しと復元の際にも確認

- 過去の処方や調剤の記録はそのまま残し、取消済みの処方と有効な処方を区別します。過去の読取形式や版が不明なときは空欄のままにします。
- 患者・資料の照合と登録は同じ取引で行います。読み取りの設定、承認の条件、通知先は変更しません。
- 根拠: mcs/homecare/pharmacy/migrations/0076_read_sources.sql、mcs/homecare/pharmacy/pharmacy_read_sources.py、mcs/homecare/pharmacy/pharmacy_inquiries.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_tables.py

#### 患者の処方欄からQR・手入力・前回Doを選択

- 原本から入力画面へ戻るときは、直前に編集した薬の欄と選択範囲に戻ります。
- 他の職員が選ばれたあとに届いた書類は、現在の入力画面に表示しません。
- 前回Doの途中で患者を切り替えたときは、処方を写さず、患者情報の表示を更新するよう案内します。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_scan.js

#### お薬手帳の調剤元と作成者を区切りごとに確認

- 複数の処方があるときは、医師と剤の区切りを保ち、対象外の処方を薬品の検索に使いません。
- 作成者欄のない旧形式では補足の本文を転記せず、種類と件数だけを扱います。薬の一般名が一致しないときも、薬品を自動で決めません。
- 根拠: mcs/homecare/pharmacy/pharmacy_techo.py、mcs/homecare/pharmacy/pharmacy_read_draft.py、mcs/homecare/pharmacy/pharmacy_read_session.py

#### 処方の用法と用量を続けて入力しやすくしました

- 番号が途中までしか一致しない候補や、複数の用法に当てはまる入力は、候補を選ぶまで確定しません。
- 処方内容の表示に使える高さに合わせて、薬の行と入力欄を配置します。用法が入力欄に収まらない場合は、すぐ下に全文を表示します。
- 根拠: mcs/views/local_chat/pharmacy_directions.js、mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom/suites/rx_usage_flow.js、#1652

#### 処方入力の剤見出し要約・編集中QR開始・狭幅入力有効化・複雑処方詳細欄と下流表示を実装

- 登録・保存ボタンの aria-label による可視テキスト上書きを廃止し、title と aria-describedby へ改めることで、支援技術と体験版自動点検の双方で「登録」「保存」のアクセシブル名を維持。
- U02・U07・U08・U09・U10・U11・U12（#1649, #1654〜#1659）: 剤見出し（.rx-rp-head）への調剤の指示・要入力件数の表示、「変わった所を直す」の検索ダイアログ接続、編集中からのQR開始と未保存一覧への分離・復帰、60薬でも肥大化しない構造化確認ジャンプ、dispensing_link 受け口、実DOMでの狭幅入力有効化（data-rx-mobile="enabled"）、語彙・操作マニュアル同期、および全症例A〜J・60行応答の合成DOM比較計測スクリプト（compare_rx_entry_ui.mjs）を整備。
- X03〜X15（#1633〜#1645）: pharmacy_prep.js に10種類の複雑処方追加指示詳細欄・対象薬一括指定・先頭0保持流量入力・薬剤師確認チェック・instruction_comparison 差分表示を実装し、前回Doでの要再確認保護と values.instructions 送信を配線。調剤ボード・訪問票・報告出力・薬歴で instruction_changes と blocked_reasons を表示。
- 根拠: #1633、#1645、#1649、#1654、#1655、#1656、#1657、#1658、#1659、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/pharmacy_visit_run.js、mcs/views/local_chat/pharmacy_report_outputs.js、mcs/views/local_chat/homecare.css、scripts/development/compare_rx_entry_ui.mjs

#### 意味解析で処理の保留とモデルの時間切れを区別

- すべての投稿が監査や引き継ぎのために保留になった場合、同じ入力と実行世代では初回だけ試行回数を消費せずに再確認します。
- クラウドからローカルへの引き継ぎで未送信と確認できない場合や、すでに送信した可能性がある場合は、その処理枠を後続ジョブに渡しません。
- 同じ入力で確定済みの要求の繰り返しや引き継ぎ拒否が続いた場合は、従来どおり連続保留の上限で停止します。
- 根拠: #1405、mcs/semantic/semantic_drain.py、mcs/semantic/semantic_drain_accounting.py、mcs/semantic/semantic_job_processor.py

#### 設定名から目的の欄へ移動

- 日本語の変換を確定してから検索します。候補を探すために外部へ問い合わせることはありません。
- 意味解析で新着のお知らせを先に出すまでの秒数が、今の設定で実際に使われるかどうかを説明します。
- 根拠: mcs/views/local_chat/settings.js、mcs/views/local_chat/install_settings.js、mcs/views/local_chat/collab.js

#### 医薬品辞書を切り替える直前にファイルを再確認

- 設定画面から辞書を解除するときも、使用中のファイルを確認します。解除してもファイルは残ります。
- 辞書と関係のない設定の保存や、コマンドで手動の辞書を指定する手順は変わりません。
- 根拠: mcs/ops/settings_ops.py、tests/ops/test_settings_dictionary.py

#### 運用設定の保存を実際の値で確認

- 業務設定は分類ごとに移動できます。検索は日本語の変換が終わってから行い、表示されていない項目を候補に含めません。
- 閲覧専用の画面では管理者を選んでも業務設定に入力できません。
- 根拠: mcs/views/local_chat/install_settings.js、mcs/views/local_chat/settings.js

#### 事業所や共有MCSアカウントの変更を拒否したのに適用済みと記録する問題を修正

- 設定を1つのファイルにまとめた場合も提供元ごとに分けた場合も、変更前と変更後の設定を登録内容と照合します。
- 保存時にも登録内容を確認します。人による承認の条件は変わりません。
- 根拠: mcs/ops/settings_cli.py、mcs/ops/settings_ops.py、mcs/ops/setup/config_edit.py

#### 初期設定で保存だけを行う項目と、バイタル判定の案内を修正

- job_budget_seconds と notify.card_thread_archive_min は値を保存するだけです。意味解析の制限時間には semantic.job_budget_seconds を使います。
- vital_urgency で無効なモードを指定した場合は、判定が無効であることを知らせます。判定方法と閾値は変わりません。
- 導入ガイドに緊急の再確認通知が届く場所と、復旧用のPythonを探す順序を明記しました。
- 根拠: mcs/core/mcs_config.py、mcs/ops/setup/setup_wizard.py、docs/guides/INSTALLATION.md

#### 意味解析の判定先と外部への送信条件を設定時に確認できます

- 環境診断では、動作モードの停止理由と判定先、監査の可否を同じ設定の読み取り結果から確認します。
- 根拠: mcs/ops/setup/setup_wizard.py、mcs/ops/diagnostics/environment_diagnostics.py、mcs/semantic/semantic_policy.py

#### 初期設定で必要な機能を選べるようになりました

- 本人確認済みのMCSで、個人の部屋ごとに24時間以上あけて参加メンバーの情報を取得します。この取得で氏名や連絡先は保存しません。
- 新規導入時の既定は引き続き、外部チャットへの通知はオフ、通常の要約と情報抽出はこのMacのAIです。
- まとめ配信の送り先を設定・変更・解除する場合は「外部通知」も一緒に選んでください。
- まとめ配信だけを選んで以前の送り先への配信を再開するときは、必要な接続設定がなければ保存前にお知らせします。
- 保存前に今回の選択と、設定済みの通知先や外部送信の条件、費用上限を確認できます。職員登録、医薬品辞書の承認、外部サービスへの送信の同意にはそれぞれ別の手順が必要です。
- 根拠: mcs/ops/setup/setup_wizard.py、mcs/ops/setup/setup_sections.py

#### CodexとClaude Codeで、新規導入と更新の機能を1つずつ選べます

- 固定URLを有効にすると、投稿を収集する常駐サービスも登録・起動します。定期処理を省く回答と両立しない場合は、選び直すまで導入手順を表示しません。
- バックアップの定期実行を反映するときは、投稿収集などの起動にも承認が必要なことを案内します。初期設定の保存後に使うログイン手順は、固定URLの有無に合わせて表示します。
- 更新前に他職種情報の取得をオフにするときは、設定の保存で停止中や未登録のサービスが起動する場合があることを案内します。
- 新規導入では固定URL、ローカルAIなど5問を先に確認します。導入と更新に共通の16問は、機能別の設定14項目と職員登録・バックアップの案内です。
- 質問票に対応していない旧版でも手順書の設問を使えます。パスワードやAPIキーは会話に書かず、本人がMacのターミナルで入力してください。
- mcs setup guide では、他職種一覧、処方・調剤、外部通知、更新後の確認などの手順を案内します。
- 根拠: docs/guides/SETUP_QUESTIONNAIRE.md、mcs/ops/setup/setup_survey.py、mcs/ops/setup/setup_guide.py

#### 聞き取りや訪問先で確認した内容を履歴とともに保存する準備

- 一度の聞き取りで複数の事実を記録しても、訂正や撤回を一件ずつ追えます。
- 同じ相手との通話で扱った用件は、用件ごとに返事や折り返しを確認できます。
- 根拠: mcs/homecare/core/migrations/0083_contact_topics.sql、mcs/homecare/pharmacy/migrations/0057_hearing_facts.sql、mcs/homecare/pharmacy/migrations/0058_state_reviews.sql、mcs/homecare/pharmacy/migrations/0059_wishes.sql、mcs/homecare/pharmacy/migrations/0060_home_observations.sql

#### スタンプ送信者の登録と解除を権限の反映後に表示

- 最初の送信者を登録したときや最後の送信者を解除したときは、「導入・運用」に戻ると送信のオン・オフを選べるかどうかも更新します。別の分類で編集中の入力は残ります。
- 根拠: mcs/views/local_chat/settings.js、mcs/views/local_chat/install_settings.js、mcs/ops/local_chat/local_chat_stamp_operators.py

#### まとめ配信で、専用の送り先がないときの「記録のみ」を表示

- 専用の送り先を設定せずにまとめ配信をオンにする場合も、保存前に「記録のみ」と分かります。朝のまとめ通知を控える設定は、まとめ配信が記録のみの間は働きません。
- 根拠: mcs/ops/setup/install_settings.py、mcs/ops/local_chat/local_chat_system.py

#### 機能を選んで設定するときに、確認していないAPIキーが保存される問題を修正

- 対象は mcs setup の「必要な機能を選ぶ」と mcs setup init --sections です。通常の初期設定と --yes による自動設定の動作は変わりません。
- 根拠: mcs/ops/mcs_setup.py、mcs/ops/setup/setup_wizard.py

#### 導入と更新のコマンドから事前の質問票を開けるようにしました

- mcs install --survey と mcs update survey は、従来の mcs setup survey と同じ質問票を開きます。CodexやClaude Codeで使う --json と --answer にも対応しています。
- 根拠: scripts/mcs、install.sh、mcs/ops/mcs_cli.py、tests/ops/test_survey_entry.py

#### 確認した外部送信の条件が変わった場合はAPIキーの保存を中止

- 対象は mcs setup の「必要な機能を選ぶ」と mcs setup init --sections です。単独運用では、再開時に以前の権限指定を付け直さず、対話で絞り込んだ操作担当者や対象患者の範囲を引き継ぐよう案内します。
- Hermes連携では、再開に必要な権限のオプションを案内します。Slackの操作担当者を指定または変更したときは、保存時に確認した範囲だけを指定し直します。既存の接続で指定も変更もしなければ、Hermesの許可リストを引き継ぎます。再開の案内に患者や担当者のIDは表示しません。
- APIキーの確認が終わらなかった場合は、その後の通知設定の反映を中止します。先にSlackの認証情報を保存したりチャンネルを作成したりした可能性があるときは、重複して作成しないよう、保存済みの通知先とSlack側の確認を案内します。
- 固定URLを使わず、共有アカウントを確認済みの場合は、保存前後の案内からログイン手順を省きます。
- 根拠: mcs/ops/mcs_setup.py、mcs/ops/setup/api_key_setup.py、mcs/ops/setup/setup_wizard.py

#### 以前の依頼や通知が残る台帳を空とみなして薬局を登録する問題を修正

- 初回登録時に、管理用と確認できない行が残る表を調べます。本人情報が残る旧台帳では、従来どおりMCSの本人IDとの一致を確認します。
- 旧版でログイン前に患者一覧の取得に失敗し、再試行が記録の更新から30分を超えて先に設定されている場合は、初回登録を保留します。
- 根拠: mcs/core/tenant_database.py、tests/core/test_tenant_database.py

#### 薬局の共有アカウントを確認してから収集を始める

- 初期設定のログインIDは、エラー時に案内文を表示する一般の回答処理に渡しません。利用件数の診断では、患者を確認できない部屋と種類が分からない部屋を件数だけで区別します。
- 導入後の設定確認が済み、共有アカウントを確認する前の記録だけが残っている場合は、診断で初回収集の完了を待ちます。制限時間を過ぎると確認手順を案内します。
- 共有アカウントの確認中に収集が止まった場合は、どの段階で止まったかを診断に表示します。通信障害、取得制限、MCS側のエラー、ブラウザーの準備待ちは原因に応じて案内します。
- 初回取込、手動同期、保存済みの接続情報を使う診断でも、必要なときはMCSの本人情報（/users/self）を照会します。診断では自動ログインしません。
- 専用ブラウザーに別のログインIDが入力されている場合は、自動でパスワードを入力したりログインを進めたりしません。
- 収集中に本人確認が失効した場合は、その処理での失敗通知と保留分の送信を止めます。再試行の上限、既読化の条件、費用上限は変わりません。
- 根拠: mcs/core/mcs_account.py、mcs/core/mcs_config.py、mcs/ingest/collection_diagnostics.py、mcs/ingest/init_data.py、mcs/ingest/run_check.py、mcs/ingest/session_recovery.py、mcs/ops/setup/postinstall_watch.py、mcs/ingest/mcs_authentication.py、scripts/diagnostics/probe_message_metadata.py、mcs/ops/setup/setup_wizard.py

#### 復元前に、現在の台帳とバックアップが同じ薬局のものかを確かめる

- 端末と台帳の両方に登録がない従来の環境では、これまでの条件で復元できます。
- 過去のバックアップも単体で検査できます。検査だけでは復元を承認しません。
- まだ登録していない新しいMacに同じ薬局の登録を引き継ぐ場合は、計画、承認、再開の各段階で --inherit-registration に同じ控えを指定します。
- 引き継ぎの途中で止まったら、初期設定を始める前に責任者が同じ resume を再実行してください。再開の記録がなく、引き継ぎの保留、登録途中の記録、台帳、登録証の控えが承認した計画と一致する場合だけ再開できます。
- 未登録の台帳を復元して使い始めた後、端末への初回登録が中断しても、同じアカウントで初期設定をやり直せます。更新や復元が保留中のときは初期設定で登録を完了しません。
- 中断した更新からの復旧では、在宅台帳を読み取れない場合と、事業所の一致を確認できない場合を区別して案内します。復旧は保留のままです。
- 根拠: mcs/core/mcs_tenant.py、mcs/ops/setup/tenant_enrollment.py、mcs/ops/setup/tenant_handover.py、mcs/ops/mcs_restore.py、mcs/ops/update/update_restore.py、mcs/ops/update/update_homecare.py、mcs/ops/update/update_recovery.py、deployment/recovery/mcs_recover.py、deployment/recovery/mcs_recovery_database.py

#### 初回のログイン前に解析が動くと薬局を登録できない問題を修正

- 初期設定の前に患者情報の定期確認が動いた場合も、患者を1人も処理していない初期状態の記録だけを認めます。処理済みの記録や形式を確認できない記録が残っている場合は登録を止めます。
- 投稿の抽出と意味解析の記録を調べ、処理した患者や投稿がないことを確かめます。ログイン前の接続失敗の記録や未送信の通知がある場合も、内容を照合します。
- 患者や投稿の記録がある場合は、従来どおり台帳の本人IDと設定した本人IDの一致を確認できなければ登録できません。
- 根拠: mcs/core/tenant_database.py、tests/core/test_tenant_startup.py

#### 初期設定でテナント種別と登録後に変更できない項目を明示

- 質問票と初期設定の案内に、現在のテナント種別と登録後に変更できない項目を明記しました。復元の案内では同じテナントの登録を引き継ぐ条件を示しました。
- 根拠: mcs/ops/setup/setup_wizard.py、mcs/ops/setup/setup_survey.py、mcs/ops/setup/setup_guide.py、mcs/ops/mcs_setup.py、mcs/ops/mcs_restore.py、mcs/core/mcs_tenant.py、mcs/core/tenant_record.py

#### 更新ツールで在宅台帳を戻す必要があるか確認できないときは復旧を保留

- 台帳を読み取れない場合と、同じ事業所の台帳か確認できない場合を区別して案内します。
- 台帳を戻せた場合と、導入先が旧版で台帳を戻す必要がないと確認できた場合は復旧を続けます。まちそいの起動条件は変わりません。
- 根拠: mcs/ops/update/update_recovery.py

#### 代行訪問で普段からの変化と現地で確かめる理由を先に表示

- 固定欄に収まらない場合や単独表示では、引き継ぎの本文にも患者と訪問の情報、注意事項を表示します。固定欄と異なる注意事項は省略しません。
- 現地確認では用件と一緒に方法と理由を示し、照会の回答が未登録の場合、下書き、保存した記録を区別します。訪問前に元の申し送りを開いた後、同じ用件に戻れます。
- 根拠: mcs/ops/local_chat/local_chat_assets.py、mcs/views/local_chat/index.html、#435、#1595、mcs/views/local_chat/pharmacy_visit_handoff.js、mcs/views/local_chat/pharmacy_onsite_checks.js

#### 訪問中の処方と聞き取りを横に切り替えられます

- 広い画面では左に処方、右に聞き取りを並べます。狭い画面でも、表示を替えるだけで訪問の実施や処方の受付を記録することはありません。
- 確認が必要な欄がある場合は、該当する工程と入力欄へ移ります。
- 高さの限られた画面では聞き取りの項目を2列に並べ、入力するときは欄の幅を広げます。文字を拡大して収まらないときは、患者名と注意事項を確認してから縦に読み進められます。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/visit_run.js、#435

#### 訪問中に処方の変更点と保存結果を取り違えないようにしました

- 原本と処方歴を照合している間や、取得に失敗したときは下書きへの転記を止めます。処方歴で訂正や取消が分かったら、古い変更点を閉じて最新の処方を確認するよう案内します。
- 実施の記録を確認している間に工程や入力内容が変わった場合は、もう一度確認を求めます。
- 処方歴を開いたときは、使える高さに合わせて薬の表示件数を調整します。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/pharmacy_previsit.js、#435、#436

#### 訪問中は処方と聞き取りを見ながら右の工程へ進めます

- 工程の見出しをタブにしました。隣のタブを押して進んだり戻ったりできます。
- 処方の行が多い場合は「前」「次」で続きを確認できます。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/pharmacy_visit_run.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/homecare.css

#### 予定と訪問記録の入力欄を整理し、一覧を広く表示

- 訪問中に聞き取りへ進んだ後、処方の読み込みが終わっても選んだ工程を保ちます。
- 予定の選択欄は、長い表示名やタッチ操作に合わせて幅と高さを調整します。
- 根拠: mcs/views/local_chat/homecare.css、mcs/views/local_chat/style.css、mcs/views/local_chat/pharmacy_visit_run.js

#### 急な訪問の登録時に、選んだ患者と登録結果を再確認

- 「登録内容を確認」を押した後に患者や担当を変えた場合は、予定案を作り直してください。登録結果が空の場合や、患者・担当・日時が予定案と異なる場合は、再登録する前にその日の訪問を確認してください。
- 根拠: mcs/views/local_chat/urgent.js、tests/views/local_chat_dom/suites/coordination.js

#### 課題の原文を開き直したときに古い候補から判断を記録するのを防止

- 原文の版が変わっていた場合は、候補の見出しに戻ります。ほかの候補の判断を入力中なら、その入力を残して再読込を案内します。古い原文を開いたときの応答が遅れて届いても、読み直した候補には反映しません。
- 根拠: mcs/views/local_chat/pharmacy_problem_candidates.js、tests/views/local_chat_dom/suites/rx_problem_candidates.js

#### 課題の候補と介入の明細を画面から確認できるように修正

- 課題の候補や患者の状態の確認に使った投稿が保存中に更新されたら、保存を止めます。最新の内容を確認してください。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py

#### 原文を閉じた後も課題の候補から古い抜粋を除外

- 別の候補で判断を入力中の場合は、その入力を残し、一覧の更新を保留します。
- 判断の保存が競合したときや保存結果が分からないときは「画面を更新する」から表示中の候補を読み直せます。判断は再送しません。「戻る」を選ぶと入力が残ります。
- 根拠: #1580、mcs/views/local_chat/pharmacy_problem_candidates.js、mcs/views/local_chat/pharmacy_problems.js、tests/views/local_chat_dom/suites/rx_problem_candidates.js

#### 原文の閲覧を拒否されたら入力中の課題も閉じる

- 他の課題や一覧へ移った後は、前の画面に対する返答で新しい画面を閉じません。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、tests/views/local_chat_dom/suites/rx_problem_candidates.js

#### 新しい投稿が増えても薬学的課題の保留分を再開できます

- 同じ患者の同じ課題で保留中の投稿だけを、閲覧できる部屋と現在の版に照らして確認します。同じ投稿の別の事実に判断を広げません。
- 1ページに表示する投稿は最大25件です。保留分が加わって次のページに移った候補は「次の候補」から確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_problem_candidates.py、mcs/views/local_chat/pharmacy_problem_candidates.js

#### 課題の経過を閉じても別の判断や目標の入力を維持

- 入力欄を折りたたんだ後でも、破棄して移動する操作ができます。下書きを削除できたと確認するまで、一覧に移動しません。
- 下書きの破棄は同じ職員が編集中の患者と記録に限ります。登録する場合は入力欄を開いて内容を確認してください。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_wishes.js、tests/views/local_chat_dom/suites/rx_problem_candidates.js

#### 課題ごとに関連する記録を選択

- 「課題に関連する候補と保留分」で候補の種類を選び、「原文を確認」から一致した箇所を確かめます。
- 「判断を記録」で関連付けた事実を課題の経過に表示します。保留にした事実は後で同じ画面から選び直せます。
- 根拠: mcs/homecare/pharmacy/pharmacy_problem_candidates.py、mcs/views/local_chat/pharmacy_problem_candidates.js

#### 課題の経過には投稿のうち採用した事実だけを表示

- 課題の経過を開くたびに、採用した事実を元の投稿と照合します。投稿が訂正され、採用時の内容を確認できない場合は、古い抜粋を隠します。
- 根拠: mcs/homecare/pharmacy/pharmacy_problems.py、mcs/homecare/pharmacy/pharmacy_problem_candidates.py

#### 薬学的課題の画面で入力中の判断を保護

- 根拠の選択や関連付けの解除、課題の訂正、追跡の終了、経過の絞り込みやページの切り替えも対象です。
- 「戻る」を選ぶと、入力や選択を残して編集していた欄に戻ります。原文をその場で開閉する操作に確認は増えません。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、tests/views/local_chat_dom/suites/rx_problem_candidates.js

#### 課題の経過で閲覧できなくなった原文の抜粋を非表示に

- 対象は、同じ職員が同じ患者と課題の経過を見ている場合だけです。
- 課題の中で操作していた場合は「もう一度読み込む」に移り、キーボードで一覧を開き直せます。画面の別の場所で始めた操作は妨げません。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、tests/views/local_chat_dom/suites/rx_problems.js

#### 再評価を保存できないときの権限確認と再照会を修正

- 通信が途切れて保存結果が分からない場合は、保存に失敗したと断定せず、記録を確認するよう案内します。
- 保存結果が分からない場合や、ほかの職員が先に記録を更新した場合は、「画面を更新する」から最新の記録を確認できます。入力の破棄を取りやめると、内容は画面に残ります。保存を自動でやり直すことはありません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_receipts.js、mcs/views/local_chat/pharmacy_wishes.js

#### 確定訪問記録に結んだ提案以外の介入の実施確認・再評価に対応

- 確定済み訪問記録（pharmacy_visit_records）の番号と版に明示的に結ぶ追記専用テーブル pharmacy_record_intervention_outcomes / pharmacy_record_intervention_rounds を追加し、バックアップ件数台帳へ登録。
- 訪問記録が訂正された場合は旧版に結んだ履歴を要再確認として区別し、変更ワークリストの再評価予定にも反映。
- 既定の処方提案起点の取得・保存・権限・監査経路は変更しない。
- 根拠: #1581、mcs/homecare/pharmacy/migrations/0079_record_interventions.sql、mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/homecare/pharmacy/pharmacy_rounds.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/pharmacy_rounds.js

#### 使用回を選んでも、同じ処方行の反映状況を表示

- 同じ処方行で複数回の実施を確認したときは、使用回ごとに評価状況と確認予定日を表示します。介入回に確認予定日がある場合は、使用回の予定日と区別します。
- 「今日」から再評価を保存した後は、開いている記録に続いて元の一覧も更新します。
- 根拠: mcs/views/local_chat/pharmacy_outcomes.js

#### 介入回にだけ記録した確認予定も訪問前と「今日」に表示

- 複数の使用記録をまとめた介入回の予定は「今日」に1件表示します。同じ使用記録に別の予定もある場合は、先に来る日付で並べます。
- 介入回の確認予定は、対象の使用記録が有効で、評価も追跡終了も記録されていない場合に表示します。集計対象から外した評価はこの判定に使いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 薬学的管理指導計画を編集中に患者の記録を検索

- 検索語を計画の下書きに保存したり、検索結果を本文に自動で転記したりしません。
- 根拠: #1582、mcs/views/local_chat/pharmacy_plans.js、tests/views/local_chat_dom/suites/patient_evidence.js

#### 計画書の発行結果を元の版で確認できます

- 書面には「現在の資料で再作成」と資料の基準日を印字します。発行後に計画や資料が変わった場合、印刷を止めます。
- 同じ版で発行記録が見つからなければ、内容を確かめて同じ受付番号でやり直せます。印刷やPDF保存を中止しても、発行記録は残ります。
- 根拠: mcs/views/local_chat/pharmacy_documents.js、mcs/views/local_chat/homecare.js、mcs/homecare/pharmacy/pharmacy_plan_document.py、docs/guides/LOCAL_CHAT.md

#### 計画の確定と書面の再作成の前に、使った聞き取りを再確認

- 計画の確定時に、方針・管理方法・指導内容に使った発言の版、適用期間、利用許可、引用範囲を照合します。書面の再作成時には、紙面に載る管理方法と指導内容を照合します。
- 引用箇所を特定できる場合は、その部分だけを選んで外し、職員の加筆を残せます。変更した欄を確認して保存すると、引用を外したことが履歴に残ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_plan_hearings.py、mcs/homecare/pharmacy/pharmacy_care_plans.py、mcs/homecare/pharmacy/pharmacy_plan_document.py、mcs/views/local_chat/pharmacy_plans.js

#### 計画書の再送で発行の記録が重ならないようにしました

- 同じ発行要求が重なっても、発行の記録は一件だけ残ります。
- 内容を改めて確認して別に発行した場合は、新しい発行の記録が残ります。印刷や提供の記録とは別です。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_plan_document.py、mcs/views/local_chat/pharmacy_documents.js

#### 計画書の印刷直前に発行職員と権限を再確認

- 確認した原稿と発行した書面が異なる場合は印刷画面を開きません。印刷直前に計画や資料の変更が分かった場合も印刷を止めます。
- 印刷のたびに書面を読み直す際に権限も確かめます。同じ書面の印刷で発行記録が増えることはありません。閲覧専用の画面でも引き続き内容を確認できます。
- 根拠: #1583、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_documents.js、tests/homecare/test_pharmacy_plan_comparison.py、tests/views/local_chat_dom/suites/plan_recheck.js

#### 指導計画の見直し画面から薬学的課題と未評価介入を必要時だけ参照できる導線を追加

- care-plan-review API にオンデマンドの include_problems / include_outcomes 読取りを追加（既定の応答形式は不変）。
- 指導計画フォームおよび閲覧面に閉じた参照欄を追加し、確認だけでは計画の変更・確定・予約を行わない。
- 根拠: #1583、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_plans.js

#### 現物を確認した訪問の日付が変わったら、退院時の照合件数にも反映

- 一覧の件数と患者ごとの退院記録で、同じ条件で現物の確認記録を照合します。
- 根拠: #1585、#929、mcs/homecare/pharmacy/pharmacy_discharge.py、tests/homecare/test_pharmacy_home_observations.py

#### 手元の薬を選ぶときに同名の薬を区別

- 「手元を確認」で対象の薬を選ぶときは、薬品コードや用量に加えて処方日や処方の行番号も確認できます。記録にない薬品コードや用量は表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_home_observations.py、mcs/views/local_chat/pharmacy_home_observations.js

#### 手元の薬を確認した当時の訪問日と処方を履歴に表示

- 以前の処方の行を、現在の行に自動で対応付けません。訪問日が変わった場合や当時の日付が不明な場合は、現在の訪問での現認として扱いません。
- 根拠: #1585、mcs/homecare/pharmacy/pharmacy_home_observations.py、mcs/views/local_chat/pharmacy_home_observations.js

#### 訪問先で見た薬と家族からの報告を場所別に確認

- 「手元を確認」を開くと、カレンダーや袋などの置き場所ごとに確認範囲を見比べられます。訪問を担当する職員は、訪問中に「未確認の範囲を申し送る」から次回の確認事項を残せます。
- 根拠: mcs/views/local_chat/pharmacy_home_observations.js、mcs/homecare/pharmacy/pharmacy_discharge.py

#### 訪問先で薬を確かめた範囲を記録

- 「新しい観察を記録」で訪問と置き場所を指定し、確認した薬を選びます。薬が分からないときは「薬を特定できず」を選び、対象日が分からないときは開始日と終了日を両方とも空欄にします。
- 根拠: mcs/homecare/pharmacy/pharmacy_home_observations.py

#### 訪問日を変更しても現物の再確認を訪問準備に残す

- 訪問日が変わった場合は、記録時の訪問日と現在の予定を同じ画面で見比べられます。現在の訪問を開いたときだけ、対象の患者と訪問を再確認します。
- 根拠: #1585、mcs/homecare/pharmacy/pharmacy_home_observations.py、mcs/homecare/pharmacy/pharmacy_onsite_sources.py、mcs/views/local_chat/pharmacy_onsite_checks.js

#### 処方の訂正後に見直す調剤や患者宅の薬、報告書を確認

- 「処方の変更で見直す箇所」で調剤指図を開くと、準備に使った処方の版と作業の履歴を確認できます。「調剤ボードでこの指図を開く」から同じ指図に移れます。
- 訪問報告書は宛先を選び、どの欄に処方の変更や聞き取りの訂正が影響したかを確認します。表示しても確定済みの報告書は書き換わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_impact.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/views/local_chat/pharmacy_change_impact.js、mcs/homecare/pharmacy/pharmacy_change_documents.py

#### 処方の影響を調べるときに計画の版を照合

- 「処方の変更で見直す箇所」の「計画と目標」では、薬の使用回や薬学的課題を通じて処方に結び付く目標を確認できます。
- 計画の版と本人の目標、見直し予定を表示します。根拠の訂正で再確認が必要になった目標もたどれます。
- 根拠: mcs/homecare/pharmacy/pharmacy_goals.py

#### 患者の閲覧範囲が変わったときに処方履歴と薬の年表を閉じる

- 患者の閲覧を拒否された場合は一覧からの選び直しを案内します。薬剤師の資格が必要な明細だけを閲覧できない場合は、その参照欄を閉じます。
- 通信が一時的に途切れた場合は再読み込みできます。患者や職員を切り替える前の応答で、切り替え後の画面は閉じません。
- 根拠: mcs/views/local_chat/pharmacy_change_impact.js、mcs/views/local_chat/pharmacy_history.js、mcs/views/local_chat/pharmacy_drug_timeline.js

#### 処方に結んだ提案と再評価を照合

- 「処方の変更で見直す箇所」の「介入」では、提案の対象と反映先のどちらに処方を指定したかに応じて、当時の版と現在の版を照合します。
- 訂正で差し替えた観察は一覧から除きます。同じ薬の名前だけで別の処方の観察を結び付けることはありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 照会元の伝達時の処方と、目標を登録したときの根拠を確認

- 照会元と反映先を区別し、反映範囲は反映先に表示します。
- 患者の取り違えで取り消した処方の内容は、変更の影響を確認する画面に表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_impact.py、mcs/views/local_chat/pharmacy_change_impact.js

#### 根拠のない訪問報告書を開いた際に未判定と文書検索導線を表示

- document_review.js で根拠のない訪問報告書を「未判定」として文書検索導線を表示し、閲覧権限職員にも閲覧案内と検索導線を提示。
- pharmacy_change_documents.py / pharmacy_change_impact.js で根拠が空の訪問報告書を未判定（unavailable）として扱い、文書検索へ戻せるように整理。
- 根拠: #1586、mcs/homecare/pharmacy/pharmacy_change_documents.py、mcs/views/local_chat/document_review.js、mcs/views/local_chat/pharmacy_change_impact.js

#### 通話の保存結果が分からないとき、連絡先の変更後も履歴を確認

- 「連絡履歴を確認」を選んでも、入力内容は再送されません。履歴を読み込めないときも、同じ受付番号で確認する操作を残します。
- 「同じ内容で再送して確認」を選ぶと、元の受付番号と入力内容で保存結果を照合します。受付番号が期限切れの場合は再送できません。
- 根拠: #1587、mcs/views/local_chat/contact_topics.js、tests/views/local_chat_dom/suites/contact_topics.js

#### 別の連絡を取り消しても、通話の入力と保存結果の確認方法が残ります

- 通話の入力中は、別の用件を取り消しても連絡履歴だけを更新します。自動では再送しません。
- ほかの職員が先に記録していた場合は、最新の担当と期限を表示します。「最新の連絡に続けて記録」を選ぶと、自分で変更していない担当・日付・時刻を最新の記録に合わせます。入力した回答やメモは残ります。
- 電話で聞く用件の一覧では、前回の結果と次の期限を分けて表示します。根拠を一部しか読めなかった場合は、用件の先頭にお知らせを表示します。
- 根拠: mcs/views/local_chat/contact_topics.js、mcs/views/local_chat/contact_topics.css、tests/views/local_chat_dom/suites/contact_topics.js

#### 電話の用件を開くときに職員の利用状態を再確認

- 相手を選んだときや「最終連絡と根拠」を開いたときに、選択中の職員が有効かどうかを確かめます。
- サインイン中は本人と異なる職員の指定を受け付けません。
- 根拠: mcs/homecare/core/homecare_contact_topics.py、mcs/views/local_chat/contact_topics.js

#### 電話で聞く用件の別枠で26件目以降の未解決連絡も確認できるように修正

- 別枠の連絡は通話候補に自動選択されません。
- 専用画面への移動時に、移動先で使われない共通入力や連絡先を画面間で保持する処理を削除しました。
- 根拠: #1587、mcs/homecare/core/homecare_contact_topics.py、mcs/views/local_chat/contact_topics.js、mcs/views/local_chat/homecare_registry.js、mcs/views/local_chat/pharmacy.js

#### 電話の前に同じ患者と相手への用件を選択

- 「電話で聞く用件を選ぶ」で相手を選びます。用件は25件ずつ表示し、1回の通話で10件まで選べます。
- 「最終連絡と根拠」で前回の内容を確認できます。電話番号が同じでも、別の施設や窓口への用件は混ざりません。
- 根拠: mcs/homecare/core/homecare_contact_topics.py、mcs/views/local_chat/contact_topics.js

#### 1回の通話で確認した結果を用件ごとに記録

- 「選んだ用件を記録」で用件ごとに結果を選びます。「聞かなかった（保存しない）」を選んだ用件は元のまま残ります。
- 保存できたか分からないときは「同じ内容で再送して確認」を選びます。すでに保存した通話は重複して記録しません。
- 根拠: mcs/homecare/core/homecare_contact_topics.py、mcs/views/local_chat/contact_topics.js

#### 折り返しの保存を確認できないときは入力と受付番号を保持

- 再送は「同じ内容で再送して確認」を選んだときだけ行います。最初の受付番号が使えなくなった場合は、新しい番号で記録し直す前に履歴を確認します。
- 根拠: mcs/views/local_chat/contact_topics.js

#### 電話で確認する用件のうち、変更のない選択を維持

- 候補と根拠を開くたびに、サインインした職員と職種を確認します。保存結果を同じ受付番号で確認するときも、現在の権限を照合します。
- 元のお知らせを取得できない場合は一部の根拠が未確認であることを示し、その用件の一括保存を止めます。
- 根拠: mcs/homecare/core/homecare_contact_topics.py、mcs/homecare/core/homecare_contacts.py、mcs/views/local_chat/contact_topics.js

#### まとめて記録した通話の結果を再確認するときも職員を照合します

- 職員を選択しただけの画面や、本人としてログインできない体験版には、相手や用件の一覧を返しません。
- 個別の連絡記録の手順は変わりません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_contact_topics.py、tests/meta/test_careboard_gateway.py

#### 訪問前の連絡を入力中に別の記録が加わったら保存を停止

- その訪問で初めて連絡を記録する場合も、入力中に別の記録が加わっていないか確かめます。
- 巡回先の施設への連絡では、予定中の訪問のうち1人分でも連絡が変わると、全員分の保存を止めます。
- 根拠: #1205、#1587、mcs/homecare/core/homecare_contacts.py、mcs/views/local_chat/contacts.js、tests/homecare/test_visit_contact_tail.py、tests/views/local_chat_dom/suites/contacts.js

#### 「今日」と訪問予定で、再評価の保存中に画面を離れた場合の表示を修正

- 閲覧を拒否された後に、先に読み込みを始めた一覧が届いても、元の入力欄は復活しません。
- 破棄を取り消した場合や、別の端末で下書きが更新されていた場合は、入力を残します。
- 根拠: mcs/views/local_chat/change_worklist.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_receipts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 別の職員が更新した折返しを、古い作業から続けて入力するのを防止

- 一覧で選んだ用件と直近の記録が一致するときだけ、その続きの入力欄が開きます。元の用件が見つからないときに新しい連絡の入力欄を開くことはありません。
- 根拠: mcs/views/local_chat/contacts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 再評価の下書きを削除した後に未保存の表示が残る問題を修正

- 一覧の更新と重なっても、送信済みの削除はその結果を待ちます。まだ送っていない削除は同じ作業の版と確認できるまで保留します。
- 削除の応答を待つ間に書き直した内容は消えません。
- 根拠: mcs/views/local_chat/editor_drafts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 作業の再確認中は下書きの削除も保留

- 作業の版が変わった場合や一覧を取得できない場合は、削除を保留します。削除の送信は同じ版と確認できた後の1回だけです。
- 送信済みの削除はその応答を待ちます。入力の破棄を明示したときの確認手順に変更はありません。
- 根拠: mcs/views/local_chat/editor_drafts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 再評価の追記と一時保存の結果を区別

- 同じ職員、患者、作業の版を確認できると、未送信の追記を一時保存します。作業が変わった場合や確認できない場合は、入力を残して送信を止めます。
- 下書きの破棄を選んだ後は、照合が終わっても破棄した追記を送りません。
- 一時保存と記録への登録を分けて表示します。記録の登録前に行う確認と権限の条件は変わりません。
- 根拠: mcs/views/local_chat/change_worklist.js、mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/pharmacy_receipts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 再評価の追記を消し直したときも下書きの削除結果を表示に反映

- 新しく書いた内容が残っている場合や、削除の結果が分からない場合は離脱時に確認します。削除の成功で再評価を登録することはありません。
- 根拠: mcs/views/local_chat/editor_drafts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 「今日」に戻ったときに、入力を残して返事待ちの期限と件数を更新

- 入力中に元の連絡が変わった場合は、更新前の入力と現在の返事待ちを分けて表示します。手入力した期限とメモは元の入力欄に残し、そのまま保存する操作を止めます。
- 通信が途切れた場合は入力を残し、患者の閲覧を拒否された場合は連絡の内容を画面から消します。
- 根拠: mcs/views/local_chat/contacts.js、mcs/views/local_chat/change_worklist.js

#### 「今日」に戻ったときに、返事待ちの連絡を再確認

- 同じ連絡先でも、更新前の連絡を新しい期限の作業に結び付けません。
- 根拠: mcs/views/local_chat/change_worklist.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 「今日」と訪問予定から処方変更後に残った作業を再開

- 「今日」の「確認を続ける作業」では、最初に「担当範囲」を表示します。「自分」または「未割当」に絞り込めます。
- 報告書は宛先ごとに確認できます。ある宛先に訂正版を提供しても、ほかの宛先に残っている作業は消えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_worklist.py、mcs/views/local_chat/change_worklist.js

#### 「今日」に戻ったときに折返しの期限と返事待ちの件数を更新

- 同じ患者の同じ用件でも、最後の連絡記録が異なるときは別々に表示します。入力中の作業はそのまま残し、元の記録が変わっていたら保存を止めて再確認を促します。
- 再評価を開いたときや保存するときに閲覧権限がないと分かった場合は、作業一覧を閉じて権限の確認を促します。
- 根拠: mcs/views/local_chat/change_worklist.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 確認期限のある未評価の記録をまとめて照合

- 定期薬は同じ提案の同じ処方行に再評価があるかを確認します。頓用薬を複数回使った場合は、1回分を評価してもほかの使用回は未評価のままです。
- 提案の記録者を再評価の担当者とはみなしません。「今日」では「未割当」からも確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 折返しの続きを記録する前に、最新の連絡と照合します

- 表示した連絡が変わっている場合は、新規の用件として入力を始めることもありません。最新の連絡を開き直してください。
- 「今日」と訪問予定で作業の閲覧を拒否された場合は、編集中でも作業の一覧や入力を画面から消します。一時的に通信できない場合は入力を残し、作業を再確認できるまで保存を止めます。
- 作業から開いた再評価を保存すると、一覧を読み直し、再評価が済んだ作業を外します。
- 根拠: mcs/views/local_chat/change_worklist.js、mcs/views/local_chat/contacts.js、tests/views/local_chat_dom/suites/change_worklist.js、tests/views/local_chat_dom/suites/contacts.js

#### 「今日」と訪問予定から、選んだ使用回や訪問の作業を再開

- 折返しの記録が変わったときや、作業を確認できないときは、入力を残して保存を止めます。作業を読み直してから、続きを入力してください。
- 訪問予定には、その訪問に関係する作業と患者共通の作業のうち、期限の早いものを表示します。期限を過ぎた折返しは、期限のない申し送りより先に表示します。
- 同じ日に再訪する患者の報告書は、対象の訪問だけに表示します。一部の根拠を読み取れないときは、該当する区分を知らせ、確認できた作業を残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_worklist.py、mcs/views/local_chat/change_worklist.js、tests/homecare/test_pharmacy_change_worklist.py

#### 今日の作業と訪問予定で、連絡の期限と訪問時刻を見分けられます

- 期限順は保ち、同じ患者の作業が続くときは患者名を先頭にまとめます。担当を切り替えると件数も変わります。一部の記録を取得できないときは、件数の下に確認できなかった項目を表示します。
- 同じ日に複数の訪問がある場合、「今日」では訪問を指定していない折返しを個別の訪問行には表示しません。訪問予定で同じ連絡を複数の行から開ける場合は、その旨を表示します。
- 根拠: mcs/views/local_chat/change_worklist.js、mcs/views/local_chat/change_worklist.css、tests/views/local_chat_dom/suites/change_worklist.js

#### 再評価で消した入力が下書きに戻る問題を修正

- 元の作業を確認できない間は、下書きの削除を待っていることを表示します。職員や作業の版が変わった場合は削除を始めません。
- 削除中に書き直した内容は残します。復元も置き換えも選んでいない以前の下書きは削除しません。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/pharmacy_receipts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 「今日」で入力中の作業を残してほかの行を更新

- 同時に複数の再評価を入力していても、保存結果が分からない記録や、別の端末で更新された記録の入力だけを選んで破棄できます。ほかの入力は残ります。
- 元の作業や記録の版を確認できない入力は「更新前の入力」として表示し、保存を止めます。最新の作業件数には含めません。
- 根拠: mcs/views/local_chat/change_worklist.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 「今日」の再読み込み中に届いた回答と下書きの保存結果を反映

- 作業を確認している間に再評価の一時保存が終わっても、元の記録が同じなら、続けて追記を一時保存できます。
- 元の作業が変わった場合や確認できなかった場合、追記は一時保存されません。元の入力を確認し、不要なら破棄できます。
- 根拠: mcs/views/local_chat/change_worklist.js、mcs/views/local_chat/pharmacy_receipts.js、mcs/views/local_chat/editor_drafts.js、tests/views/local_chat_dom/suites/change_worklist.js

#### 訪問メモから複数の発言を選び、原文と使い道を照合

- 引用済みの部分をまたいで原文を表示しません。日付や訂正理由を確認する必要があるときは、該当する発言を開いて入力欄へ移動できます。
- 根拠: mcs/views/local_chat/pharmacy_hearings.js、mcs/views/local_chat/pharmacy_hearings.css、tests/views/local_chat_dom/suites/rx_hearings.js

#### 一度の聞き取りから、話者や時期の異なる内容を選んで記録

- 元の記録の番号、版、欄、選んだ範囲を保存します。聞き取りの記録には原文を複製せず、表示するときに元の記録と照合します。
- 複数の箇所をまとめて保存するときに、元の記録と照合できない箇所が一つでもあると、選んだ分はすべて未保存のままです。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/homecare/pharmacy/migrations/0057_hearing_facts.sql

#### 訂正・撤回した発言を選び直したときに利用制限を維持

- 同じ原文の範囲でも話者や発言日が異なる場合は、別の発言として記録できます。
- 訂正前の内容に戻す場合は、現在の記録から訂正してください。過去の版と同じ内容を別の記録として登録する操作は止めます。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/homecare/pharmacy/pharmacy_wishes.py

#### 訪問メモの保存中に、使い道の入力が消える問題を修正

- 送信後に書き直したメモは未保存のまま残ります。保存結果を確認する前に入力が元の内容に戻っても、確認は続きます。
- 根拠: mcs/views/local_chat/visit_memos.js、mcs/views/local_chat/pharmacy_hearings.js、tests/views/local_chat_dom/suites/rx_hearings.js

#### 訪問中に保存したメモから、必要な言葉だけを選択

- 同じ訪問の記録から一度に50か所まで選べます。使い道を選ばずに保存した箇所は「閲覧のみ」と表示します。
- 保存済みのメモが変わった場合は、最新のメモを確認してから使う箇所を選び直してください。
- 根拠: mcs/views/local_chat/pharmacy_hearings.js、mcs/views/local_chat/pharmacy_hearings.css、mcs/views/local_chat/visit_memos.js

#### 本人の呼び名を変えても聞き取りの利用制限を維持

- 話者と発言の対象者のどちらについても、本人の呼び名の有無や表記だけでは別人と判断しません。
- 内容が同じ再送は元の記録を返します。別の家族の発言や別の日の発言は区別します。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/homecare/pharmacy/pharmacy_wishes.py

#### 聞き取りの話者と対象者を選び、利用を許可する範囲を確認

- 文の一部だけを使うときは「原文から一部分を選ぶ」を開きます。編集中の訪問メモは開いたままにします。
- 続柄・呼び名は、家族や職員などを選んだときや、すでに入力があるときに表示します。本人の場合も必要に応じて入力できます。
- 同じ画面で入力を再開するときは「未保存の入力に戻る」から移動できます。保存結果が分からないときは結果を確認するボタンに戻れます。
- 根拠: #1589、mcs/views/local_chat/pharmacy_hearings.js、mcs/views/local_chat/pharmacy_hearings.css

#### 聞き取りを訂正するときに、使い道の変更を確認

- 元の記録の版と引用範囲が一致するときだけ、現在の職員が選べる用途を引き継ぎます。新規登録や追記では用途を引き継ぎません。
- どの用途も選ばずに保存すると閲覧のみになります。訂正前の使い道を照合できないときは、確認画面にその旨を表示します。
- 根拠: mcs/views/local_chat/pharmacy_hearings.js

#### 聞き取りを選び直したときの重複と保存結果の取り違えを防止

- 訂正した発言を選び直すときは、元の記録の版、範囲、話者、対象、時期などを照合します。同じ発言の使い道を変える場合は「使い道を訂正」を選んでください。
- 反映結果は操作番号、患者、訪問と発言の版、引用範囲、反映先の欄や宛先と照合します。一致しない結果で入力を消しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/views/local_chat/pharmacy_hearings.js、mcs/views/local_chat/pharmacy_reuse.js

#### 訪問記録の引用を新しい聞き取りとして登録する操作を防止

- 引用と自分で書いた内容が同じ文にあるときは、引用の前後を別々に選べます。全文が引用のときも原文を確認できます。
- 保存結果を確かめたときに、選んだ範囲が引用と重なっていたら、外す箇所を知らせます。他の箇所の入力は残ります。
- 根拠: #1589、mcs/views/local_chat/pharmacy_hearings.js、tests/views/local_chat_dom/suites/rx_hearings.js

#### 適用開始日を修正したときに終了日のエラー表示が残る問題を修正

- 複数の箇所を選んでいる場合も、修正した箇所のエラーだけを解除し、他の箇所のエラーや入力途中（不正な日付）のエラーは残します。
- 根拠: mcs/views/local_chat/record_forms.js、tests/views/local_chat_dom/suites/rx_hearings.js

#### 訪問記録から聞き取りを登録し直しても共有範囲が広がらないようにしました

- 引用に付けた内部の加筆も保護します。重ならない箇所は引き続き記録から選べます。
- すでに重ねて登録した発言は元の記録を残し、新たな転記には使いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_spans.py、mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/homecare/pharmacy/pharmacy_hearing_evidence.py

#### その日の服薬支援と薬ごとの使用状況を確認

- 前日・翌日へ移動すると日付と曜日が切り替わります。担当者の横にある「根拠」は、期間や出所を確認するための項目です。
- 分担の変更を訂正したり取り消したりする前に、変更理由と元の分担を確かめられます。
- 持参だけを記録しても、実際に使用したかどうかは未確認のままです。「生活と服薬」で持参の記録を開くと、誰が何を確認したかを読み返せます。
- 根拠: mcs/views/local_chat/pharmacy_life.js、mcs/views/local_chat/pharmacy_life_timeline.js、mcs/views/local_chat/pharmacy_life.css

#### 通所休業や家族不在を指定した日の分担に反映

- 「この日だけ変更」で変更内容と理由・出所を入力し、決定状況を「予定」か「確定」から選びます。変更を取り消すときは、取消理由を入力してください。
- 根拠: mcs/homecare/pharmacy/pharmacy_life.py、mcs/views/local_chat/pharmacy_life.js

#### 分担の期間を閉じた後も、期間内の通所休業を反映

- 休業の取消は元の分担の版に対して記録します。別の役割や支援者を登録しても、以前の分担に対する休業は引き継ぎません。
- 根拠: mcs/homecare/pharmacy/pharmacy_life.py、mcs/views/local_chat/pharmacy_life.js

#### 外部予定の変更後は、元の曜日の担当を未確認と表示

- 元の記録が「支援なし」の場合も、支援の有無を確認するように表示します。新しい曜日には分担を自動で移しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_life.py、mcs/views/local_chat/pharmacy_life.js

#### 生活場面ごとに服薬を支える人と役割を記録

- 「分担を追加」で生活場面と役割を選びます。1日だけの分担は開始日と終了日を同じ日にします。担当が決まっていないときは「担当未確認」を選びます。支援を受けないときは担当と役割の両方で「支援なし」を選んでください。
- 根拠: mcs/homecare/pharmacy/pharmacy_life.py、mcs/views/local_chat/pharmacy_life.js

#### 患者の状態をいつ、どこまで確認したかを記録

- 再取得や再解析では確認日時を更新しません。原文を訂正した場合は新版を改めて確認します。患者の登録内容や正式な記録は変更しません。
- 根拠: mcs/views/patient_state_sources.py、mcs/homecare/pharmacy/pharmacy_state_review.py、mcs/views/local_chat/pharmacy_state.js

#### 担当の変更と薬ごとの確認を「普段と今回」に反映

- 照合した投稿が削除され、手元の薬の記録だけが残った場合は、訪問前の概要にも再確認が必要な記録を残します。削除された投稿の本文や整理理由は表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_review.py、mcs/homecare/pharmacy/pharmacy_state_rechecks.py

#### 支援の変更で見直す内容を理由ごとに確認

- 取り消した予定は対象から外れます。予定日を過ぎても、実施を確認したことにはしません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_rechecks.py、mcs/views/local_chat/pharmacy_state.js

#### 同じカルテの連携をやり直したときに古い確認を引き継がないよう修正

- 連携の変更はカルテ単位で確認します。閲覧できない部屋の名前や内容は表示しません。
- 根拠: mcs/homecare/core/homecare_links.py、mcs/homecare/pharmacy/pharmacy_state_review.py

#### 投稿の訂正後に別の薬へ再確認の理由が移る問題を修正

- 訂正前後の投稿や添付資料で同じ項目の記録がそれぞれ1件だけなら、文言が変わっても再確認の理由を残します。確認結果は引き継ぎません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_rechecks.py

#### 「普段と今回」で観察期間と添付資料の原文を確認できます

- 解析で観察を見つけた時点と概要を作成した時点を分けて表示します。時点が分からないときは「不明」と表示します。
- 退院や再入院に伴う見直しには、根拠になった退院照合の番号と版を示します。以前に整理した比較先が見つからない場合も、再確認を促します。
- 一覧の表示時に、投稿の本文と引用をまとめて照合します。原文を開くときは、患者と部屋の対応、閲覧範囲、原資料の版を再確認します。
- 根拠: mcs/views/local_chat/pharmacy_state.js、mcs/views/patient_state_sources.py、mcs/homecare/pharmacy/pharmacy_state_review.py、mcs/views/read_model.py、mcs/views/local_chat/panels.js、mcs/views/local_chat_view.py

#### 投稿の訂正後も支援の変更と通所休業の確認理由を保持

- 同じ日に時刻が不明な観察があり、順番を決められない場合は普段との比較を保留します。
- 使っていない部屋の閲覧権限が変わっても、選んだ根拠をすべて閲覧できれば、普段の基準とその履歴を引き続き確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_rechecks.py、mcs/homecare/pharmacy/pharmacy_state_baselines.py、mcs/homecare/pharmacy/pharmacy_state_changes.py

#### 患者票と訪問前の確認で普段からの変化を先に表示

- 残りの観察は件数を確認して開けます。取得できない資料を0件や変化なしとして扱いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_changes.py、mcs/views/local_chat/pharmacy_state.js

#### 退院をまたぐ観察と退院後の普段を区別

- 対象期間の入力が空欄でも、元の記録にある観察開始日を確かめます。今回の観察が基準の期間から外れる場合は、期間が違うことを表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_changes.py

#### 療養期間をまたぐ観察と日付不明の報告を区別

- 基準を選ぶときは、観察の開始日から終了日までが療養期間に収まることを確認してください。以前に選んだ観察が期間をまたぐ場合も、基準の再確認を促します。
- 観察日が空欄のまま食事量を確認しても、以前の値を使って「普段と同じ」とは表示しません。観察日を補うと、時点や条件を照合して比較し直します。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_baselines.py、mcs/homecare/pharmacy/pharmacy_state_changes.py

#### 観察の順番が分からない同日の記録は比較を保留

- 異なる時刻が明記された同日の記録は引き続き選べます。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_baselines.py、mcs/homecare/pharmacy/pharmacy_state_changes.py

#### 普段との差と、誰がいつ確認したかを一覧に表示

- 再確認が必要な記録を履歴から分け、訪問前の概要にも表示します。観察日が分からず比較できないときは、その記録を今回の値とせず、根拠として示します。
- 「手元を確認」では、薬の対象期間と確認日時、職員の現認と家族などからの申告を区別します。訪問日の変更や薬の記録の変更で再確認が必要なときは、変更前の記録に理由を示します。
- 担当が外れたため原文の取得や確認の保存が拒否された場合は、開いていた患者の観察内容と入力欄を画面から消します。
- 根拠: mcs/views/local_chat/pharmacy_state.js、mcs/views/local_chat/pharmacy_state.css、mcs/views/local_chat/pharmacy_home_observations.js

#### 普段の状態を期間と条件を指定して選択

- 単発の観察や転載を重ねて基準にすることはできません。入院や関係する支援の変更、根拠の訂正時は以前の基準をそのまま使いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_baselines.py、mcs/views/local_chat/pharmacy_state.js

#### 服薬場所が複数ある日の分担と、日をまたぐ使用報告を区別

- 処方の訂正後も、未確認の欄から持参などの記録を訂正・取消できます。新しい処方に付け替えず、元の版と訂正・取消の履歴を残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_life_timeline.py、mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/views/local_chat/pharmacy_life_timeline.js

#### 生活と服薬・曜日別の分担の余白を圧縮し情報を効率配置

- 編集フォームや詳細を開いた項目は自動で全幅に広がります。
- PCの操作部品高さは共通トークン（--control）に揃え、狭幅・タッチ操作では44pxを維持します。
- 表示する情報・根拠・未確認の区別・操作順・読取り回数は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_life.css、mcs/views/local_chat/pharmacy_life_timeline.js、mcs/views/local_chat/pharmacy_life.js

#### 薬の持参や介助と実際の使用を分けて確認

- 「生活と服薬」で定時の薬に使用回を結び付けるときは、同じ処方の同じ行で、直接確認した使用日が分かる記録を選びます。頓用薬や使用日が不明な記録は選べません。
- 根拠: mcs/homecare/pharmacy/pharmacy_life_timeline.py、mcs/views/local_chat/pharmacy_life_timeline.js

#### 生活と服薬で未確認記録への往復導線と操作後のフォーカス復帰を追加

- 変更前（stale）や別版の記録は処方行の未確認件数には含めず、未確認記録は使用回数にも加えません。
- 通常表示のAPI読取り回数と送信条件は変わりません。
- 曜日別の分担でも、日付移動後のフォーカス復帰と他フォーム編集中の更新保留案内を追加しました。
- 根拠: mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_life.js、mcs/views/local_chat/pharmacy_life_timeline.js、mcs/views/local_chat/pharmacy_life.css、tests/views/local_chat_dom/suites/pharmacy_life_timeline.js、tests/views/local_chat_dom/suites/pharmacy_life.js

#### 食事や就寝の場面ごとに処方と分担を表示

- 「生活と服薬」で日付と場面を選ぶと、その日の分担と処方を絞り込めます。該当する分担が見つからないときは「時刻・担当未確認」と表示します。
- 根拠: mcs/views/local_chat/pharmacy_life_timeline.js、mcs/homecare/pharmacy/pharmacy_life_timeline.py

#### 本人の希望と目標を課題・計画・使用回から確認

- 提案後の確認では、元の訪問の訂正によって確認が失効した申し送りも再び選べます。
- 根拠: mcs/homecare/pharmacy/pharmacy_goals.py、mcs/views/local_chat/pharmacy_goals.js、mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 希望の原文を選び直したときに、前の発言の要約と共有先を引き継がない

- 希望の変更や撤回を始めるときに、元の聞き取りが有効か確認します。撤回後に元の記録を訂正した場合も、発言を伏せて撤回済みと表示します。
- 新たな共有先は復元後に選び直してください。許可済みの用途を外した操作は下書きから復元できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_wishes.py、mcs/views/local_chat/pharmacy_wishes.js、tests/homecare/test_pharmacy_wishes.py、tests/views/local_chat_dom/suites/rx_wishes.js

#### 本人と家族の希望を発言者と聞き方で見分けやすく

- 広い画面では対象、発言日と発言者、原文を横に並べ、狭い画面では日付の途中で改行せずに表示します。
- 詳細を開いても原文は重複しません。入力時には選んだ原文の対象と発言者を確認できます。共有範囲や記録の確定条件は従来どおりです。
- 根拠: mcs/views/local_chat/pharmacy_wishes.js、mcs/views/local_chat/pharmacy_interventions.css、tests/views/local_chat_dom/suites/rx_wishes.js

#### 希望の読込みを途中で閉じた後も、原記録の失効を表示に反映

- 閉じていた行の開閉状態は保ちます。入力中のフォームがある場合は内容を保護して再表示を保留します。
- 根拠: mcs/views/local_chat/pharmacy_wishes.js、tests/views/local_chat_dom/suites/rx_wishes.js

#### 患者情報に登録した希望を参照できるように修正

- 一覧には、患者情報への利用が許可された聞き取りに基づく希望が表示されます。撤回した希望や有効期間を過ぎた希望は一覧から外れます。
- 根拠: mcs/homecare/pharmacy/pharmacy_wishes.py

#### 同じ希望の変更と撤回が重なったときに古い発言を残さない

- 入力せずに閉じた欄は開くたびに原記録を確認します。入力中の欄は閉じても内容を保ちます。
- 根拠: mcs/views/local_chat/pharmacy_wishes.js、tests/views/local_chat_dom/suites/rx_wishes.js

#### 本人と家族の希望を別々に確認

- 「本人と家族の希望」で「希望を記録」を選び、元の聞き取りと希望の使い道を選びます。
- 希望を変更・撤回するときは理由を記入します。以前の内容は「希望と聞き取りの履歴を開く」から確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_wishes.py、mcs/views/local_chat/pharmacy_wishes.js

#### 申し送りの確認をやり直すときの二度押しを解消

- 画面の自動更新と重なった場合や、読み込みに失敗して「もう一度読み込む」を押した場合も、同じ項目の更新ボタンを押し直す必要はありません。
- 別の項目や、その後の保存で再び結果が分からなくなった項目は、個別に確認が必要です。
- 根拠: #1595、mcs/views/local_chat/visit_run.js、tests/views/local_chat_dom/suites/visit_run.js

#### 訪問中の申し送りを更新した後も保存結果を表示

- 保存結果が分からないときや、他の人の更新と重なったときは、その項目に再び印を付ける前に「申し送りの表示を更新する」で最新の状態を確認してください。
- 一覧から項目が消えただけでは、自分の記録が保存されたとは表示しません。
- 根拠: #1595、mcs/views/local_chat/visit_run.js、tests/views/local_chat_dom/suites/visit_run.js

#### 申し送りの保存中に画面へ戻ったときも確認状況を更新

- 担当薬剤師用の確認欄がない画面で、保存中に何度戻っても、最後の保存が終わってから一度だけ申し送りを取得します。通常の保存だけでは再取得しません。
- 別の患者や職員に切り替わった場合は、元の画面の申し送りを再取得しません。入力途中の内容はそのまま残ります。
- 根拠: #1595、mcs/views/local_chat/visit_run.js、tests/views/local_chat_dom/suites/visit_run.js

#### 申し送りの確認を案内する共通画面の表現を修正

- 確認に必要な資格や権限、範囲ごとの確認手順は変わりません。
- 根拠: #1595、mcs/views/local_chat/patient_visits.js

#### 訪問の順序が後から分かった場合も、申し送り全体の確認を記録できます

- すべての範囲で有効な確認がそろった場合にだけ、全体を確認する操作を表示します。
- 保存前の読取りで根拠が変わっていた場合は記録を中止します。
- 根拠: mcs/views/local_chat/pharmacy_onsite_checks.js

#### 訪問直前の返事を確認し、聞けなかった用件を申し送りに残す

- 現物や同席者の確認は、電話で返事があっても残ります。伝聞、一部の回答、未採用の投稿候補は確認済みになりません。取り消された通話の回答は表示から外れます。
- 聞けなかったことや別の方法で確かめることを、理由とともに申し送りへ残せます。保存前に別の端末から回答があった場合は、変更を表示して入力を残します。
- 根拠: #1595、mcs/homecare/pharmacy/pharmacy_onsite_answers.py、mcs/views/local_chat/pharmacy_onsite_checks.js、tests/homecare/test_pharmacy_onsite_checks.py

#### 同じ日に再訪した後も、訪問の履歴から使用回ごとに確認

- 複数の使用回を一括で確認済みにはできません。確認結果を保存すると申し送りを読み直し、まだ確かめていない用件を残します。
- 訪問の実績を編集中で順序を判断できない場合は、実績を保存してから確認してください。
- 根拠: #927、#1595、mcs/views/local_chat/patient_visits.js、tests/views/local_chat_dom/suites/visits.js

#### 訪問を完了しても使用回ごとの確認を残し、実績を訂正したら該当分を再確認

- 同じ申し送りを複数の訪問に分けて確認したときは、どの訪問でどの使用回を確認したかを記録します。訪問を取り消したときも、別の訪問で確認した分は残ります。
- 再確認した分は、新しい確認記録に基づいて扱います。以前の訪問実績を元の時刻に戻しても、古い確認結果は復活しません。
- 暗号化バックアップ（v3）の検証・復元時に、申し送りと使用回ごとの確認を結ぶ記録の件数も照合します。
- 根拠: #1595、mcs/homecare/pharmacy/migrations/0074_onsite_mark_checks.sql、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、tests/homecare/test_pharmacy_onsite_checks.py、mcs/homecare/pharmacy/pharmacy_tables.py、tests/ops/test_mcs_backup_homecare.py

#### 訪問前に現地で確かめることと電話で聞けることを整理

- 本人に聞く場所が未定の用件と、確認方法が未定の用件も残します。同じ薬でも使用した回や保管場所が違えば、別々に確かめられます。
- 資料を取得できないときはその種類を表示します。担当や訪問、元の記録が変わったときは、古い画面からの保存を止めます。
- 根拠: #1595、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、mcs/views/local_chat/pharmacy_onsite_checks.js、tests/homecare/test_pharmacy_onsite_checks.py

#### 訪問の書類作業を更新した後も、申し送りと再評価の確認方法を保持

- 同じ訪問で担当者と根拠が変わっていない場合に限り、直近の指定を引き継ぎます。訪問時刻や根拠の変更があった場合は、前の指定を使いません。更新前に開いていた画面では、最新の内容を確かめてから記録してください。
- 根拠: mcs/homecare/pharmacy/pharmacy_onsite_checks.py、mcs/homecare/pharmacy/pharmacy_onsite_sources.py、tests/homecare/test_pharmacy_onsite_completion.py

#### 複数の訪問で確認した申し送りを、実績の順序に合わせて完了

- 先の訪問が翌日に及び、終了が次の訪問の開始と同時か、それより遅い場合も再確認が必要です。
- 書類回収などを記録してから訪問を完了しても、先に確認した回の結果は同じ訪問と次の訪問に残ります。更新前の記録で変更の経緯を確かめられない場合は、再確認が必要です。
- 根拠: #927、#1595、#435、mcs/homecare/pharmacy/migrations/0075_onsite_visit_order.sql、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、mcs/homecare/pharmacy/pharmacy_onsite_answers.py、mcs/homecare/pharmacy/pharmacy_visit_tasks.py、tests/homecare/test_pharmacy_onsite_completion.py

#### 再訪前に確認方法を決めた場合も、先の訪問で確認した使用回を反映

- 再訪で昼の確認方法を先に決めていても、その後、同じ方法と条件で昼の確認を済ませた場合は、再び質問する必要はありません。同席の条件が違う場合や、確認後に方法を指定し直した場合は、未確認のまま残ります。
- 訪問の実績を訂正したり、確認を取り消したりすると、該当する使用回は再確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_onsite_checks.py、tests/homecare/test_pharmacy_onsite_completion.py

#### 訪問を終えても、確認した使用回と未確認の使用回を区別

- 訪問の完了後に実績が変わったときは、以前の回答で未確認の用件を閉じません。
- 根拠: #1595、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、mcs/views/local_chat/pharmacy_onsite_checks.js

#### 同じ申し送りで確認する薬の使用回が複数あるときは、残りを次の訪問に引き継ぐ

- 前の訪問を取り消した場合や、根拠が変わった場合は、古い確認結果で残りの用件を閉じません。
- 根拠: #1595、mcs/homecare/core/homecare_carryovers.py、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、tests/homecare/test_pharmacy_onsite_checks.py

#### 訪問から支援状況の原文を開く際も担当範囲を確認します

- 支援状況の読取りに訪問を開いた職員と閲覧範囲を指定します。
- 閲覧が拒否された後に先の読取り結果が届いても、本文や確認欄を表示し直しません。
- 根拠: mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/pharmacy_state.js

#### 訪問の用件を再取得できないときも未確認の申し送りを表示

- 閲覧権限がなくなった場合は、前に取得した申し送りの内容や件数を表示しません。
- 根拠: #1595、mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/visit_run.js

#### 訪問中に戻ったときに申し送りの確認状況を更新します

- 最初の読取り中に完了した申し送りも、最新の確認一覧と照合します。
- 訪問前の主要情報は、同じ操作者と閲覧範囲で同じ訪問の同じ版を読み込んでいる間だけ共有します。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/pharmacy_previsit.js

#### 訪問前と訪問中の原文を、閲覧範囲や記録の変更に合わせて非表示に

- 支援予定の取り消しなどで記録が変わると、同じ一覧にある古い原文と抜粋を閉じます。後から届いた古い抜粋は表示しません。
- 引き続き閲覧できる場合は、入力中の確認内容を残したまま、原文を開き直せます。
- 根拠: mcs/views/local_chat/pharmacy_state.js、mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/patient_sheet.js、tests/views/local_chat_dom/suites/pharmacy_state.js、tests/views/local_chat_dom/suites/rx_onsite_checks.js

#### 訪問中の画面に戻ったときに申し送りを更新

- 画面を再び表示したときや通信が戻ったときも確認します。入力途中の実施時刻は残り、申し送りを読み込むだけで確認済みにはなりません。
- 取得できなかったときは、未確認の項目がないとは表示しません。「もう一度読み込む」で更新できます。
- 根拠: #1595、mcs/views/local_chat/visit_run.js、tests/views/local_chat_dom/suites/visit_run.js

#### 訪問前と訪問中に支援状況の古い原文が残る問題を修正

- 変更前の原文や抜粋が遅れて届いても、画面には戻りません。
- 根拠: mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/pharmacy_state.js、mcs/views/local_chat/pharmacy_onsite_checks.js

#### 訪問での確認を保存する際や画面に戻った際に、権限と申し送りの状態を反映

- 訪問前の確認で未解決の申し送りが増減した場合は、元の一覧を読み直して件数を更新します。取得できない場合は、確認が終わったとは判断しません。
- 根拠: #1595、mcs/views/local_chat/pharmacy_onsite_checks.js、mcs/views/local_chat/patient_sheet.js、tests/views/local_chat_dom/suites/rx_onsite_checks.js

#### 薬の変更理由を当時の処方行と根拠に結ぶ

- 現在の処方行で「変更理由を追加」を選びます。訪問や照会を根拠にする場合は、先に年表の「変化のあった回」でその記録を結び付けます。
- 「この処方の旧版の理由と経過（全行）」では、旧版の処方行に結び付いた変更理由と実施確認・再評価の記録をまとめて確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_reasons.py、mcs/homecare/pharmacy/pharmacy_change_causes.py、mcs/views/local_chat/pharmacy_change_reasons.js

#### 薬の変更理由で用法の補足を表示し、閲覧を拒否されたときは関連する表示を閉じる

- 処方の選択肢、保存前の確認、記録した理由の表示に、処方履歴と同じ用法の補足を使います。用法を読み取れない場合は、そのことを明示します。
- 閲覧を拒否された後に別の明細の読み込みが終わっても、閉じた画面に原文や処方を表示しません。
- 根拠: mcs/views/local_chat/pharmacy_change_reasons.js、mcs/views/local_chat/pharmacy_change_impact.js、mcs/homecare/pharmacy/pharmacy_change_reasons.py

#### 薬の変更理由と変更前後の処方を比較しやすく

- 回答や訪問メモなどの原文を同じ場所で開けます。「変更理由に戻る」かEscキーで原文を閉じると、元の見出しに戻ります。
- 「処方の変更で見直す箇所」では、表示幅に余裕があるときは当時の処方と現在の処方を左右に並べます。狭い画面では当時の処方から順に縦に並べ、どちらにも版番号を表示します。
- 根拠: mcs/views/local_chat/pharmacy_change_reasons.js、mcs/views/local_chat/pharmacy_change_impact.js

#### 訂正前の処方に記録した変更理由を撤回

- 撤回には理由の入力と確認が必要です。現在の処方やほかの変更理由は書き換えません。
- 変更前後のどちらかの処方が患者の取り違えで取り消されている場合は、撤回を受け付けません。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_reasons.py、mcs/views/local_chat/pharmacy_change_reasons.js

#### 発言の共有先を見直すときに、自動転記された報告書も確認できるように

- 訪問の「聞き取りを使った欄と宛先を確認」で、訪問記録からの自動転記と自分で選んだ引用を区別できます。旧様式の報告も確認できます。
- 訂正前の報告書は当時の宛先と確定版、提供日を確認できます。一覧を開いても、報告書の内容や提供履歴は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_reuse_impacts.py、mcs/views/local_chat/pharmacy_reuse.js

#### 報告書に使った発言を当時の訪問記録で照合します

- 同じ欄の別の文や、撤回の操作自体を、報告書に使った発言として数えないようにしました。
- 訪問記録を後から訂正しても、確定した報告書の本文と発行記録は書き換えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/pharmacy_visit_report.py

#### 文書の印刷直前に共有範囲と確定版を再確認

- プレビューの「印刷する」を押すと、表示中の職員、患者の範囲、文書の版、宛先と点検結果を再確認します。確認できなければプレビューを閉じます。既存の出力記録は残り、再確認では記録を追加しません。
- プレビューで印刷のショートカットを使った場合も同じ点検を行います。ブラウザーのメニューから直接印刷しようとすると、本文を隠して操作方法を表示します。
- 根拠: mcs/homecare/core/homecare_document_routes.py、tests/homecare/test_pharmacy_hearing_delivery.py、mcs/views/local_chat/document_delivery.js、mcs/views/local_chat/document_review.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_report_outputs.js

#### 撤回した発言が残る訪問記録を薬歴に写す前に再確認

- 画面を開いたあとに別の職員が発言を訂正した場合も、確定や出力の時点で元の記録と照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_chart_copy.py

#### 原文と引用箇所、加筆後の内容を欄ごとに比較

- 「使う欄」を選ぶと、欄にある内容、引用する部分、職員の加筆を保存前に確認できます。引用や加筆を始めると、選択を取り消すまで別の欄に切り替えられません。
- 同じ発言を別の宛先にも使う場合は、宛先ごとに引用範囲を選び直します。
- 根拠: mcs/views/local_chat/pharmacy_reuse.js、mcs/views/local_chat/pharmacy_hearings.js

#### 報告書の訂正を取り消したときに引用の位置を復元

- 取り消した下書きで外した引用は、確定版の本文と同じ位置に戻ります。
- 取り消した下書きにだけ追加した引用は、次の訂正で選び直せます。過去の確定版や操作履歴はそのまま残ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_spans.py、tests/homecare/test_pharmacy_hearing_correction.py

#### 聞き取りを引用する欄と宛先、保存で変わる内容を明示

- 報告書に使う場合は、選んだ宛先の下書きにだけ追記し、送信しません。引用範囲と加筆を確認してから保存します。
- 未保存の入力や結果の確認が必要な記録には、見出しにもその状態を示します。保存後に「元の記録に戻る」を選ぶと、同じ版の記録があればその見出しに戻ります。
- 根拠: #1597、mcs/views/local_chat/pharmacy_reuse.js、mcs/views/local_chat/pharmacy_hearings.js

#### 訪問記録や報告書の下書きから、選んだ引用だけを外せます

- 聞き取りを使った欄で「この引用を外す」を押し、変更後の内容を確認してから保存します。保存前なら選択を取り消せます。同じ欄をさらに書き直す場合は、先に引用を外して保存してください。
- 報告書を書き換え、元の引用が残っていないと確認できた場合は「本文を残して関連を外す」を選べます。同じ欄で引用の削除も行うときは、分けて保存してください。
- 元の引用が残っていて範囲を特定できない場合は、元の記録と見比べるよう案内します。
- 根拠: mcs/views/local_chat/pharmacy_reuse.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/document_editor.js、mcs/views/local_chat/document_review.js

#### 訂正や撤回が影響する欄と報告先を確認

- 元の発言の番号と版、引用した文字の範囲、反映先の版を表示します。報告書は同じ版・欄・宛先に関係する聞き取りと処方の変更理由をまとめて確認できます。
- 元のメモの全文を残して別の行に追記しただけなら、すでに使った箇所の見直しは求めません。途中の版で元の文が変わった場合は再確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_reuse_impacts.py、mcs/views/local_chat/pharmacy_reuse.js、mcs/views/local_chat/document_review.js

#### 半角の句点を改行に変えても、非共有の発言を報告書から除外

- 発言の登録前に確定した報告書にも同じ発言が残っている場合は、共有を許可していない宛先への再出力を止めます。
- 開発版で下書きから登録した発言の原文を確認できない場合は、該当する欄全体を自動転記から外します。他の欄には影響しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_origins.py

#### 聞き取りの反映先を開き直したときに保存結果を再確認

- 同じ職員、閲覧範囲、患者、訪問と発言の版で照会します。権限が変わったときに前の加筆を表示しません。
- 台帳に保存結果がなく、元の記録と反映先を再確認できた場合だけ、同じ操作番号と内容で再送を選べます。
- 根拠: mcs/views/local_chat/pharmacy_reuse.js

#### 報告書で書き換えた引用を確定前に見直す

- 元の引用が欄に残っていなければ、書き換えた内容を確認し、該当する発言との関連だけを外せます。原文が別の位置に残るときは、先に本文を見直してください。
- 根拠: mcs/homecare/core/homecare_documents.py、mcs/homecare/pharmacy/pharmacy_hearing_spans.py

#### 聞き取りの反映結果を欄ごとに確認して再開

- 「保存結果を確認する」で台帳を照会し、結果がまだ分からない場合に限り、同じ操作番号で同じ内容を再送できます。
- 保存と見送りは欄ごとに履歴に残ります。見送った場合、反映先の内容は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_reuse_writes.py、mcs/views/local_chat/pharmacy_reuse.js、mcs/views/local_chat/pharmacy_record_checklist.js

#### 共有許可を撤回した引用が残る報告書の出力を停止

- 一括印刷に対象の報告書が含まれると、全件の出力を取り消します。引用を含まない宛先の報告書は個別に印刷できます。
- 以前の確定版と提供履歴は残ります。提供記録に誤りがあれば、引き続き打ち消せます。
- 根拠: mcs/homecare/core/homecare_document_review.py、mcs/homecare/core/homecare_document_delivery.py、mcs/homecare/pharmacy/pharmacy_hearing_evidence.py

#### 内部向けの加筆を直しても報告書に必要な相談内容を残す

- 引用を外したときは、残した引用の位置と根拠を記録します。同じ文面の引用が複数ある場合は、どれを外すか選んでから保存します。
- 報告書の下書きを作り直しても、宛先ごとに選んだほかの引用と職員が書き足した内容は残ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_spans.py、mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/core/homecare_documents.py

#### 訪問の更新後に事務職員も聞き取りの保存結果を確認できるように修正

- 操作番号に対応する保存記録がなく、訪問の更新で以前の操作を受け付けられなくなった場合に、未保存と表示します。訪問が同じ版のままなら、記録がないだけで未保存と判断しません。
- 他の職員の保存結果は照会できません。以前の入力は自動で再送しません。
- 根拠: #1597、mcs/homecare/pharmacy/pharmacy_reuse.py、tests/homecare/test_pharmacy_reuse.py、tests/views/local_chat_dom/suites/rx_reuse.js

#### 聞き取った内容を使える欄と宛先を確認

- 計画は下書きの方針・管理方法・指導内容が対象です。発言の適用期間は計画の開始日で照合し、開始日が未入力なら拠点の当日を使います。
- 医師やケアマネへの報告には、同じ訪問の確定記録と照合できる範囲を使えます。反映先は、下書きまたは訂正中の報告書の「一番伝えたいこと」です。
- 根拠: mcs/homecare/pharmacy/pharmacy_reuse.py、mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/migrations/0066_hearing_uses.sql

#### 訪問の更新後も、保存されなかった引用の使い道を選び直せるように修正

- 選び直すときは、最新の訪問で使える欄と保存履歴を読み込みます。宛先や加筆は引き継ぎません。同じ欄に保存済みの引用は重ねて追加しません。
- 訪問の更新前に保存済みだった場合は、その結果を表示します。更新前の操作の結果が分からない間は再確認を案内します。
- 根拠: #1597、mcs/homecare/pharmacy/pharmacy_reuse.py、mcs/views/local_chat/pharmacy_reuse.js

#### 訪問メモの発言を報告書へ自動で写さないようにしました

- 同じ訪問に残る引用は、元のメモの内容と登録範囲を使って照合します。発言の撤回後も保護し、訪問記録からの重複登録を防ぎます。
- 保存済みの報告書に引用が残る場合は再出力を止め、当時の版と宛先を表示します。すでに提供した内容は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_origins.py、mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/pharmacy_hearings.py

#### 発言を選び直しても、共有できない部分を引用候補から除外

- 同じ原文で選んだ範囲の一部だけが重なる場合は、共有できる部分を選べます。本人の呼び名を変えても制限は残ります。
- 発言者や発言日が異なる記録と、同じ文が原文の別の位置にある場合は、それぞれの共有先を確認します。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearings.py、mcs/homecare/pharmacy/pharmacy_wishes.py、mcs/homecare/pharmacy/pharmacy_reuse.py

#### 記録や報告書から外す引用を保存時に確認します

- 訪問記録の下書き、確定後の訂正、報告書の下書きは、これまでと同じ操作と権限で保存します。
- 記録の版が変わったときや、選択した引用と本文の変更が合わないときは保存を止めます。
- 根拠: mcs/homecare/core/homecare_document_routes.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_hearing_spans.py

#### 訪問記録から登録した発言の共有先を報告書にも反映

- 発言を登録する前の報告書も、共有できない発言が残る場合は確定、印刷、PDF保存、提供の記録、薬歴への転記の記録を止めます。共有できる宛先の報告書は個別に出力できます。
- 発言を訂正したり共有を取り消したりしても、元の文が再び自動で入ることはありません。訪問記録の訂正で発言の範囲を特定できない場合は、その欄を自動転記から外します。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_evidence.py、mcs/homecare/pharmacy/pharmacy_visit_report.py、mcs/homecare/pharmacy/pharmacy_records_reports.py

#### 訪問を更新した後も聞き取りの保存結果を確認

- 訪問の版が変わったときは保存結果だけを照会します。以前の加筆は表示せず、再送もできません。
- 保存結果が不明なときは再度照会できます。職員や閲覧範囲、患者、訪問日、発言の版が変わった場合は以前の操作を引き継ぎません。
- 根拠: mcs/views/local_chat/pharmacy_reuse.js

#### 同じ薬の使用回と評価の基準日を区別

- 未評価の使用回に確認予定日があると、「今日」の候補からその回を開けます。複数回のうちどの使用回かを指定しなかった評価は、個別の使用回の評価には数えません。
- 「自分の介入」の集計と明細は、基準日までの評価から、訂正を反映した版を同じ条件で選びます。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/homecare/pharmacy/pharmacy_round_summary.py、mcs/views/local_chat/pharmacy_outcomes.js

#### 再評価の対象薬を明記し、更新の前後で異なる評価や確認日の表示を保留

- 保存結果が分からず再照会したときに「生活と服薬」と「症状と頓用」で評価の版が異なれば、両方の表示を保留します。別の欄に入力が残っている場合は、閉じていてもその内容を残して再表示を案内します。
- 再評価や介入回の保存中に欄を閉じても、閲覧権限がないと分かれば、関連する表示と入力欄を画面から取り除きます。担当者や患者を切り替えた後の画面に、以前の操作の結果は反映しません。
- 根拠: mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/pharmacy_rounds.js、tests/views/local_chat_dom/suites/pharmacy_clinical.js、tests/views/local_chat_dom/suites/rx_rounds.js

#### 目標を変えた後も介入の明細に本人の実感を表示

- 本人の実感、家族の観察、薬剤師の評価を、それぞれ記録した時点の目標と一緒に表示します。新しい目標への回答には移しません。
- 基準日より後の回答や別の使用回の回答は表示しません。本人が希望を撤回した場合や閲覧権限を失った場合も、その希望と回答は表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_goals.py、mcs/homecare/pharmacy/pharmacy_round_summary.py、mcs/views/local_chat/pharmacy_interventions.js

#### 介入ごとに本人の言葉と職員の評価を確認

- 統計で「一覧を絞り込む」を選び、介入の詳細から患者の記録や訪問前の申し送りを開けます。
- 「絞り込んだ一覧に戻る」で、同じ条件のまま次の介入を確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_round_summary.py、mcs/views/local_chat/pharmacy_interventions.js

#### 通信断の直前に届いた閲覧拒否や版の変更を再試行にも反映

- ほかの画面でも、サーバーが読取りを拒否した場合は応答が途中で切れても拒否を認識します。応答前の通信断や、正常な応答が途中で切れた場合の扱いは変わりません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/pharmacy_interventions.js、tests/views/local_chat_dom/suites/resident_session.js、tests/views/local_chat_dom/suites/rx_interventions.js

#### 介入を実施した人と対象の服用回を履歴に保存

- 記録を入力した職員を実施者として自動で扱うことはありません。
- 根拠: mcs/homecare/pharmacy/migrations/0069_intervention_rounds.sql

#### 自分が実施した介入を期間ごとに集計

- 同じ介入に複数の薬や目標を結び付けても、評価を繰り返しても、介入は1回と数えます。
- 実施日の範囲と評価の基準日を別々に指定できます。基準日より後の評価は集計に含めません。
- 根拠: mcs/homecare/pharmacy/pharmacy_rounds.py、mcs/homecare/pharmacy/pharmacy_round_summary.py、mcs/views/local_chat/pharmacy_rounds.js、mcs/views/local_chat/pharmacy_interventions.js

#### 確定訪問記録から登録した介入を訪問前と本人の集計に表示

- 訪問前の申し送りから訪問記録の介入を開くと、その患者の確認予定を読み込みます。
- 根拠: mcs/homecare/pharmacy/pharmacy_round_summary.py

#### 介入を絞り込んだ後と通信断の後も同じ位置から確認を再開

- 通信が切れた場合は「もう一度読み込む」で同じ版の介入やページを確認できます。記録の版や閲覧範囲が変わった場合は、以前の患者や介入を指定せず、同じ期間と条件で一覧を読み直します。
- 根拠: mcs/views/local_chat/pharmacy_interventions.js、tests/views/local_chat_dom/suites/rx_interventions.js

#### 介入の評価状況と次の確認日を患者ごとに表示

- 実施期間と評価の基準日は集計後も表示します。評価や期限、追跡終了の理由で一覧を絞り込んでも、実施回数の合計は変わりません。
- 追跡を終えた介入には、次の確認予定に代えて終了日と理由を表示します。本人の目標では、本人の実感、家族の観察、薬剤師の評価を分けて読めます。
- 根拠: mcs/views/local_chat/pharmacy_interventions.js、mcs/views/local_chat/pharmacy_goals.js、mcs/views/local_chat/pharmacy_interventions.css

#### 介入回の訂正と追跡終了を日付に沿って集計

- 使用記録を別の介入回に移せるのは、元の介入回から外す訂正の適用日以降です。すでに重複する記録がある場合は、基準日に有効な回のうち後から登録した重複分を集計対象から外します。
- 追跡終了日までに評価があったかを日単位で確認します。追跡終了後の評価も、集計の基準日までに行ったものは評価の内訳に残ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_rounds.py、mcs/homecare/pharmacy/pharmacy_round_summary.py

#### 介入回の確認日を再取得し、薬別に使用記録の評価を表示

- 複数の薬や使用回がある提案では、見出しに個別の「改善」などをまとめて表示しません。提案を開くと、薬ごとに使用記録と評価を確認できます。
- 使用回を指定していない再評価は、同じ薬の記録があっても「使用回未特定」と表示します。介入回の集計から外した評価は、対象の使用記録で確認できます。
- 根拠: mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/pharmacy_rounds.js

#### 介入回の確認日と使用記録の評価を分けて表示

- 介入回を保存すると、絞り込み条件を保って提案の一覧を更新します。該当する提案が一覧に残っていれば、介入回の履歴も開き直します。
- 使用記録の評価を介入回の集計から外した場合も、使用記録には評価が残ります。次の確認日を設定した介入回が未評価なら、使用記録の「改善」などと区別して表示します。
- 根拠: mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/pharmacy_rounds.js

#### 訪問前の一覧を引用の照合より先に表示します

- 自動整理が有効で閲覧条件を満たすときは、保存済みの整理結果を一覧とは別に読み取ります。画面を開いても推論は始まりません。
- 整理結果が届くまでに患者や訪問、職員、閲覧範囲、公開された資料が変わった場合は、古い結果を表示しません。接続に失敗したときも一覧は残ります。
- 根拠: mcs/views/local_chat/pharmacy.js、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/homecare/pharmacy/pharmacy_brief_digest.py、mcs/views/local_chat/pharmacy_brief_digest.js、mcs/views/local_chat/patient_sheet.js

#### 訪問前の引用と聞き取りの整理が中断後も処理待ちになる問題を修正

- 同じ資料の同じ版を処理するのは初回と再試行の計2回までです。期限以降に届いた結果は使いません。
- 画面を開いても再試行や記録の更新は行いません。中断した処理の失敗は次のバックグラウンド処理で記録します。
- 根拠: mcs/homecare/pharmacy/pharmacy_inference_lease.py、mcs/homecare/pharmacy/pharmacy_brief_night.py、mcs/homecare/pharmacy/pharmacy_hearing_night.py

#### 聞き取りの原文から、選んだ見出しに戻る

- 戻る前に、患者と訪問、記録の版と原文、職員の閲覧範囲をもう一度確認します。
- 見出しの一覧を閉じたり、候補が無効になったりしたときは、元の一覧に戻るボタンも消えます。
- 根拠: #1599、mcs/views/local_chat/pharmacy_hearing_organize.js

#### 訪問記録を手入力で確定した後に古い整理候補が出る問題を修正

- 整理の開始前と完了時、表示時に、その訪問の記録の有無、状態、版を確認します。
- 下書きを訂正した後は、次の処理で変更後の版を使います。確定後は同じ訪問の候補を作り直しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_organize.py

#### 設定の一時的な読み取り失敗で聞き取りの整理が止まる問題を修正

- 再試行は既存のバックグラウンド処理で行います。画面を開いても推論は始まりません。
- 再試行でも結果を確認できない場合は、処理待ちのままにせず、一部失敗として扱います。原文に含まれる語は引き続き確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_night.py、mcs/homecare/pharmacy/pharmacy_hearing_organize.py

#### 聞き取りで許可した部分だけを自動整理の対象に

- 自動整理では見出しの番号だけを保存し、原文を複製しません。候補を記録や報告書へ自動で書き込むこともありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_organize.py、mcs/homecare/pharmacy/pharmacy_hearing_night.py

#### 自動整理を待たずに訪問前の確認と手入力を開始

- 通信が途切れたときは、見出しを取得できなかったことを示します。入力した内容はそのまま残ります。
- 根拠: mcs/views/local_chat/pharmacy_brief_digest.js、mcs/views/local_chat/pharmacy_hearing_organize.js

#### 処方の新規受付と調剤資料の関連付けを一括確定

- dispensing_link を指定した新規受付では薬剤師権限と request_key・expected_digest を必須とし、事務職員による無断登録を防ぎます。
- 手帳単独新規での read_source_id 共有、紙先行＋発行済み手帳での 2 件の read_id 同時消費、紙先行＋保留資料の結合、および 2 接続競合・各段失敗ロールバックに対応しました。
- review_combined の比較行構築を pharmacy_dispensing_comparison の実関数へ統一し、交付日が調剤日より後の組み合わせを拒否します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_dispensing_api.py、tests/homecare/test_pharmacy_combined_register.py

#### 調剤資料の履歴・1画面選択UIと手帳全経路の通し検証

- 調剤資料と照合した後、服用期間を確定して処方の版が進んでも、照合が有効なら履歴からその処方を開けます。現在の版と照合時の版を併記します。
- 調剤資料の履歴から、交付日と調剤日が異なる処方も開けます。関連付けた後に処方が変わったときは、当時の処方IDと版を表示します。
- rxReconcileActions に最終確認ダイアログ（目的と増える件数の明示）、crypto.randomUUID() ベースの同一 request_key 保持と再送保護、左右比較・多対多行対応エディタ、および解除/取消/復元の理由選択 UI を実装し、pharmacy_scan.js へ配線しました。
- GET api/hc/pharmacy/dispensing-sources を使った調剤資料履歴パネル（rxDispensingSourcesPanel）を追加し、読取停止中でも既存履歴の閲覧・解除・取消・復元を行えます。
- 完全合成バイナリ POST からの通し試験・全経路件数検証・応答喪失・職員無効化・再起動検証と、Q21 実機試験手順書（docs/guides/PHARMACY_QR_FIELD_TRIAL.md）を整備しました。
- 根拠: tests/views/local_chat_dom/suites/rx_read_matches.js、mcs/views/local_chat/pharmacy_read_matches.js、mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_registration.js、tests/homecare/test_pharmacy_q20_e2e.py、docs/guides/PHARMACY_QR_FIELD_TRIAL.md

#### 紙の院外処方箋QR（JAHIS11）の期限・リフィル・分割・単位換算・不均等・1回量・調剤方法範囲を構造化し画面とサーバー再検証へ接続

- R01 (#1621): 52使用期限の実日付・62残薬指示区分・63分割回数・64リフィル総使用回数を build() の checks と画面理由表示へ出力し、同一撮影内の52/64違いを mixed 全体拒否にせず両方を有効な別候補・要選択競合として返す。
- R02 (#1622): 101/102/201/231の所属と揃いを検査し、剤形9の未解決を SourceLine に保持して verify() でサーバー側再検証する。
- R03 (#1623): 211の単位変換係数の未解決を SourceLine に保持し、UI で換算欄を消しただけでは verify() を通過できないようにした。画面に conversion の理由表示を追加。
- R04 (#1624): 221の portion_codes を record と checks へ脱落なく引き渡し、不均等内訳の未解決を SourceLine と verify() で再検証する。画面に portions・single の理由表示を追加。
- R05 (#1625): 81曖昧範囲の prep 注意に人間が読める理由テキストと画面ハンドラを追加し、複数内服RPへの自動拡大防止の注意が画面から消えないようにした。
- 根拠: mcs/homecare/pharmacy/pharmacy_jahis_rx.py、mcs/homecare/pharmacy/pharmacy_read_context.py、mcs/homecare/pharmacy/pharmacy_read_session.py、mcs/views/local_chat/pharmacy_read_review.js、tests/homecare/test_pharmacy_jahis_rx_extended.py、tests/views/local_chat_dom/suites/rx_read_review.js

#### 紙の院外処方箋QRの版付き原指示永続化・v2読取キー・3層分離表示を本番経路へ接続

- R06 (#1626): 移行 0080_paper_prescriptions.sql（append-only）と pharmacy_tables.py のバックアップ対象登録を追加し、pharmacy_prescriptions.py から保存・読戻し・一括取得・確認ダイジェスト連携・訂正時の旧クライアント保護・コピー/前回Do時の当回期限/分割回/原資料非複写を配線した。あわせて X03 要件として _same_periods が instructions の schedule 変更で期間確認をリセットするよう接続した。
- R07 (#1627): pharmacy_read_session.py から paper_read_keys と paper_conflicts を呼び出し、verify が read_key_version=2 と legacy_read_key を返却し、create_tx が新キー＋旧互換キーを保存、_responses が legacy_keys 付きで新対旧ブロックおよび旧投影一致要選択競合を判定するよう配線した。
- R08 (#1628): pharmacy_read_review.js に 3層分離表示コンポーネント rxThreeLayerView を実装して rxReadNotes へ配線し、pharmacy_prescriptions.three_layer_view / draft からも DB 保存済み紙原指示・登録処方・調剤結果の3層投影を返せるようにした。
- R09 (#1629): test_pharmacy_paper_r06_r09.py の調剤オーダー stale 検証を着手後の実運用経路に修正し、pharmacy_read_session + pharmacy_prescriptions を通した通し試験と DOM スイート（rx_read_review, rx_paper）を追加した。
- 根拠: mcs/homecare/pharmacy/migrations/0080_paper_prescriptions.sql、mcs/homecare/pharmacy/pharmacy_tables.py、mcs/homecare/pharmacy/pharmacy_paper_lifecycle.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_read_session.py、mcs/homecare/pharmacy/pharmacy_read_context.py、mcs/views/local_chat/pharmacy_read_review.js、tests/homecare/test_pharmacy_paper_r06_r09.py、tests/views/local_chat_dom/suites/rx_paper.js

#### 追加指示に服用スケジュール・包化範囲・加工確認の詳細検証を追加

- X03 (#1633): kind='schedule' に 8 パターン（daily / every_other_day / weekdays / specific_dates / cycle / alternating / titration / prn_conditional）と起算日基準・暦日数・投与日数の整合検証、段階重複や頓用間隔矛盾の検出を追加した。
- X04 (#1634): kind='packing' に包外理由（吸湿・遮光・粉砕後別包・その他等）と別包理由を追加し、同一薬・同時点・同期間での一包化と包外の矛盾や二重包含を拒否する一方、朝夕別の扱いおよび粉砕＋一包化の併用を許可した。
- X05 (#1635): kind='processing' に製品識別子・投与経路・薬剤師による実行可否確認（confirmation: unconfirmed / confirmed / contraindicated / unknown、根拠版・日、薬剤師資格の確認者）を分離して検証する仕組みを追加し、自動可判定や事務転記のみでの確認成立を禁止した。
- 根拠: #1633、#1634、#1635、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_instruction_fields.py

#### 追加指示に混合・軟膏・散液・注射・混注・持続注射・麻薬PCAの詳細検証を追加

- 混合する薬の分量・単位・用法・服用時点・期間を変えると、元の比率をそのまま使わず、原本の確認を求めます。麻薬持続注射では、適用日時・機器の種類・基礎流量・濃度が欠けた指示を確認済みにできません。
- X06 (#1636): kind='mixing' を拡張し、同一RP内混合の構成薬（components）・配合比・仕上がり量（finish_quantity）・混合範囲（same_rp / explicit_split / single_agent）の整合検証と質量比/容量比混算の拒否を追加した。
- X07 (#1637): kind='topical_mix' を追加し、軟膏・クリーム混合の成分別量・規格・市販チューブ本数、基剤（base）、塗布部位・左右（site）、容器数と1容器量（containers）の照合を実装した。
- X08 (#1638): kind='powder_liquid_mix' を追加し、散剤・顆粒・ドライシロップ・液剤の製剤量（product）と原薬量（ingredient/potency）の区別、賦形（excipient）、溶解前後、不均等分包を含む分包数・計量単位（packets）を分離検証した。
- X09 (#1639): kind='injection' を追加し、注射製剤の交付本数（dispensed_units）と1回投与量（dose）・9経路（route）・手技（technique）・間隔（interval）の分離および非注射剤形・経路矛盾の拒否を実装した。
- X10 (#1640): kind='injection_mix' を追加し、混注・溶解後一部採取・希釈・単剤充填の1バッグ組成（components）・希釈液（diluent）・バッグ数（bags）・最終液量（total_volume）の照合を実装した。
- X11 (#1641): kind='continuous_infusion' を追加し、持続皮下注・持続静注の流量（rate）・濃度（concentration）・総量・時間単位（duration）の厳密照合と暗黙の単位換算（mg/μg・時/日等）禁止を実装した。
- X12 (#1642): kind='narcotic_pca' を追加し、麻薬持続注射の基礎流量・PCA追加量（bolus）・ロックアウト間隔（lockout_minutes）・時間上限（hourly_limit）・交付形態（delivery_form）と薬剤師資格確認（confirmation）の区別およびアンプル直接交付の自動承認禁止を実装した。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_lines.js、mcs/views/local_chat/pharmacy_prep.js、mcs/views/local_chat/pharmacy_infusion_fields.js、mcs/views/local_chat/pharmacy_preparation_fields.js、#1636、#1637、#1638、#1639、#1640、#1641、#1642、mcs/homecare/pharmacy/pharmacy_instruction_complex.py、mcs/homecare/pharmacy/pharmacy_instructions.py、mcs/homecare/pharmacy/pharmacy_instruction_fields.py

#### 薬局QR 複雑処方の版別差分照合・詳細欄投影・変更要約・紙処方せん抽出を追加

- X13 (#1643): pharmacy_instruction_diff.compare_instructions() を追加し、pharmacy_dispensing_comparison.compare() に複雑指示の版別差分照合結果を接続。
- X14 (#1644): required_detail_sections() により、通常処方の入力欄を増やさず、複雑な処方や前回Do・手帳との差分・再確認必須項目がある欄だけを抽出。
- X15 (#1645): summarize_instruction_changes() により、調剤ボード・訪問票・報告・薬歴向けに複雑指示の変更と薬剤師未確認の加工・麻薬PCAを明示して要約。
- X17 (#1647): extract_from_paper_rx() と compare_paper_and_book_instructions() により、紙の院外処方せんの81/181/281/221/241等から原指示を抽出し、自由文の自動確定を行わず手帳側と比較。
- X16 (#1646): 6系統と複合症例を通しで検証するテストスイート tests/homecare/test_pharmacy_instructions_x13_x17.py を追加。
- 根拠: mcs/homecare/pharmacy/pharmacy_instruction_diff.py、mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、tests/homecare/test_pharmacy_instructions_x13_x17.py

#### 処方入力の剤検索・一括変更の取り消しと前回Doの処方元識別を改善

- 処方内容のページ操作に「探す」を追加し、全薬数と非表示数を示しながら対象薬・要入力欄へ直接移動できるようにした。
- 日数・開始日の一括変更で対象件数と対象外理由（隔日・漸減・頓服・外用・個別入力済み・非表示薬を含む剤など）を示し、操作中に対象や指示が変わった場合は反映を止めるようにした。
- 行の追加・分割・移動・前の剤との統合および一括日数・開始日変更を同一未保存版内で「戻す」できるようにし、別編集が入った剤は上書きせず個別の変更を残すようにした。
- 薬剤を外した際に混合の分断・調剤グループの対象なし・包外の影響を戻すバーに明示するようにした。
- 前回Doの候補取得（previous_for_patient）に統合後の医療機関・診療科、手帳の調剤日、剤数・薬数を付与し、確認ダイアログでも前回Doの写し元と加工可否等の再確認を明示した。
- 根拠: #1654、#1655、mcs/views/local_chat/pharmacy_rx_batches.js、mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/index.html、mcs/ops/local_chat/local_chat_assets.py、mcs/homecare/pharmacy/pharmacy_sources.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py

#### 処方QR読取の中断復帰・確認画面からの該当欄戻りと狭幅操作を整備

- QR読取でコード未検出・読取不能・対象外・混在・上限超過となった場合も、手入力・前回Doへの切替導線を理由別に表示し、画面非表示からの復帰時に対象患者と権限を再評価する（#1656 U09）。
- 処方確認ダイアログに作成される記録・調剤作業数と各薬品欄へ1操作で戻るボタンを追加し、入力状態（data-rx-status）と状態表示を同期して結果不明や履歴更新失敗時の二重送信を防ぐ（#1657 U10）。
- 狭幅（320px〜899px）の処方作業面でタブ・タッチ領域・セーフエリア・ソフトキーボード退避を既存トークンで揃え、狭幅有効化属性（data-rx-mobile="enabled"）で手入力・前回Do・履歴複製を同一フォームで完結できるようにした（#1658 U11）。
- 同じ合成処方による3剤6薬のキーボード完遂・12薬部分訂正・経路間一致・アクセシビリティを検証するDOMスイート rx_u09_u12 を追加した（#1659 U12）。
- 根拠: #1656、#1657、#1658、#1659、mcs/views/local_chat/pharmacy_scan.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/rx_u09_u12.js、tests/views/local_chat_dom_checks.js

#### 代行の引き継ぎでは訪問日に有効な希望と目標を表示します

- 開始日と終了日はどちらも適用期間に含めます。
- 過去の訪問を開いた場合も、すでに撤回された希望と、それに基づく目標は引き継ぎに表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_handoff.py、mcs/homecare/pharmacy/pharmacy_wishes.py、mcs/homecare/pharmacy/pharmacy_goals.py

#### 予定表から開いた訪問の原文を読んだ後、同じ回の確認欄に戻る

- 戻るときに予定を読み直します。患者や担当、日時、訪問の版などが一致しなければ、実施画面は開きません。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/visit_run.js、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/schedule.js

#### 残薬の単位を変換し始めた時点から未保存の入力を保護

- 変換中の値は保存しません。変換を取り消して元の値に戻すと、未保存の表示は消えます。
- 根拠: mcs/views/local_chat/pharmacy_residuals.js

#### 初めての訪問や代行の前に、患者の変化と確認事項をひとまとめに

- 本人や家族の希望、目標、追跡中の課題から、元の記録や入力画面に進めます。課題の候補は含めません。
- 訪問日の介助の予定、薬を持参した記録、実際に使った記録を区別します。注意事項の記載時期や、取得できなかった資料も示します。
- 表示しただけでは確認済みになりません。新たな推論や外部への送信も行いません。
- 根拠: #435、mcs/homecare/pharmacy/pharmacy_visit_handoff.py、mcs/views/local_chat/pharmacy_visit_handoff.js、tests/homecare/test_pharmacy_visit_handoff.py

#### 患者の取り違えで取り消した処方を照会画面から除外

- 照会の対象と回答の反映先が別の処方なら、取り違えで取り消した方だけを非表示にします。
- 入力の誤りなど、ほかの理由で対象処方を取り消した場合は、伝達時の版を特定できれば引き続き確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_inquiries.py、mcs/views/local_chat/pharmacy_inquiries.js

#### 提案・照会で伝達時の処方を確認できるように修正

- 実施の記録を開いてから対象の処方が変わった場合は、画面を更新して処方を確認してください。
- 伝達時の処方を開くときに、患者・処方・版が一致する履歴を確認します。該当する履歴を特定できない場合は、現在の処方で代用しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_inquiries.py、mcs/views/local_chat/pharmacy_inquiries.js

#### MCSの部屋を受け入れる前に患者の担当を確認

- 登録済みの担当は、部屋の受け入れ候補と一緒に取得します。
- 根拠: mcs/views/local_chat/link_intake.js、mcs/homecare/core/homecare_links.py

#### 訪問登録でキーボードの移動先が固定ボタンに隠れる問題を修正

- 画面下に操作欄がある訪問フォームに、患者登録と同じスクロール余白を設けました。
- 根拠: mcs/views/local_chat/homecare.css

#### 月表示で選んだ非稼働の職員を、予定がない日も選択したままに

- 訪問予定の月表示で非稼働の職員を選んでから、別の職員だけに予定がある日を開くと、選んだ職員の予定は0件と表示します。
- 選んだ職員が名簿にも表示期間の予定にもいない場合は、全員の表示に戻ります。
- 職員の選択は同じ操作者の画面で保持します。選んだ同僚の名前や職員番号はアドレスに含めません。
- 根拠: mcs/views/local_chat/schedule.js、tests/views/local_chat_dom/suites/visits.js

#### 画面を回転しても、訪問予定でキーボード操作中の位置を見失わないように修正

- 手動でスクロールしたとき、フォームの入力中、画面の高さだけが変わったときは、表示位置を自動で戻しません。
- 根拠: #644、#651、mcs/views/local_chat/schedule.js、tests/views/local_chat_dom/suites/visits.js

#### 初回訪問が終了日より後のときは利用期間の確認を案内

- 先に終了日を入れた場合や、最初の訪問実績を取り消した場合にも適用されます。
- 根拠: mcs/views/local_chat/patient_tags.js

#### 訪問予定の参考実績と同席の指定を、集計時点と最新の申し送りに合わせて表示

- 担当や権限の条件により同席の指定を確認できないときは、予定表と詳細に「同席の指定は未取得」と表示します。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_visit_effort.py、tests/homecare/test_pharmacy_visit_effort.py

#### 先の訪問予定を開いたときに、明日以降の予定を過去の実績の除外件数から外す

- 参考時間の内訳では、集計時点と対象の訪問開始時刻のうち、早い方を集計の上限に使います。
- 集計期間内で実績時間を確認できない訪問は、引き続き除外理由ごとに数えます。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_effort.py、tests/homecare/test_pharmacy_visit_effort.py

#### 予定表の同席指定を担当薬剤師と現在の確認範囲に限定

- 予定表を開いた職員と訪問の担当者を照合し、担当の交代や訪問の変更があれば、それまでの同席指定を表示から外します。
- 現物記録の訂正後は、現在の記録を開いて同席が必要か確認します。元の訪問の日付や対象薬が変わった場合も、古い指定を引き継ぎません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_visits.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_onsite_checks.py、mcs/homecare/pharmacy/pharmacy_visit_effort.py、tests/homecare/test_pharmacy_visit_effort.py

#### 再訪の予定表で家族の同席が必要かを確認しやすくしました

- 同じ使用回で確認方法と理由が一致し、同席を指定した後に確認した場合だけ、先の訪問の結果を使います。
- 支援について同席を指定した後に書類の進捗だけを更新した場合は、訪問の詳細で同席の要否を確認できます。支援の変更を再確認済みなら、その案内を外します。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_effort.py、mcs/homecare/pharmacy/pharmacy_onsite_checks.py

#### 訪問予定の書類を更新しても、申し送りと再評価の同席指定を維持

- 支援者の変更について再確認を記録した場合は、その用件の同席指定を外します。
- 支援の予定が取り消された場合など、台帳だけでは同席の要否が分からないときは、予定から「同席の要否と訪問の用件を確認」を開いて最新の用件を確認できます。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_visit_effort.py、mcs/homecare/pharmacy/pharmacy_onsite_sources.py、mcs/views/local_chat/pharmacy_visit_effort.js、tests/homecare/test_pharmacy_visit_effort.py、tests/views/local_chat_dom/suites/rx_visit_effort.js

#### 訪問予定の同席指定と退院時の薬の照合を最新の記録に合わせる

- 退院時の薬の照合に使った投稿の確認が必要なときは、予定表に「再照合待ち」と表示します。「退院時の薬の照合」を開くと最新の状況を確認できます。
- 担当や権限の条件で同席指定を確認できないときは「未取得」と表示します。用件の読み取りに失敗したときは、取得できなかった項目を示し、予定表の更新を案内します。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_visit_effort.py、mcs/views/local_chat/pharmacy_visit_effort.js、tests/homecare/test_pharmacy_visit_effort.py、tests/views/local_chat_dom/suites/rx_visit_effort.js

#### 訪問の予定時間と、同じ条件で訪問したときの実績を分けて集計

- 予定の開始と集計時点のうち早い方を基準に、過去365日間の件数、中央値、最短・最長時間、除外した理由と件数を返します。実績がなければ予定時間で補いません。
- 比較できる件数が多い方を使い、同数なら訪問の実績を優先します。施設巡回の時間は個人の実績に混ぜません。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_visit_effort.py、tests/homecare/test_pharmacy_visit_effort.py

#### 予定表で当日の進み具合と過去の訪問時間をまとめて読み取る

- 同じ日に配達や完了した訪問が並んでも、進み具合は訪問ごとに表示します。過去の出発時刻や到着時刻が当日の欄に混ざることはありません。
- 過去の実績を取得できない場合は、当日の進み具合を別に読み取ります。薬の準備状況も引き続き確認できます。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_preparation.py、mcs/homecare/pharmacy/pharmacy_visit_effort.py、mcs/homecare/pharmacy/pharmacy_episodes.py、tests/homecare/test_pharmacy_visit_effort.py

#### 予定表で現地の用件と過去の訪問時間を確認

- 予定の行を開くと、過去の対象期間、件数、所要時間の中央値と範囲、集計から除いた理由が分かります。その行から訪問前の確認へ進めます。
- 薬局内の準備状況は別に表示します。未取得と読み取りの失敗を区別し、用件の数から所要時間を予測しません。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_visit_effort.py、mcs/views/local_chat/pharmacy_visit_effort.js、tests/homecare/test_pharmacy_visit_effort.py

#### 投稿に投与経路の記載があり、処方で確認できない場合は照合を保留

- ほかの薬の記載や薬名に含まれる剤形から投与経路を決めません。
- 投与経路だけを根拠に、変更が実施されたとは判断しません。
- 根拠: mcs/views/patient_post_matching.py

#### 薬の変更日や処方の投与経路が分からないときは照合を保留します

- 投稿日と変更日を区別して表示します。保留中も投稿の原文と処方を確認できます。
- 投与経路が両方に書かれていて異なる場合は、引き続き照合の候補に表示します。
- 根拠: mcs/views/patient_post_matching.py、mcs/views/local_chat/pharmacy_matching.js

#### 薬の開始を伝える投稿で、処方日数や1回量の違いを見落とす問題を修正

- 検証済みの引用で、その薬名に直接続く日数と1回量を照合します。1日量や残薬数など、処方日数や1回量として比較できない数量は保留します。
- 投稿を訂正すると、以前の版への確認結果を訂正後の候補に引き継ぎません。閲覧範囲や取得期間は変わらず、新たな推論も行いません。
- 根拠: mcs/views/patient_post_matching.py、tests/homecare/test_pharmacy_matching.py

#### 訪問一覧と相手別予定表の出力前照合を出力種別別の宣言へ接続

- homecare_precheck に出力種別別宣言（daily-visits・schedule-patient・schedule-facility・schedule-organization）を追加し、homecare_outputs と homecare_recipient_schedules の両方から照合と確認digest・receipt 検証を行うようにしました。
- 出力履歴の監査記録には照合結果の種別・版・件数・操作者のみを残し、患者氏名や文面は重複保存しません。閲覧範囲外の他者情報は照合結果に含めません。
- 予定表の画面（recipient_output.js）と日別訪問一覧（schedule.js）で、差異と根拠の表示、確認印の必須化、確認失効時の出力保護を配線しました。
- 根拠: mcs/homecare/core/homecare_precheck.py、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_recipient_schedules.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/recipient_output.js、mcs/views/local_chat/schedule.js

#### 患者コンテキストの予備表示（patient_summary_text）を削除し公開コンテキストへ一本化

- mcs/notify/notify_patient_summary.py と notify_views.py から patient_summary_text を削除しました。
- mcs/notify/notify_action_views.py の summary 操作を _context_navigation へ一本化し、初回表示のチェックポイント記録と例外時の安全なエラー応答を維持しました。
- mcs/views/local_chat_view.py の section='summary' も patient_brief.section('background') 経由の項目単位コンテキストへ統合しました。
- 根拠: mcs/notify/notify_patient_summary.py、mcs/notify/notify_action_views.py、mcs/notify/notify_views.py、mcs/views/local_chat_view.py

#### 同日の再訪で申し送りを確認した結果を残せるようにしました

- 予定時刻だけの場合や、前の訪問の終了が今回の開始と同じ時刻の場合は、順序が分かるまで申し送りを残します。
- 実績の訂正後は、訂正前の確認や持ち越しを履歴に残したまま、元の申し送りを再び確認できます。
- 根拠: mcs/homecare/core/homecare_carryovers.py、mcs/homecare/core/migrations/0084_carryover_rechecks.sql、mcs/homecare/core/homecare_api.py

#### 訪問準備で普段との違いと現地で確かめることを表示

- 画面を開くだけで推論を実行したり、確認済みと記録したりすることはありません。
- 根拠: mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/visit_run.js

#### 同じ日の確定記録を実際の訪問時刻順に表示

- 実開始と予定時刻は区別して保持し、どちらも分からないときは時刻未登録と表示します。
- 配薬の確定記録が最新でも、前回の指導からの変化を確認する期間は配薬日で区切りません。
- 根拠: mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/views/local_chat/pharmacy_previsit.js

#### 次回処方の見込みを待たずに直近の確定記録を表示

- 先行表示では、患者の訪問日を新しい順にたどり、選んだ確定記録だけ本文を読みます。過去の下書きは検査しません。
- 同日に確定記録が複数あり、実開始が未登録の訪問がある場合や、最新の実開始が同じ場合は、実施順が未確認であることを示します。
- 元の記録を開くときは訪問と確定記録の両方の版を照合し、訂正があれば画面の更新を案内します。
- 根拠: mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/views/local_chat/pharmacy_previsit.js

#### 訪問前の残薬一覧で、次のまとまりや表示中の最後へ移動できます

- 追加した範囲の先頭に件数と移動先を表示し、各残薬の訪問リンクも引き続き選べます。
- 根拠: mcs/views/local_chat/pharmacy_previsit.js

#### 自動登録した部屋で投稿を削除した後も現物の再確認を表示

- 部屋の投稿がすべて削除された場合も対象です。削除された本文や以前の照合理由は表示しません。
- 解析途中や未公開のとき、部屋を閲覧できないとき、患者との連携が変わったときは、投稿の有無をもとに再確認を促しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_witnesses.py

#### 「普段と今回」で表示する投稿だけを開きます

- 訪問前の概要でも、以前の報告に残る相違を含めて照合し、表示する分だけ本文を読み込みます。閲覧範囲と確認内容は毎回照合します。
- 原文や全件の表示、確認履歴の閲覧はこれまでどおりです。
- 根拠: mcs/views/patient_state_sources.py、mcs/homecare/pharmacy/pharmacy_state_review.py

#### 観察の違いを両方の記録から確認

- 新しい報告があっても、過去の食い違いをそれだけで解消しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py、mcs/views/local_chat/pharmacy_state.js

#### 添付資料の読み取り結果が訂正されたときに比較を再確認できます

- 現在も閲覧できる資料が対象です。別のページの観察や、同じページに候補が複数ある観察を自動で選ぶことはありません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py

#### 異なる二つの報告を原文と照らして整理

- 整理しても原文や次回の確認予定は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py、mcs/views/local_chat/pharmacy_state.js

#### 投稿の訂正後に別の薬へ再確認の理由が移る問題を修正しました

- 元の記述を特定できる場合は、訂正後の資料で再確認できます。特定できない場合は、資料の公開状況と閲覧範囲を照合し、確認できる比較相手に再確認の案内を残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py、mcs/homecare/pharmacy/pharmacy_state_review.py

#### 「普段と今回」の再表示で読み込む記録を絞ります

- 公表済みの資料を初めて読み取るときに、部屋ごとに原資料と観察日の索引を作ります。閲覧範囲と確認内容は表示のたびに照合します。
- 日付が分からない報告や後から届いた引用も区別し、全件表示と同じ順序で比較します。残りの観察はこれまでどおり全件表示できます。
- 根拠: mcs/views/patient_state_sources.py、mcs/homecare/pharmacy/pharmacy_state_review.py、mcs/homecare/pharmacy/pharmacy_state_comparisons.py

#### 投稿と現物記録で薬の設置状況が食い違うときに再確認

- 薬名・用量・用法、場所と容器、時間帯、確認の役割、対象期間、観察日時が一致し、対象の薬を一つに絞れる場合に設置状況を比較します。
- 投稿が見つからない場合は、同じ患者の部屋を引き続き閲覧でき、解析が完了しているときだけ再確認を促します。投稿の削除とは断定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py、mcs/homecare/pharmacy/pharmacy_state_witnesses.py

#### 投稿を繰り返し訂正しても、相違を整理した薬だけを再確認

- 訂正前の確認内容や整理結果は、新しい版に引き継ぎません。添付資料の同じページに複数の候補があるときは、比較相手を推定しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_comparisons.py、mcs/homecare/pharmacy/pharmacy_state_witnesses.py、mcs/homecare/pharmacy/pharmacy_state_rechecks.py、mcs/homecare/pharmacy/pharmacy_state_review.py

#### 比較した片方の記録を開くときも両方の版を確認

- 原文の再読取りでは、同じ患者に表示した観察と整理結果の版も照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_review.py、mcs/views/local_chat/pharmacy_state.js

#### 現物の記録を続けて訂正したときも再確認を表示

- たとえば、薬の区画を「空」から「設置」に訂正し、続けて備考を直した場合も、以前の判断を引き継ぎません。家族の報告と最新の現物記録を開いて照合できます。
- 現物の記録を取り消すと、もう一方の報告に、現物記録の取り消しを示す案内が残ります。
- 根拠: mcs/homecare/pharmacy/pharmacy_state_witnesses.py、mcs/homecare/pharmacy/pharmacy_state_comparisons.py

#### 別の退院への回答で薬の照合が済んでしまう問題を修正

- 対応付けを外した場合も、最初の退院回と薬の行を履歴から確認します。
- 別の行に対応付けた履歴は残し、回答を照合済みの根拠に使わず、再確認の対象に戻します。
- 根拠: mcs/homecare/pharmacy/pharmacy_discharge.py、mcs/views/local_chat/pharmacy_discharge.js

#### 取り消した処方の使用記録を再確認の対象から除外

- 取り消し前の使用記録や再評価は、提案の履歴で確認できます。処方を取り消さずに処方医名などを訂正した場合は、以前の記録を再確認欄に残し、現在の使用回数には加えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、tests/homecare/test_pharmacy_symptoms.py

#### 再評価の訂正を「生活と服薬」と「症状と頓用」の両方に反映

- 保存結果が分からないときは、「画面を更新する」で両方の記録を確認できます。別の欄に入力中の内容があれば、その画面の更新を保留します。
- 記録の読み込みや保存の際に権限がないと分かった場合は、両方の画面から使用回数、評価、元の記録の表示を消します。
- 根拠: mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/pharmacy_life_timeline.js、mcs/views/local_chat/pharmacy_symptoms.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_receipts.js

#### 処方を訂正した後も以前の使用記録を保持

- 「生活と服薬」では対応が未確認の欄に、「症状と頓用」では要確認の欄に残します。記録時の薬名や日時を確認してください。同じ処方行が別の薬に変わっても、その薬の使用回数には加えません。
- 根拠: mcs/homecare/pharmacy/pharmacy_life_timeline.py、mcs/homecare/pharmacy/pharmacy_symptoms.py、mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 使用記録や再評価の訂正を開いている画面に反映

- 同じ患者の訪問前の確認で両方を開いている場合は、両方の表示を更新します。ほかの記録を入力中のときは、入力を残して更新を保留します。入力を保存するか破棄してから、表示を更新してください。
- 根拠: mcs/views/local_chat/pharmacy_life_timeline.js、mcs/views/local_chat/pharmacy_symptoms.js、mcs/views/local_chat/pharmacy_outcomes.js

#### 使用・再評価の記録と介入回の更新を別々に照合

- 提案の一覧と介入回の詳細では、使用や評価の内容が同じでも、次の確認日が変わったことを区別できます。介入回の更新を照合する情報は、閲覧できる担当者にだけ返します。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/homecare/pharmacy/pharmacy_rounds.py、tests/homecare/test_pharmacy_rounds.py

#### 頓用の未使用は確認した薬の記録に表示

- 使用回数は実際に使ったことを確認できる記録から集計します。確認できない場合は「未確認」、使用記録を取得できない場合は「未取得」と表示します。
- 根拠: #930、mcs/views/local_chat/pharmacy_symptoms.js、tests/views/local_chat_dom/suites/pharmacy_clinical.js

#### 頓用の使用記録がない日を未確認と表示

- 日付を選ぶと、その日の記録だけで使用回数を集計します。前日の使用を引用した記録からは、元の使用日時を確認できます。
- 未使用を直接確認した場合も、その記録だけで期間全体の使用回数を0回とは表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_symptoms.py、mcs/views/local_chat/pharmacy_symptoms.js

#### 症状と頓用の操作列と明細を効率配置し、未保存入力保護とフォーカス復帰を追加

- 明細テーブルの日時・区分列を圧縮して内容と根拠を広く表示し、「元の記録」と「この使用回の再評価」を横並びにまとめました（開いた項目は全幅）。
- PCの操作部品高さは共通トークン（--control）に揃え、狭幅・タッチ操作では44pxを維持します。
- 表示語（実使用未確認・未使用・指示のみ等）、年表の代替テーブル、通常表示と再評価連動の読取り回数は変わりません。
- 根拠: mcs/views/local_chat/pharmacy_symptoms.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/pharmacy_clinical.js

#### 計画書の発行時に予定と用件の件数を維持

- 発行の記録と、印刷直前の職員・権限・資料の確認はこれまでどおりです。訪問や用件を変更したときは件数を更新します。
- 根拠: mcs/views/local_chat/homecare.js、tests/views/local_chat_dom/suites/plan_recheck.js

#### 体験版で連絡の用件や服薬の分担を確認できるように

- 体験版では合成した患者の記録だけを使います。
- 聞き取りの整理結果は表示できます。画面を開いても新しい推論を始めません。
- 根拠: scripts/development/careboard_demo/operations.json、tests/meta/test_careboard_operations.py、tests/meta/test_careboard_gateway.py

#### 下書きの破棄を確認している間に編集した内容を保持

- 事業所の既定の期限や患者候補が後から読み込まれただけなら、確認した破棄を続けます。
- 根拠: mcs/views/local_chat/collab_composer.js

#### 連絡の下書きを破棄できたことを確かめてから職員を切り替え

- 破棄の確認中に編集した場合や文字を変換している間も入力を残します。復元するかをまだ選んでいない下書きは消しません。
- 根拠: mcs/views/local_chat/record_forms.js、mcs/views/local_chat/contacts.js、mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/homecare.js

#### 職種の利用を停止した後も訪問の実施に必要な資格を画面に反映

- 巡回を一括で実施済みにする操作では、予定のままの訪問について記録者と担当者の資格を確認します。
- 資格が不要な訪問や、予定の取消は従来どおり扱えます。
- 根拠: mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/visit_run.js、mcs/views/local_chat/schedule.js

#### タスクの下書きに手動で選んだ期限日を保持

- 今日の日付や、画面に表示された既定日と同じ日を自分で選んだ場合も、その日付を保存します。期限日を手動で選ばなかった場合は、復元時の事業所の設定に従います。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/collab_composer.js、tests/views/local_chat_dom/suites/operations_ux.js

#### 前の下書きが残っているときに、今の入力が未保存だと分かるように変更

- 入力前は「下書きを復元」と「前の下書きを破棄」を並べて表示します。文字の変換中や、入力途中で値を保存できないときは、前の下書きを破棄できません。
- 「今の入力で置き換える」を選ぶと、今の入力を下書きとして保存します。この操作だけで登録や送信は行いません。
- 事業所の設定からタスクの期限日が自動で入っても、下書きを復元できます。期限日を自分で選んだときは、その入力を残します。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/collab_composer.js、tests/views/local_chat_dom/suites/operations_ux.js

#### 連携タスクの下書きを復元するときに自動期限を更新

- 期限の設定を読み込む前に入力を始めても、読み込んだ後に始めても、同じ下書きを見つけられます。
- 表示された日付と同じ日を選んだ場合や、期限日を空欄にした場合も、その入力を復元します。訪問予定から引き継いだ期限日の扱いは変わりません。
- 根拠: mcs/views/local_chat/collab_composer.js、tests/views/local_chat_dom/suites/collab.js

#### 職種を無効にした後も訪問実績の記録に必要な資格を確認

- 実施済みの訪問で同行者にも資格が必要な場合は、職種を無効にした後も同じ条件を適用します。
- 他職種の訪問には薬局の用件を新しく登録できません。以前の用件は薬局のAPIで履歴を確認でき、未集金分の精算もできます。
- 根拠: mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_visit_history.py、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_visit_tasks.py

#### 照会と同じ秒の直接返信も回答候補として確認できる

- 受け取っただけの返信と回答を引き続き区別します。候補を開いても回答は自動で保存されません。未回答のお知らせの条件は変わりません。
- 根拠: #717、mcs/signals/signal_detectors.py、mcs/views/inquiry_reply_view.py

#### クラウドから切り替えた資料の重複処理を防止

- 送信した可能性がある場合は、処理結果と課金記録を残して保留します。
- クラウドへの送信履歴がない場合や、未送信を確認できる場合は、従来どおりローカルで再開できます。
- 根拠: mcs/patients/patient_context_refresh_work.py、tests/patients/test_patient_context_cloud_stop_paths.py

#### クラウド停止中も患者情報のローカル品質確認を継続

- 判定先が Jev のときは、クラウド送信を再開するまで品質確認を保留します。
- 根拠: mcs/patients/patient_context_quality_controller.py、tests/patients/test_optional_patient_quality.py

#### 患者の再確認で不要なモデル設定の読み取りを省略

- 意味解析と要約の両方が enforce のときだけ、補助要約を使えるか設定と患者の権限を照合します。
- 失敗した処理を再確認する際にモデルの変更を調べる必要がある場合は、従来どおりモデル名を照合します。
- 根拠: mcs/core/mcs_queries.py、tests/patients/test_context_summary_sources.py

#### 患者概要の再確認で不要なモデル設定の読み取りを防止

- 意味解析と要約の両方が enforce の場合だけ判定モデルを解決し、設定の妥当性、停止状態、対象患者、取り込み保留を確認します。
- 根拠: mcs/core/mcs_queries.py

#### 訪問予定では調剤の残り作業より先に処方箋の受取を確認する

- 該当する処方に結んだ事業所の受取も確認します。取り消した処方にだけ結んだ訪問の受取は、入力を確認する対象です。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_preparation.py

#### 訪問前の比較と申し送りの確認範囲をそろえました

- 担当を外れた患者は担当範囲から開けません。担当範囲や患者を指定した画面では、全患者を対象とする集計を読みません。
- 訪問前の持ち越しには、配薬を含む直近の確定済み訪問記録を使います。MCSの変化は、指導内容を記録した前回の訪問から確認できます。過去の記録を点検する従来の取得方法も使えます。
- 薬局の機能を一時的に無効にしても、使用回ごとに確認する申し送りを一括で完了にはできません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_onsite_sources.py、tests/homecare/test_pharmacy_state_changes.py

#### 複雑処方の追加指示を調剤資料・見込み日・年表・調剤ボード・報告・読取下書きと実機合成QRへ接続

- pharmacy_dispensing_sources で調剤資料（owner_kind=dispensing）の複雑指示の版付き保存と一括読取りを接続し、pharmacy_dispensing_comparison で compare_paper_and_book_instructions を用いた照合を返す。
- pharmacy_expected と pharmacy_drug_timeline で schedule 追加指示を参照し、未確認・不確定スケジュールは推測計算せず未確定（unknown）として扱う。
- pharmacy_dispensing で is_processing_confirmed・is_narcotic_pca_confirmed・持続注射/混注の未確認を検査し、blocked_reasons 付与と packaging/audit/stapling/set の進行拒否（unconfirmed_instruction）、変更要約・必要詳細欄の投影を行う。
- pharmacy_visit_report と pharmacy_records_reports に summarize_instruction_changes を接続し、複雑指示の変更要約・未確認理由・原処方参照を投影する。
- pharmacy_read_draft に extract_from_paper_rx と required_detail_sections を接続し、紙処方せんからの複雑指示下書き・未解決チェック項目を返しつつ、お薬手帳の自由文から確定指示を自動生成しない。
- scripts/development/check_pharmacy_qr.py に --profile complex（X16 6系統＋複合）と --profile r09（複数独立・複数ページ連接・分割回別紙・手帳混在・JAHIS10/82単体拒否）を追加し、既存の 1/3/6 見本・--format rx と互換を保つ。
- 根拠: mcs/homecare/pharmacy/pharmacy_dispensing_sources.py、mcs/homecare/pharmacy/pharmacy_dispensing_comparison.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_drug_timeline.py、mcs/homecare/pharmacy/pharmacy_dispensing.py、mcs/homecare/pharmacy/pharmacy_visit_report.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_read_draft.py、mcs/homecare/pharmacy/pharmacy_instruction_diff.py、scripts/development/check_pharmacy_qr.py

#### 当時の処方や予定を区別するための情報を台帳に追加しました

- 過去の照会では送付時の処方の版が分からないため、欄を空けておきます。
- 外部予定の条件と訪問日は、同じ患者の同じ版を確認できる場合に限って補います。無効になった外部予定からは補いません。
- 根拠: mcs/homecare/pharmacy/migrations/0071_inquiry_prescription_version.sql、mcs/homecare/pharmacy/migrations/0072_life_external_pattern.sql、mcs/homecare/pharmacy/migrations/0073_observed_visit_date.sql、tests/homecare/test_pharmacy_reference_upgrade.py、tests/ops/test_mcs_backup_homecare.py

#### 訪問記録の一覧を必要なときに開けるようにしました

- 検索から開いた訪問記録は、その記録だけを読み込みます。訪問記録の作成時や保存後には、従来どおり全件を読み込んで対象の訪問を照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/pharmacy_records.js、tests/homecare/test_pharmacy_previsit_primary.py、tests/views/local_chat_dom/suites/previsit_sheet.js

#### 薬歴へ写した訪問報告書を宛先と確定版ごとに記録

- 報告書ごとの転記の記録と打ち消しは、職員本人がログインして行います。訂正前の記録は元の版に残ります。
- 電子薬歴への書き込み、外部送信、印刷、提供の記録は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_report_copy.py、mcs/views/local_chat/pharmacy_documents.js、mcs/homecare/pharmacy/migrations/0070_report_copies.sql

#### 訪問報告書の処方を選ぶ期間と除外を宛先ごとに確認

- 配薬だけの訪問も直前の実施日に含めます。対象期間は確定した記録のある前回の訪問日の翌日から今回の訪問日までです。前回の確定記録や期間内の処方がない場合は、今回の訪問日までの最新の定期処方を1件選びます。
- 確定済みの原本を保持し、元の記録が変わったときは出力前に再点検します。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_report.py、mcs/homecare/core/homecare_document_lifecycle.py、mcs/views/local_chat/pharmacy_documents.js

#### 薬切れのお知らせを確認した処方の版と照合します

- 別の処方の版だけが変わっても、薬切れの根拠と比較する日付が同じなら再確認は求めません。お知らせの設定と初期無効は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_notices.py、tests/homecare/test_pharmacy_notices.py

#### 次回訪問日や薬切れの見込みが変わったときに確認をやり直す

- 受取を残したまま処方を取り消した場合は、受け取った処方箋を未入力として扱います。処方元を特定できない受取は患者ごとにまとめ、未着のお知らせと区別します。
- 根拠: #627、mcs/homecare/pharmacy/pharmacy_notices.py

#### 訪問予定に薬の準備状況と次に開く画面を表示します

- 予定を見ただけで受取や配達の記録が変わることはありません。
- 根拠: #651、mcs/views/local_chat/pharmacy_parts.js、tests/views/local_chat_dom/suites/dispensing.js

#### 同じ訪問に複数の処方があるときは受取確認を先に表示します

- 受取を確認できた後は、調剤指図と対応していない処方を確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_preparation.py、tests/homecare/test_pharmacy_preparation.py

#### 処方登録から訪問記録と報告書を選んで開けます

- 処方入力で確認画面へ進むボタンは「登録前に確認」、訂正では「保存前に確認」と表示します。登録や保存は確認画面で行います。
- 新しい様式の報告書で訪問を選んでいないときは、元になる訪問記録の選び方を案内します。
- 根拠: mcs/views/local_chat/pharmacy_flow.js、mcs/views/local_chat/pharmacy_editor.js、mcs/views/local_chat/pharmacy_records.js、tests/views/local_chat_dom/suites/dispensing.js

#### 訪問前の持ち越しを、選んだ訪問より前の確定記録に限る

- 選んだ訪問の患者、版と日時を照合し、実開始時刻を優先します。予定時刻もなければ、その日の開始より前の記録を探します。
- 未解決の申し送りと報告書の対象期間は従来どおりです。訪問前の確認では、引用の自動整理に先立って元の一覧を読み込みます。
- 根拠: #927、#1599、mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/patient_sheet.js

#### 訪問予定を確認できた部屋だけを通知変更の候補にする

- 対象期間の既定は60日です。患者登録時の通知設定と通常の一括変更、人による確認、理由の入力、緊急時の通知は従来どおりです。
- 変更を適用するときにも、訪問予定、患者との対応付け、投稿と取得状況、通知設定を確認します。収集台帳と同じ場所の homecare.db を確認できない場合や、画面で別の台帳を使っている場合も変更を止めます。
- 根拠: #548、mcs/homecare/core/homecare_quiet_rooms.py、mcs/ops/commands/mcs_operations.py、mcs/ops/commands/operation_contract.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_requests.py、mcs/views/local_chat/link_intake.js

#### 通知レベルの変更前に、一覧で確認した訪問台帳と照合

- 訪問台帳が見つからない場合や、台帳のファイルがシンボリックリンクの場合も変更を止めます。確認のために台帳を作成したり更新したりすることはありません。
- 訪問予定の確認から変更の確定まで、ほかの操作による台帳への書き込みを防ぎます。台帳が使用中で確認できない場合は、どの部屋も変更しません。
- 根拠: #548、mcs/homecare/core/homecare_quiet_rooms.py、mcs/homecare/core/homecare_store.py、tests/homecare/test_homecare_mcs_import_reasons.py

#### 処方の取消後も受取記録を残し、入力作業を再開する

- 処方の取消を元に戻すと、入力を待つ処方箋がほかになければ作業を完了します。保留した作業は従来どおり手動で再開してください。別の処方に結び直す場合は、先に元の紐付けを解除してください。
- 根拠: #436、mcs/homecare/pharmacy/pharmacy_prescriptions.py、mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/homecare/pharmacy/pharmacy_receipts.py、mcs/homecare/pharmacy/pharmacy_visit_run.py

#### 聞き取りの発言を訂正した前後の報告書を区別

- 訪問記録の下書きから発言を登録するときに、選んだ部分の長さと照合用の値を文ごとに監査記録へ残します。発言の本文は複製しません。
- 元の発言が残る文は自動転記や短縮の対象から外します。宛先別の採用と出力前の点検は引き続き必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_hearing_origins.py、mcs/homecare/pharmacy/pharmacy_hearings.py、tests/homecare/test_pharmacy_record_disclosure.py

#### 報告書を開くときの調剤方法の照合を効率化しました

- 調剤の指示がある処方とその比較相手を詳しく照合します。期間の直前の処方も含め、読み取れない処方を飛び越えて比較することはありません。
- 調剤方法の変更理由は画面に示す処方ごとに最新の記録を使います。
- 根拠: mcs/homecare/pharmacy/pharmacy_prep.py、mcs/homecare/pharmacy/pharmacy_prescriptions.py、tests/homecare/test_pharmacy_prep_defaults.py

#### 報告書の担当交代、月ごとの宛先確認、一括印刷の対象を修正

- 引用を外して残す文を確認し、保存してから宛先を替えます。ほかの宛先の下書きは先に作成できます。
- 月の確認では訪問日の保険と訪問の種類を使います。緊急の訪問などで宛先が決まらないときは、報告先の確認を案内します。出力、提供、転記の記録は宛先ごとに区別します。
- 印刷する文書を選んだ後に版が変わったときは、従来どおり一括印刷をすべて中止します。
- 根拠: #1416、#1418、mcs/homecare/pharmacy/pharmacy_visit_report_set.py、mcs/homecare/pharmacy/pharmacy_report_status.py、mcs/views/local_chat/pharmacy_documents.js、mcs/views/local_chat/pharmacy_report_outputs.js、mcs/views/local_chat/patient_documents.js

#### 訪問の報告書の空欄から元の訪問記録へ

- 転記元を1件に特定できたときだけ案内します。入力中に移動を取りやめると、入力は残ります。
- 見比べる際の案内は紙面に印刷されません。宛先別の採用、報告書の確定と出力前の点検はこれまでどおりです。
- 根拠: mcs/views/local_chat/document_editor.js、mcs/views/local_chat/document_paper.js、mcs/views/local_chat/document_review.js、mcs/views/local_chat/pharmacy_documents.js、mcs/views/local_chat/homecare.css、tests/views/local_chat_dom/suites/documents.js

#### 処方に結んだ訪問や照会と計画の根拠を再確認

- 課題と処方を直接結んでいない場合も、計画の目標に使った記録をもとに見直し先を探します。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_impact.py、mcs/views/local_chat/pharmacy_change_impact.js

#### 同じ処方の訂正前後を選び、旧版での服用と再評価を確認

- 「変更前の処方行」で選んだ薬の版と用量を欄の下でも確認できます。
- 「この処方の旧版の理由と経過（全行）」で、当時の記録と現在の指示を見比べられます。
- 根拠: mcs/homecare/pharmacy/pharmacy_change_reasons.py、mcs/homecare/pharmacy/pharmacy_change_impact.py、mcs/views/local_chat/pharmacy_change_reasons.js

#### 意味解析の監査待ちやローカル処理への引き継ぎで再試行回数を消費する問題を修正

- 初回の再確認を処理ごとに記録します。対象が1件でも進捗のないAI呼び出しを繰り返したときは再試行上限を適用します。
- 根拠: mcs/semantic/semantic_drain.py、mcs/semantic/semantic_drain_accounting.py、mcs/semantic/semantic_job_processor.py

#### ローカル判定が既定になるときも、意味解析と要約の新たなクラウド送信を止めます

- 判定器とモードを省略した場合、予算の表示にはJevキーがないときの送信条件を添えます。
- 処理の予約前と送信直前にも設定を確認します。条件を満たす保存済みの回答は引き続き復旧できます。
- 判定器を明示した場合はその指定を使います。判定器を省略してJevキーがある場合やモードを明示した場合は、外部Jevの設定と送信条件を使います。
- 根拠: mcs/llm/cloud_policy.py、mcs/ops/diagnostics/cloud_budget_cli.py、mcs/views/cloud_llm_status.py、tests/semantic/test_semantic_cloud.py、tests/llm/test_local_chat_llm.py

#### 共用PCで下書きの削除に失敗しても職員切替を可能に

- 未保存の入力がある場合はロックする前に知らせます。「戻る」を選ぶと、入力を残したまま作業を続けられます。
- 根拠: mcs/views/local_chat/resident_session.js、mcs/views/local_chat/record_forms.js

#### 普段との比較で対象期間の違いと未確認の報告を見落とさないよう修正

- 翌日0時に終了する不在は翌日の再確認の対象に含めません。
- 未確認の報告だけの項目には、比較欄・訪問概要・申し送りで本人、家族、ほかの人、対象未確認の区別を表示します。
- 根拠: #1591、#1592

#### 急な訪問で空き時間の検索結果から職員を選びやすくしました

- 検索した日付や時間の条件と合わない回答を受け取ったときは、空きがないと表示せず、もう一度読み込めるようにしました。
- 根拠: deaff64c3db891deba7814e0eaeb3beb8a33808f、mcs/views/local_chat/urgent.js、tests/views/local_chat_dom/suites/coordination.js

#### 判定先を切り替えたときの患者概要の再利用と、意味解析の再試行を修正

- 患者概要の確認が済み（summary_checked=true）、入力と読み取り条件が一致したときは、切り替え前の結果を使います。作成途中の記録には、生成した提供元を引き続き使います。
- ローカルで処理をやり直すときは、実行中の処理と重ならないようにして、続きから使えない古い断片と未完成の断片を無効にします。同じ入力をクラウドに送信した可能性がある切り替え分は保留します。古い確認記録からの再開時には、前の品質判定を引き継がず、一時的に判定できなかった結果も保存しません。
- 意味解析のモデルを呼んだ後に進捗を保存できなかった場合、保留が原因と確認できる場合を除いて試行回数に数えます。送信前に拒否された依頼（LLMNotSent）は送信回数に含めません。
- 根拠: #874、#1405、mcs/core/patient_context_artifacts.py、mcs/patients/patient_context_refresh_readiness.py、mcs/patients/patient_context_refresh_work.py、mcs/patients/patient_context_refresh_save.py、mcs/semantic/semantic_drain.py、mcs/semantic/semantic_job_processor.py

#### 他職種向け共通基盤の宣言口拡張・薬局直書き撤去・設定解決分離・ファイル経路の権限検査強化

- Module に inference_contracts・audit_field_labels・visit_limit_rules 宣言口を追加し、薬局側の推論契約と監査項目表示名を pharmacy_module へ移設した。
- 適用開始日つきの訪問上限・間隔ルール表エンジンを homecare_visit_limits に共通化し、日数・回数の単位と薬局ルールの薄い委譲に対応した（#1343）。
- core.schedule.lunch_fallback の画面表示名・説明を事業所表記へ一般化した（キー名は不変）。
- mcs_util の分割プロバイダ設定解決（cloud_policy・semantic_jev の import）を mcs/ops/setup/provider_config_loader.py へ分離した（#1296）。
- local_chat_files の患者ファイル登録・取得経路に homecare_auth と起動時権限段の強制点を揃えた（#457）。
- ci/gates.py の homecare_core_neutral ゲートを強化し、mcs/homecare/core 配下の pharmacy 文字列リテラル参照を機械検知するようにした。
- 根拠: mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_inference_contract.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_visit_limits.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/homecare/pharmacy/pharmacy_visit_limits.py、mcs/core/mcs_util.py、mcs/ops/setup/provider_config_loader.py、mcs/ops/local_chat/local_chat_files.py、ci/gates.py

#### 地図・設定の文言を「事業所」に統一し、共通画面の職種分離と読み込み世代管理を整理

- 共通基盤の登録窓口（homecare_registry.js）と実行時状態（app_runtime.js）を分離し、職種モジュールをフック登録で組み込める構成に整理した。
- app.js の患者一覧・詳細読込みおよび office_status.js のモデル状態パネルの世代管理を sectionRuntime へ統一した。
- 訪問地図・ルート・設定画面の拠点表記を既定「事業所」（モジュール指定時はその名称）に一般化した。
- 根拠: mcs/views/local_chat/homecare_registry.js、mcs/views/local_chat/app_runtime.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/app.js、mcs/views/local_chat/pharmacy.js、mcs/ops/local_chat/local_chat_assets.py

#### 意味解析の承認と保存済みの結果を判定先に合わせて照合

- semantic_candidate に evaluation_fingerprint（評価・昇格承認用、candidate_fingerprint の互換実体）と runtime_meaning_fingerprint（実行時再利用用）を分離し、再利用件数（reused_count）と再評価必要件数（reeval_required_count）を分離記録できるようにした（#899）。
- 判定先を選ぶ規則を評価の対象に加えました。観測記録を取り込むときも実行時と同じモデルを照合し、結果と配信記録を一つの判定条件で確かめます。
- 使っていない定数 attachment_inference._CHECKPOINT_SCHEMA と extract_llm_prompts.FEWSHOT_SELECTION_VERSION を削除しました（#1407、#1408）。
- semantic_policy で Jev キー不在・mode 省略時の既定判定器を local とし、外部Jev送信可否（external_jev_send_allowed）とローカル可否（local_judge_available）を各1か所に統一して障害時の外部強制切替を防止した（#851 LP6）。
- semantic_fact_stages / semantic_job_audit / semantic_job_summary / semantic_job_assessment の canonical / shadow 重複分岐を semantic_publication の共通ヘルパーへ集約し、setup_wizard と文書群の残存クラウド・Jev前提表記をローカル基本へ整理した（#851 LP8/LP9）。
- 根拠: #899、#1407、#1408、#851、mcs/semantic/semantic_candidate.py、mcs/semantic/eval/semantic_snapshot_observations.py、mcs/semantic/semantic_policy.py、mcs/semantic/semantic_reprocess.py、mcs/semantic/semantic_publication.py、mcs/extract/attachment_inference.py、mcs/extract/llm/extract_llm_prompts.py、mcs/ops/setup/setup_wizard.py

#### 連絡の履歴が多い患者でも訪問前の連絡に追記できるよう修正

- 記録画面を開く際に、対象の訪問に結び付いた連絡を読み込みます。ほかの職員が先に追記していた場合は保存を止めます。
- 根拠: mcs/homecare/core/homecare_contacts.py、mcs/views/local_chat/contacts.js

#### 訪問の種類に合わせて用件と記録を表示

- 実施の記録に資格が必要な訪問でも、予定を入力できる人は下書きを一時保存できます。復元すると、申し送り、集金の有無、集金方法、金額が戻ります。登録するまで訪問の予定には反映されません。実施を記録するための資格とログインの条件は変わりません。
- 訪問の編集で「定期の訪問」から「配薬のみ」などに変更した場合も、変更後の種類で実施を記録できる人は、下書きから「実施」と実際の時刻、申し送りを復元できます。
- この版で選べる職種は薬局だけです。将来の職種追加に備え、薬局の用件や指図を別の職種の訪問に引き継がないようにしました。
- 薬局の「訪問記録」から患者を選ぶと、その患者の「訪問記録」タブが開きます。
- 連絡画面の移動先と記録の検索対象には、有効な職種の項目だけが表示されます。
- 一部の職種で履歴の印を取得できないときも、ほかの職種で確認できた印は表示されます。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/homecare_registry.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/pharmacy_visit_tasks.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/today.js

#### 訪問の報告書を作ると、文書一覧にも下書きが表示されます

- 訪問が「実施」になっていないときは、作成を止めている理由から対象の訪問を開けます。
- 「確定前に確認」で宛先ごとの書面を確認し、「○通を確定する」で確定します。「作成画面を閉じる」を押しても、作成済みの文書は残ります。
- 「報告書」を開いてから訪問を選んだ場合も、訪問記録を確定するとその訪問の文書欄が開きます。
- 書面の開閉に合わせて読み上げる操作名を変えました。確定と提供記録の一部が成功した場合は完了した通数と残りの通数を示します。応答が途切れた場合は宛先ごとに結果不明と未操作を区別します。
- 根拠: mcs/views/local_chat/pharmacy_report_set.js、mcs/views/local_chat/pharmacy_documents.js、mcs/views/local_chat/patient_documents.js、tests/views/local_chat_dom/suites/documents.js

#### 報告書を再確認した後も元の訪問記録を開けます

- 確定前の確認で患者の対応付けや宛先との関係が変わっていた場合は、古い案内を外して更新を促します。
- 報告書の版が変わった場合は、比較して選んだ入力を保って元の記録や引用の操作を新しい版に合わせます。比較や画面の更新だけで再送することはありません。
- 根拠: mcs/views/local_chat/document_editor.js、tests/views/local_chat_dom/suites/documents.js

#### 訪問連絡や進行の保存後も予定表の絞り込みを維持

- 見込みの読み込み中に比較元の処方が訂正、取消、追加された場合は、訪問前の画面を更新して確認してください。
- 根拠: mcs/views/local_chat/schedule.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/homecare/pharmacy/pharmacy_expected.py

#### 月の訪問件数を見たときの担当を日別の予定に引き継ぎます

- 実際の開始時刻を記録した訪問では、一覧と職員別の時間表で予定時刻と実際の時刻を見分けられます。時間表は予定時刻の順に並びます。
- 7日分の件数を取得できなかった場合も、選んだ担当と未取得の表示を残します。
- 根拠: mcs/views/local_chat/schedule.js、tests/views/local_chat_dom/suites/visits.js

#### 下書きの破棄を確認できないときに入力を保持

- 待機中に手動で期限を指定した場合は、入力を初期化しません。
- 根拠: mcs/views/local_chat/collab_composer.js

#### お知らせの期限判定と下書きを破棄した後の再入力を修正

- 破棄を待つ間に入力が変わった場合は、入力欄を初期化しません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/views/local_chat/collab_composer.js

#### 連絡の入力を破棄するときに伝える文面の下書きも破棄

- 確認画面で戻ったときは、連絡のメモも文面も残ります。
- 根拠: mcs/views/local_chat/record_forms.js

#### 記録中のお知らせを重ねて確認する操作を防ぎます

- ほかのお知らせは引き続き操作できます。確認の処理が終わったら「お知らせを更新する」を押して、最新の状態を確かめてください。
- 根拠: mcs/views/local_chat/today.js

#### 職員名簿が変わった後も連絡の下書きを破棄

- 同じ入力欄でも別の画面で更新した版は破棄しません。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/collab_composer.js

#### お知らせの確認が二重に残る問題を修正

- 確認を取り消した後や期限の翌日からは再び確認できます。
- 根拠: mcs/homecare/core/homecare_notices.py

#### 下書きを一時保存できなかったときの案内を訂正

- 入力を残すため、画面を閉じずに内容を確認してください。
- 根拠: mcs/views/local_chat/editor_drafts.js

#### ほかの連絡に返事を記録しても、書きかけのメモが残ります

- 一覧の更新を待つ間に入力を始めた場合も、更新の結果にかかわらず、同じ欄で入力を続けられます。
- 「連絡の返事待ちの表示を更新する」を押すと、入力を破棄する前に確認します。「戻る」を押すと、入力中の欄に戻ります。
- 根拠: mcs/views/local_chat/contacts.js、mcs/views/local_chat/today.js

#### 職員の追加後も連絡とタスクの入力を保って送信

- 送信や登録を押したときに、同じ職員の同じ入力欄で下書きの版が一致した場合だけ、その下書きを破棄します。別の画面で変更された下書きは破棄せず、送信や登録を止めます。
- 根拠: mcs/ops/local_chat/local_chat_drafts.py、mcs/views/local_chat/editor_drafts.js

#### 本文に退職者の職員IDがある個別連絡の宛先を保護

- 宛先を変更する場合は、最新の職員を確認し、職員ID付きの宛先を選び直してください。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_notifications.py

#### 「今日」でお知らせを確認しても、入力中の連絡が残ります

- お知らせの更新中に連絡を入力し始めた場合も、連絡を保存するか破棄してから一覧を更新できます。
- 「今日」を開いた後に職員を選んだ場合も、記録の結果が分からないときは、その職員が結果を確かめるためのボタンが残ります。
- 職員が交代した場合は、前の職員が記録の結果を待っていても、次の職員の画面では一覧を自動更新できます。
- 職員の交代、種類の絞り込み、巡回の開始、再試行で入力が失われる場合は、先に確認します。「戻る」を押すと、元の欄で入力を続けられます。
- 職員を選ぶ前に入力を始めた場合は、最初に職員を選んでも入力が残ります。
- 「入力を破棄して更新」を選ぶと、一覧の取得を待たずに入力欄が閉じます。別のお知らせの確認を記録している間は、「台帳のお知らせの表示を更新する」を押せません。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/contacts.js

#### 訪問記録の変換途中の文字を保存しないように修正

- 変換を確定すると下書きを自動で保存します。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js

#### 別の職員が保存した訪問記録の下書きへの上書きを防止

- 同じ文でも、今回の操作者が保存したと確認できなければ再送を止め、入力を残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/views/local_chat/pharmacy_record_checklist.js

#### 個別連絡の訂正時に同名の後任へ宛先が移るのを防止

- 宛先を確認できないときは「最新の職員を確認」を押し、本文の @氏名 を範囲選択して職員ID付きの宛先に置き換えられます。置き換えだけでは送信しません。
- 宛先のない本文や引用だけの連絡は、保存直前に無関係の職員が増えても、名簿の照合だけを理由に送信を止めません。
- 根拠: mcs/homecare/core/homecare_messages.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/collab.js

#### 訪問中に別の職員が更新した残薬への再送を防止

- 画面を離れるときも変換途中の単位は台帳に書き込まず、残薬欄で文字を変換しても薬歴の下書きは自動保存されます。
- 根拠: mcs/views/local_chat/pharmacy_residuals.js、mcs/views/local_chat/pharmacy_record_checklist.js

#### 患者情報のタブを切り替えた後もボタンの位置を維持

- 一時保存の案内をタブの外に表示します。下書きの保存内容や正式な登録手順は変わりません。
- 根拠: mcs/views/local_chat/editor_drafts.js

#### 下書きから送る直前にも職員の名簿を照合

- 患者情報では、主な病名に終了日を入力した途中でも、ほかの項目と一緒に下書きを復元できます。正式に保存する前に病名の指定を修正してください。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/views/local_chat/clinical.js、mcs/views/local_chat/collab.js

#### 頓用薬の未評価の記録を使用回ごとに確認

- 使用回を指定しなかった再評価は「使用回未特定」と表示します。引用や伝聞で未評価の使用記録は増えません。
- パソコンでも確認予定日を提案の状態と一緒に表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/views/local_chat/pharmacy_outcomes.js

#### 訪問前の確認で最後に選んだページを表示

- 確認欄を閉じて開き直すと、前回の指導記録を基準に先頭から表示します。入力の保存を待つ間に職員が変わった場合は原文へ移動しません。
- 根拠: mcs/views/local_chat/patient_sheet.js

#### 体験版では入力途中の下書き保存を停止

- 患者背景の再確認とその確定も体験版では実行できません。
- 根拠: scripts/development/careboard_demo/operations.json、scripts/development/careboard_demo/board_gateway.py

#### 患者情報の複数選択や追加した病名を下書きに保持

- 復元した内容は入力欄で確認できます。病名の登録や終了には、これまでどおり保存の操作が必要です。
- 根拠: mcs/views/local_chat/patient_profile.js、mcs/views/local_chat/clinical.js

#### 同じ連絡を二つの画面から送信するのを防止

- 送った連絡や返信を編集するときも、下書きの復元後に職員の名簿が変わっていれば保存を止めます。
- 結果が分からないときは「連絡・タスク」の「事業所内連絡」を更新して送信状況を確認できます。患者情報の入力中に下書きが見つかっても、タブを切り替えられます。
- 訪問ルートで手入力した移動時間は、同じ日と担当者で予定、地図、訪問順と保留の状態が一致した場合に限って復元できます。復元だけでは試算も予定への反映も行いません。
- 根拠: mcs/ops/local_chat/local_chat_drafts.py、mcs/views/local_chat/visit_route.js、mcs/views/local_chat/collab_composer.js

#### 処方に剤や薬を追加した後も入力を一時保存

- 検索で選び直した薬のコードや確認済みの印は引き継ぎません。復元後に薬と用量を確かめ、必要に応じて候補を選び直してください。調剤や日数の一括入力で、まだ表に反映していない内容は対象外です。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、mcs/views/local_chat/pharmacy_editor.js

#### 課題と根拠の監査記録を照合

- 記録する内容や操作方法は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_problems.py

#### 申し送りのない提案も確認予定日から再評価

- 「提案の再評価」を開くまで再評価の記録は読み込みません。訂正前の記録や、処方・提案の版が変わった記録の予定日は一覧に使いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/views/local_chat/pharmacy_outcomes.js、mcs/views/local_chat/patient_sheet.js

#### 薬剤年表の照会情報を従来の項目に限定

- 提案・照会の一覧と詳細では引き続き両方を確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_inquiries.py

#### 入力の復元前に下書きの期限と宛先を確認

- 連絡やタスクの下書きは、在籍している職員や氏名が変わると復元を止めます。送信結果が分からない場合の二重送信を防ぐため、新しい連絡の送信前に下書きを消します。消去を確認できない場合は送信せず、入力を画面に残します。
- 定期訪問の変更と当日の予定一覧で、同じ訪問の進行状況を一度の照会で確認します。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/views/local_chat/collab_composer.js、mcs/ops/local_chat/local_chat_drafts.py、mcs/homecare/core/homecare_series.py

#### 患者の記録を検索できないときの案内を修正

- 患者の背景情報を表示できなかった原因をログで区別するため、固定のエラーコードを4件追加しました。
- 根拠: mcs/core/error_codes.py、mcs/views/local_chat/patient_evidence_search.js

#### 報告書の印刷前に患者と宛先を照合し、出力と提供を別々に確認

- 薬の用量や総数量の単位が異なるときは換算せず、文面と台帳の値を並べて確認を求めます。担当者との関係が終了した宛先には出力できません。
- 報告書の点検で指摘された欄は、その場で開いて確定版の内容を確認できます。
- 同じ要求キーで印刷の操作が重複しても、出力の記録は増えません。印刷やPDF保存の成否、提供、転記は印刷画面を開いたことから推定しません。
- 原文か推論候補が4,000文字を超えると照合を保留します。元の記録や規則で作った下書きは切り詰めません。
- 根拠: mcs/homecare/core/homecare_document_review.py、mcs/homecare/pharmacy/pharmacy_report_status.py、mcs/views/local_chat/document_review.js

#### 患者ごとの解析状況を確認し、選んだ部屋の保留を解除

- 再確認には職員の承認が必要です。解析の一時停止中や、承認後に患者の紐付け、原資料、公開版が変わった場合は解除しません。保存済みの解析結果は残します。
- patient_context の --view status で取込・解析・作成・公開・次回の見通しを個別に読み取れます。--role は status で項目を絞り込み、background では従来どおり表示順だけを変えます。
- 同じ部屋を解除して紐付け直したときは、以前の対応に基づくまとめを使いません。原文が同じなら、各投稿の解析結果は再利用できます。
- 「関係機関」でMCSの所属を取得できなかった場合は、候補だけを再度取得できます。患者情報を変更する前の応答で「新しい候補はありません」と表示しません。
- 根拠: mcs/views/patient_brief.py、mcs/patients/patient_context_recheck.py、mcs/views/local_chat/ops.js

#### 訪問準備と薬局の記録を患者ごとに連携

- 職員が投稿を根拠に選ぶときは、その患者の閲覧範囲と投稿の版を保存時にも確かめます。
- 画面を開いただけで推論や外部送信は始まりません。
- 報告書の対象期間と確定手順は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_tables.py、mcs/ops/local_chat/local_chat_homecare.py

#### 患者の記録から訪問前の確認と根拠の検索を開く

- 「この患者の記録を検索」で対象の患者と期間を確かめ、原文を読んで検索結果に戻れます。
- 患者や閲覧範囲が変わったときは前の結果を使いません。
- 根拠: mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/index.html

#### 退院時の薬の照合で、根拠にした投稿の更新を確認

- 確認中に版が変わった場合は保存を止めます。
- 投稿を参照しない手入力には、MCSの取得を求めません。
- 根拠: mcs/ops/local_chat/local_chat_homecare.py

#### 追跡を終了した課題の確認予定を非表示に

- 評価履歴と申し送りの原文は引き続き読めます。
- 追跡中は、この患者の直近の確定計画を必要なときだけ参照できます。
- 計画の改訂や課題への自動転記は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_problems.py、mcs/views/local_chat/pharmacy_problems.js

#### 患者ごとに薬学的課題と根拠を記録

- 根拠が訂正されたり、閲覧できなくなったりした場合は以前の内容を表示しません。
- 処方や報告書の変更、推論、外部送信、既読化は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_problems.py

#### 登録内容から薬学的課題の経過と原文を確認

- 期間や種類で絞り込み、発生順と記録順を切り替えられます。
- 投稿を関連付けるときは、本人の部屋の直近25件から選んで原文を確認します。
- 表示による既読化、追加の推論や外部送信はありません。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、mcs/ops/local_chat/local_chat_homecare.py

#### 薬学的課題で根拠の版と次の確認事項を表示

- 課題の評価に続けて、関連付けた未解決の申し送りを1件表示します。
- 台帳の根拠が訂正された場合は、現在も閲覧できる有効な記録に限り、関連付け時と現在の版を示します。
- 以前の本文は表示しません。
- 根拠: mcs/views/local_chat/pharmacy_problems.js、mcs/homecare/pharmacy/pharmacy_problem_sources.py

#### 処方提案後の実施確認と再評価を別々に記録

- 訂正前の記録を残し、提案や処方の版が変わった記録は再確認の対象にします。申し送りは自動で完了しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/homecare/pharmacy/migrations/0055_intervention_outcomes.sql

#### 提案後の確認予定日を訪問日と分けて記録

- 確認期間より前の処方を参照する再評価でも、対象の処方行と版を確かめて薬のコードを照合します。
- 根拠: mcs/homecare/pharmacy/migrations/0056_intervention_review_date.sql、mcs/homecare/pharmacy/pharmacy_outcomes.py、mcs/views/local_chat/pharmacy_outcomes.js

#### 提案後の未評価の記録を訪問前に確認

- 関連付けた薬学的課題と提案は、同じ版の記録から相互に開けます。
- 次回の申し送りに結んだ提案は訪問前にも開けます。
- 閲覧だけでは実施や改善を記録せず、報告書への転記や外部通知も行いません。
- 根拠: mcs/views/local_chat/pharmacy_outcomes.js、mcs/homecare/pharmacy/pharmacy_outcomes.py

#### 投稿の読込み中でも検索結果の元の行に戻れます

- 患者、表示中のタブ、職員、閲覧範囲が変わったときは、前の検索結果には戻りません。
- 根拠: #1582、mcs/views/local_chat/patient_evidence_search.js

#### 患者の記録を検索し、該当箇所から原文を開けます

- 期間と種類を絞れます。取得できなかった情報源は一致なしと区別し、その情報源だけを読み直せます。
- 患者や職員を切り替えると検索語と結果を消します。検索語はURLや端末の履歴に残しません。検索に追加の推論や外部送信はありません。
- 根拠: #1582、mcs/views/local_chat/patient_evidence_search.js

#### 選んだ患者の訪問記録・処方・投稿を検索

- 期間は最長731日です。訪問日、処方の発行日、投稿日時で絞ります。薬学的課題は「登録内容」の「薬学的課題」で確認できます。情報を取得できないときは、一致する記録がない場合と区別します。
- 検索語はURLや履歴に残しません。検索に推論や外部送信は使いません。患者との対応や記録の版が変わったときは、検索し直す必要があります。
- 根拠: #1582、mcs/ops/local_chat/local_chat_evidence.py、mcs/homecare/pharmacy/pharmacy_evidence.py

#### 訪問の下書きで追記が未保存の間は保存済みと表示しないように修正

- 先に入力した内容の保存が終わっても、追記があれば未保存と表示します。
- 「今日」の出発・到着の記録では、保存結果に含まれる患者、担当、訪問の版と作成時刻も照合します。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_visit_tasks.js、mcs/views/local_chat/pharmacy_visit_run.js

#### 通信復旧時の自動保存で変換途中の文字を送らないように修正

- 変換中に古い保存結果が届いたときは未保存と表示し、確定後に変更した内容だけを保存します。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js、mcs/views/local_chat/pharmacy_residuals.js

#### 訪問記録と残薬を別の職員の名義で再送しないように修正

- 申し送りの再送にも同じ制限がかかります。
- 訪問終了の応答が届かないときは、台帳の実施状況を読み直します。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js、mcs/views/local_chat/pharmacy_residuals.js、mcs/views/local_chat/visit_run.js、mcs/views/local_chat/patient_visits.js、mcs/homecare/pharmacy/pharmacy_visit_run.py

#### 残薬の数を続けて変更したときに未保存の入力を見分けられるように修正

- 訪問の担当や予定が変わったときは古い画面からの自動保存を止めます。
- 保存結果の確認中に別の訪問の明細が届いても自動で送り直しません。
- 根拠: mcs/views/local_chat/pharmacy_residuals.js、mcs/homecare/pharmacy/pharmacy_residuals.py

#### 提案・照会と処方を見比べ、回答と結果の確定を区別

- 提案・照会、回答、結果の確定を日時とともに表示し、確定時の版を監査記録で確かめられない場合は時刻未確認と示します。
- 広い画面では処方を横に並べ、狭い画面でも処方のすぐ上に対象薬を示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_inquiries.py、mcs/views/local_chat/pharmacy_inquiries.js、mcs/views/local_chat/pharmacy_receipts.js、docs/specs/pharmacy-visit-run.md

#### 照会への回答と処方への反映を区別し、確定前に処方の版を照合

- 反映先の処方が選択後に変わったときは確定を止めます。
- ICTで受けた回答は、記録に結んだ原文を確認できます。
- 反映後に処方を訂正しても、反映時と現在の版を確認できます。
- 根拠: mcs/homecare/pharmacy/pharmacy_inquiries.py、mcs/views/local_chat/pharmacy_inquiries.js、mcs/views/local_chat/pharmacy_dispensing.js

#### 遅れて届いた処方箋の入力漏れと残薬の記録の食い違いを防止

- 出発前に受取をすべて処方に結んだ場合は入力作業を作りません。
- 薬歴や訪問の「残薬なし」と、未計数または残薬がある明細は同時に保存できません。
- 受取と残薬には訪問番号と記録の版を表示します。
- 患者や職員を切り替えた後に届いた候補は表示しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/homecare/pharmacy/pharmacy_receipts.py、mcs/homecare/pharmacy/pharmacy_residuals.py、mcs/homecare/pharmacy/pharmacy_records_reports.py、mcs/views/local_chat/pharmacy_receipts.js、mcs/views/local_chat/pharmacy_residuals.js

#### MCSの部屋を受け入れる際の二重登録を防止

- 新規登録と部屋の対応付けを一緒に保存します。担当と通知レベルはその後に個別に保存します。登録の結果が分からず再送したときは、担当や通知レベルの変更には進みません。
- 確認中に保留理由や同名の候補が変わった場合は、保存を止めます。別の職員がすでに対応付けていれば、現在の患者を表示します。
- 新規登録を選んでから登録済みの患者に戻った場合は、結ぶ患者を選び直します。
- 投稿の記録がない期間が設定日数に達した時点から、訪問予定のない部屋を整理の候補に含めます。通知変更の確定前に候補を再確認し、予定が追加されて対象から外れた部屋があれば変更を送信しません。既定の60日と通知の承認条件は変わりません。
- 根拠: #548、mcs/views/local_chat/link_intake.js、mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py

#### 処方元や取込状況が分からない場合の見込み日のお知らせを修正

- 受け取った処方箋の医療機関を特定できないときは、「受取あり・処方元未照合」に患者を1回だけ表示します。複数の処方元から届いたとはみなしません。処方箋を処方に結ぶと、ほかの処方元についても見込み日を確認し直します。
- 処方箋を受け取って処方を入力していない場合は、受取済みの人数に含め、該当する処方元を見込み日が近い処方の集計から外します。
- 処方の記録が止まったとみなす期間と、訪問前に薬が切れる見込みのお知らせの条件は変わりません。
- 根拠: #627、mcs/homecare/pharmacy/pharmacy_notices.py、mcs/homecare/pharmacy/pharmacy_expected.py

#### 訪問予定を月ごとに確認し、日付を選んで予定を開く

- パソコンでは予定の「変更」を7日分の一覧の別の日にドラッグすると、変更画面が開きます。日時や担当はこれまでどおり入力でき、保存前に変更内容を確認します。
- 予定を確認している間に別の職員が出発を記録した場合も、訪問日や決まっている開始時刻・担当は変わりません。未定の開始時刻や担当は個別に補記できます。
- 月表示では件数だけを取得します。日付を選ぶとその日の明細を取得し、患者情報から予定へ戻ると元の7日間と絞り込みを表示します。
- 根拠: mcs/views/local_chat/schedule.js、mcs/homecare/core/homecare_scope.py、mcs/homecare/core/homecare_visits.py

#### 患者情報の変更前の値とタグの付け外しを確認

- 更新日は患者情報全体のものです。基本情報でほかの職員と同じ欄を編集した場合は、内容を選んでからその欄へ戻ります。
- タグを付け外しして元に戻した場合も、古い画面からの保存を止めます。患者の基本情報だけを編集しても、タグの付け外しには影響しません。
- 根拠: #645、mcs/homecare/core/homecare_tags.py、mcs/views/local_chat/patient_profile.js

#### 訪問予定から処方の受取や調剤の進み具合を確認

- 調剤指図が複数ある場合は、その訪問に関係する一覧から作業を選べます。処方の訂正や調剤の差し戻しは、予定を更新すると反映されます。
- 受取や配達を確認できないときは未確認と表示します。配達の作業がすべて済んでも、患者本人が受け取ったかどうかは別に確認してください。
- 予定を見ても、作業は完了になりません。
- 根拠: #651、mcs/homecare/pharmacy/pharmacy_preparation.py、mcs/views/local_chat/pharmacy_parts.js

#### 訪問前に同じ投稿の引用をまとめて確認

- 患者の範囲を絞っているときは従来の一覧だけを表示します。自動整理の作成時刻と、一覧の全件数を示します。日程や担当の変更時には予定と閲覧範囲を確かめ直し、同じ根拠なら推論を繰り返しません。部屋の連携、原文、モデルや照合手順が変わると以前の結果を表示しません。通知・既読化・報告書の内容は変わりません。
- 根拠: mcs/homecare/pharmacy/pharmacy_brief_digest.py

#### 訪問前と処方の記録でMCSの薬の記載を照合

- 規格や日数の違いと、変更日が交付日前、規格や用法を確認できないなどの保留理由を分けて表示します。
- 投稿と処方の原文を開けます。
- 薬剤師が結果を記録しても処方や実使用の記録は変わりません。
- 根拠の変更時は再確認が必要です。
- 根拠: mcs/homecare/pharmacy/pharmacy_matching.py、mcs/views/patient_post_matching.py、mcs/views/local_chat/pharmacy_matching.js

#### 提案・照会でMCSの返事を確認

- 照会への直接の返信を優先して最大25件を調べ、対象が分からない投稿は回答候補に数えません。
- 回答欄には日時と根拠だけが入ります。
- 職員が要点を入力して保存するまで、回答や連絡の記録は変わりません。
- 電話などで先に回答を記録した場合は、届いた投稿で上書きせず、記録済みの回答を表示します。
- 回答の訂正時は、変更した項目と新しい訂正理由を確認できます。
- 根拠: mcs/views/inquiry_reply_view.py、mcs/homecare/pharmacy/pharmacy_matching.py、mcs/views/local_chat/pharmacy_matching.js

#### 午前の訪問で残った申し送りを午後の再訪でも確認

- 訪問時刻は実際の開始を優先し、なければ予定を使います。確認や持ち越しを記録するときも、元の訪問の版と順序を確かめます。
- 根拠: mcs/homecare/core/homecare_carryovers.py、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/visit_run.js

#### 訪問前の見込み日を表示するときの重複した読み込みを削減

- 見込みを一度表示する間に、同じ履歴を繰り返し取得しないようにしました。次に表示するときは最新の履歴を取得します。
- 根拠: #927、mcs/homecare/pharmacy/pharmacy_expected.py

#### 訪問前は前回の指導からの変化を表示

- 実施済みの訪問に確定した指導内容がある場合は、実際の開始時刻、予定時刻、訪問日の午前0時の順に使います。配薬だけの訪問、用務、取消、今回とその後の訪問は指導の起点から除きます。
- 直近の訪問への切替と、患者の状態や申し送り元の訪問を開く操作ができます。続きのページでも同じ比較の起点と日時を表示します。報告書と処方比較の対象期間は変わりません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_visits.py、mcs/views/local_chat/patient_sheet.js、mcs/views/patient_brief.py、mcs/views/local_chat_view.py、mcs/ops/local_chat/local_chat_homecare.py

#### 次回処方の見込みを待たずに訪問の準備を開始

- 訪問前の確認では、残薬を確認した訪問、退院後の薬の照合、症状と頓用の記録も開けます。見込みの読込みをやり直しても他の欄の入力は残ります。閲覧権限が失効したときは、表示済みの内容も消します。
- 残薬は手元に残る記録を先に5件まで表示し、6件以上なら台帳から総数だけを別に取得します。続きは必要なときに開けます。総数や見込みを待たずに原文から元の行へ戻れます。確認中に記録が変わったときは残薬の欄だけを更新できます。
- 根拠: mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/patient_sheet.js、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_residuals.py

#### 患者の状態を原文の版に合わせて表示

- 根拠の投稿と版を照合し、解析が一部にとどまる項目は未確認とします。新しい推論や通知は行いません。
- 根拠: mcs/views/patient_context_view.py、mcs/patients/patient_state_items.py

#### 患者の状態から項目別の経過を確認

- 日付の分からない報告は経過の末尾に表示します。元の投稿に戻れない場合は理由を表示します。職員や閲覧範囲が変わると、開いていた経過や件数、患者や原文への戻り先を消し、読込み中の結果も破棄します。新しい推論や通知は行いません。
- 根拠: mcs/views/patient_brief.py、mcs/views/local_chat/panels.js、mcs/views/local_chat/mcs.css、mcs/views/local_chat/app.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat_view.py、mcs/ops/mcs_local_chat.py

#### 退院時の照合で会議と投稿の訂正を確認できるようにした

- 訪問準備の一覧では投稿の再照合を待つ件数を示します。「退院時の薬の照合」を開くと元の版を照合します。計画書や報告書は変更しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_discharge.py、mcs/views/local_chat/pharmacy_discharge.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_symptoms.js

#### 退院時の指示と自宅の薬を訪問前の1枚から照合できるようにした

- 事務職員は資料を登録できます。照合の確定と対象外の判断は薬剤師に限ります。処方の自動変更、通知、外部送信は行いません。
- 根拠: mcs/homecare/pharmacy/pharmacy_discharge.py、mcs/homecare/pharmacy/migrations/0053_discharge_entries.sql、mcs/views/local_chat/pharmacy_discharge.js、mcs/views/local_chat/pharmacy_parts.js

#### 退院予定を延期・取消した後も、元の照会先と薬の差異を残す

- 照会に結び付けた時点の宛先を退院の記録に残します。回答の版が変わったときは、照合した薬を再確認の対象に戻します。
- 根拠: mcs/homecare/pharmacy/pharmacy_discharge.py、mcs/views/local_chat/pharmacy_discharge.js

#### 退院の根拠に選んだ投稿を再び開けるようにした

- 退院の記録には投稿の参照と版だけを保存し、本文は転記しません。
- 根拠: mcs/homecare/pharmacy/pharmacy_discharge.py

#### 訪問前に、症状と頓用の使用を薬の年表で見比べられるようにした

- 薬と日付を絞っても元の記録を同じ画面で確認できます。薬剤師は直接確認した使用回を選んで再評価に進めます。
- 根拠: mcs/views/local_chat/pharmacy_symptoms.js、mcs/views/local_chat/homecare.css、mcs/homecare/pharmacy/pharmacy_symptoms.py、mcs/views/patient_symptom_sources.py

#### 頓用の使用時刻が分からない記録と、要確認の記載を分けて表示する

- 日付を選ぶと、その日の回数と明細を確認できます。前日の使用への再評価は元の使用日と版を示し、当日の使用回数には含めません。
- 根拠: mcs/homecare/pharmacy/pharmacy_symptoms.py、mcs/views/local_chat/pharmacy_symptoms.js

#### 頓用の指示、実際の使用、再評価を区別して読み取る

- 選んだ患者の訪問記録、処方、使用確認、再評価、閲覧できる個人の部屋の記載を指定期間で読みます。未取得と未解析の範囲を分けて返します。
- 根拠: mcs/homecare/pharmacy/pharmacy_symptoms.py、mcs/views/patient_symptom_sources.py、mcs/patients/patient_state_items.py、mcs/views/patient_context_view.py

#### 指導計画の入力中に確定履歴と現在の資料を比較

- 台帳の病歴・保険・担当薬剤師・直近の処方（最大5件）に基準日を示します。依頼受付日、初回訪問日、見直し期限、次回訪問日を分け、過去の確定内容は当時の記載だけを表示します。
- 書面と台帳の照合で指摘があるときは、内容を確かめてから発行します。応答が途切れた場合は発行記録を確認でき、同じ要求で記録が重複するのを防ぎます。
- 発行記録は印刷、PDF保存、提供の完了を示しません。過去の紙面は保存しません。計画の見直しから訪問予約や請求が自動で行われることもありません。
- 根拠: #1583、mcs/homecare/pharmacy/pharmacy_care_plans.py、mcs/homecare/pharmacy/pharmacy_plan_document.py、mcs/views/local_chat/pharmacy_plans.js

#### 文書の欄ごとに元の記録と見比べ、報告の一覧へ戻れます

- パソコンでは文書を開くと編集欄が広がり、左に根拠、右に本文が並びます。スマートフォンでは「欄へ戻る」で入力していた箇所に戻れます。
- 「見比べ済み」の印はその画面だけに残ります。欄を編集すると印が外れます。根拠に変更があれば、該当する欄の印と以前の候補を消します。印は確定や承認には使いません。
- 患者の文書や報告の一覧から開くときは、患者、訪問、期間、宛先を照合します。対象期間を扱う文書がない場合は、期間を指定した作成ボタンを表示しません。開くだけで下書きを作成することはありません。
- 操作者や表示範囲を切り替えた場合は、前の応答で確認画面を開いたり、続けて下書きを作り直したりしません。範囲の切り替えを取り消した場合も、切り替え前の応答を使いません。
- 「報告の一覧に戻る」で、同じ月や訪問日、絞り込みを復元します。一覧を更新して同じ宛先の文書を確認できた場合に、元の行に戻ります。印刷対象の選択は引き継ぎません。
- 根拠: #1108、#1109、mcs/views/local_chat/document_editor.js、mcs/views/local_chat/homecare.css、mcs/views/local_chat/patient_documents.js、mcs/views/local_chat/monthly_outputs.js、mcs/views/local_chat/pharmacy_report_outputs.js、mcs/homecare/core/homecare_document_pipeline.py

#### 入力途中の内容を一時保存し、同じ対象の画面で復元できます

- 入力が止まってから約0.5秒後、入力が続くときは約3秒ごとに一時保存します。端末のブラウザには保存しません。外部サービスやAIへの送信もありません。
- 記録や権限の変更、ほかの画面との競合、通信の結果が不明なときは上書きを止めます。認証情報、承認のチェック、添付ファイル本体は復元しません。
- 根拠: mcs/views/local_chat/editor_drafts.js、mcs/ops/local_chat/local_chat_drafts.py、docs/guides/LOCAL_CHAT.md

#### MCSの投稿を読む画面と事業所内で対応する画面を分けました

- 「連絡・タスク」の「メッセージ」を「事業所内連絡」に変更しました。連絡の入力欄にはMCSに送信しないことを表示します。
- 通知の「絞込み」からMCSの投稿一覧を開けます。通知に届くMCSの新着は設定によって変わります。
- 投稿をもとに事業所内の連絡やタスクを作成し、元の投稿を開けます。閲覧範囲と通知の条件、既読の扱い、最初に開くタブは変わりません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/collab.js、mcs/views/local_chat/collab_composer.js、mcs/views/local_chat/notifications.js

#### 「今日」で処理結果を確認でき、外部対応の重複を防げます

- 「今日」を開き直すときや再接続後に一覧を更新するときは、記録の結果を確認してから、入力中の連絡を破棄するかどうかを選べます。
- 同じ投稿が複数の確認項目に出る場合も、外部対応の記録が反映されると、同じ画面で同じ対象への再登録を防ぎます。
- 別の依頼や更新された依頼には、引き続き対応できます。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/ui_kit.js

#### 訪問報告書で作成を再開する宛先と短縮文の根拠を確認

- 患者・訪問・宛先を照合し、操作者や表示範囲が変わった後に届いた材料を使いません。確定版の書面は変更しません。
- 既存の書面を残す場合も、元の記録に変更があれば宛先ごとにお知らせします。作成途中の変更では、再開前にすべての宛先を確かめるよう案内します。
- 転載だけを根拠にした承認は点検に使いません。承認した行に応じて薬剤師の確認と記録の不足を区別し、適用した行と版を出力時に記録します。
- 根拠: #1415、#1416、#1417、#664、mcs/homecare/pharmacy/pharmacy_visit_report_set.py、mcs/homecare/pharmacy/pharmacy_checklist_rules.py、mcs/homecare/pharmacy/pharmacy_report_shorten.py、mcs/views/local_chat/pharmacy_documents.js

#### 投稿の詳細で返信の取得をやり直しても、操作位置が残ります

- 添付や背景情報が後から表示されても、取得した返信や「ほかに保存済みの返信はありません」という案内が見える位置を保ちます。
- 再び取得に失敗したときの移動先は「もう一度読み込む」です。
- 待っている間に別の操作を始めた場合は、その操作を優先します。
- 根拠: mcs/views/local_chat/app.js、mcs/views/local_chat/ui_kit.js

#### 再接続後も関係機関の一覧で作業を続けられます

- 一覧を取得できないときは、欄内の「関係機関を更新する」からも再試行できます。
- 接続が戻った直後は、最初の読み込みが終わる前でも一覧を更新できます。
- 検索で選んだ機関が一覧にあれば、同じ機関を開きます。機関を閉じたり、別の機関を開いたり、検索条件を変えたりした場合は、一覧に戻ります。
- 操作者や表示範囲が変わった場合や、接続が再び切れた場合は、前の選択を引き継ぎません。
- 根拠: mcs/views/local_chat/organizations.js、mcs/views/local_chat/ui_kit.js

#### 検索で選んだ関係機関から操作を続けられるようにしました

- 検索結果から開く途中に接続が戻っても、職員一覧への自動切り替えを防ぎます。
- 読み込み中に別の操作を始めた場合は、そちらを優先します。
- 根拠: mcs/views/local_chat/organizations.js、mcs/views/local_chat/ui_kit.js

#### 患者の「MCS投稿」を開き直す手順を表示します

- 同じ投稿を再取得しても表示できない場合に、更新ボタンの場所を示します。
- 一時的な通信エラーでは、これまでどおりその場で再試行できます。
- 根拠: mcs/views/local_chat/homecare.js

#### 「更新する」と表示し、どの情報を取り直すかを明示

- 訪問準備では「投稿だけ更新する」、録音の欄では「会話の文字を更新する」を押すと、その欄の内容を確認できます。
- 伝達などの入力を破棄して同じ欄を更新するときは、確認画面に「入力を破棄して更新」と表示します。「戻る」を押すと入力は残ります。
- 提供の記録で確定版を確認し直すときは、欄内の「確定版の表示を更新する」を使います。入力した方法、日付、メモは残ります。
- チャットで本文を取得できていないときは、画面上部の「更新」か「更新あり」で取得状況を確かめるよう案内します。
- 保存や送信の結果が分からないときは、再操作の前に記録を確認してください。保存、送信、既読、承認の条件は変わりません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/visit_transcript.js、mcs/views/local_chat/document_delivery.js、docs/specs/interaction-model.md

#### 全体検索で同名の施設や関係機関を区別しやすくしました

- 説明のある検索結果では、名前と日時を並べて読めるように、説明の先頭にIDを添えます。
- 施設一覧の見出しを読み上げるときも、施設名に続いて施設IDを伝えます。
- 検索する範囲と一致箇所の強調は変わりません。
- 根拠: mcs/views/local_chat/search_all.js、mcs/views/local_chat/facilities.js

#### 「今日」の一覧で確認中の項目に戻りやすくなりました

- 一覧が変わったときは先頭から更新します。以前に表示した範囲を、最大10ページまで読み込みます。目的の項目が見つからない場合は、別の患者の項目に移りません。
- 「さらに表示」で続きが届くと、前のエラー表示が消えます。読み込み中に移動した場合は、移動先を優先します。
- 記録の結果が分からない間は、絞り込みや再試行をしても同じ画面で結果を確認できます。直前の記録を照合できない項目は巡回の対象から外れます。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/app.js、mcs/views/local_chat/ui_kit.js

#### 予定チェックで医療保険と介護保険の目安を比較

- 回数の例外や事業所の設定で保険の別によらず判定できる訪問は、比較の対象外です。
- 例外の目安が週の回数でも訪問の間隔でも、見出しと絞り込みには「例外対象者の訪問を確認」と表示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_checks.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/views/local_chat/pharmacy.js、docs/specs/facility-home-care-primary-sources.md

#### 連携先や更新の確認が止まった理由を区別

- 定義したコードだけを記録します。エラーに含まれる入力内容やファイルの場所は記録しません。患者の要約の評価や、更新と復旧の条件は変わりません。
- 根拠: mcs/core/error_codes.py、tests/core/test_error_code_registry.py

#### 入居先に登録した所属名と一致するMCS投稿を表示

- 今回の入居期間中の投稿で、本文を取得できたものが対象です。返信は含みません。所属名を複数の施設に登録した場合や、施設全体を閲覧できない場合は一致を表示しません。投稿者の在職や担当関係を推定せず、投稿や名簿の取得回数は変わりません。
- 根拠: mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/app.js

#### 予定表と患者ファイルで使える操作を台帳と画面で統一

- 渡した記録の打ち消しと予定表の再発行は、元の記録を残して追記します。取り下げた患者ファイルは開けません。以前のサーバーが操作の一覧を返さない場合は従来の表示条件を使います。
- 根拠: mcs/homecare/core/homecare_states.py、mcs/views/local_chat/state_actions.js

#### 名簿を使う台帳で意味解析の保留を記録できるように修正

- 台帳が作成する名簿の更新処理と定義が一致する場合だけ受け入れます。定義が異なる場合や一時的な処理がある場合は復旧を止めます。
- 根拠: mcs/core/ledger/member_observations.py、mcs/semantic/semantic_intake_unstored.py、mcs/semantic/semantic_intake_hold.py

#### 予定チェックで訪問日ごとの目安を表示

- 訪問日によって目安が変わる場合も、その日に適用した回数や日数を表示します。画面下の「判定の範囲と目安」も、訪問日ごとに保険の別や回数の例外を確認する説明に改めました。
- 根拠: mcs/views/local_chat/pharmacy.js、docs/specs/facility-home-care-primary-sources.md

#### 訪問記録の選択を外しても貼り付けた文を保持

- 別の段落だけを編集した場合は、選択を外すと、選択肢から入れた文だけが消えます。編集範囲が分からない場合は入力した文を残し、選択だけを外します。
- 根拠: mcs/views/local_chat/pharmacy_visit_choices.js

#### 訪問前に前回の指導記録からの変化を確認

- 「前回の指導記録から」を押すと、確定した記録に「指導の内容」がある直近の薬局訪問の開始時刻からMCSの変化を確認できます。対象は配薬だけの訪問を除く実施済みの訪問です。起点が同じときや該当する記録がないときはボタンを表示しません。依頼も選んだ時刻の前後に分けて表示します。処方、残薬、申し送りはそのままです。「前回の訪問から」で元に戻せます。
- 根拠: mcs/views/local_chat/patient_sheet.js、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 施設情報に夜間の看護体制とMCS上の所属名を登録

- 登録した所属名から投稿者や患者を自動で紐付けることはありません。連絡先の選択、通知、外部送信、既読の扱いは変わりません。
- 根拠: #571、mcs/homecare/core/migrations/0082_facility_shifts.sql、mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/facilities.js

#### 協力薬局への依頼に届いた返信が別の代行案件に反映される問題を修正

- 初回の取り込み時と職員が患者の部屋を確認した後の両方で、返信先の投稿と案件の対応を照合します。
- 根拠: mcs/homecare/pharmacy/pharmacy_cooperation_import.py

#### 入居中の患者の画面に施設の窓口を表示

- 当日の入居先と台帳で結んだ利用中の関係機関に代表電話があり、施設の入居者全員が閲覧範囲内のときに表示します。
- 施設または関係機関の連絡先のうち、氏名が空欄で、職種と時間帯があり、電話番号が代表電話と一致する窓口だけが対象です。同じ番号が個人の連絡先にもある場合は表示しません。
- 根拠: #571、mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/patient_sheet.js

#### MCSの部屋を受け入れる途中で操作者が変わったら、残りの保存を中止

- 対応付け、担当の登録、通知レベルの変更の前に、操作者と閲覧範囲を確認します。
- 根拠: mcs/views/local_chat/link_intake.js

#### クラウドAIの再試行で指定時刻より早い送信を防止

- Anthropicの429応答は、これまでどおり日時の指定だけでは再送しません。
- 根拠: mcs/llm/transport/llm_retry.py、mcs/llm/transport/cloud_client.py、mcs/semantic/semantic_jev.py

#### 薬局の訪問間隔と回数の目安を訪問日ごとに確認

- 検討中の制度変更は適用しません。目安を超えた場合も、訪問の登録や変更を止めません。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_limits.py、mcs/homecare/pharmacy/pharmacy_checks.py、mcs/homecare/pharmacy/pharmacy_requirements.py

#### 訪問記録で同じ文を手入力しても残し、保存結果が不明なときは案内

- 応答が途切れた後に別の端末で同じ本文を保存した場合も、自動で再送しません。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js、mcs/views/local_chat/pharmacy_visit_choices.js

#### クラウド解析の待機中も設定の変更を確認

- 対象を選んだときの設定や履歴と照合できない場合は、通常の待ち時間に戻します。最長5分の待ち時間には、待機中に設定や履歴を確認する時間も含めます。
- 根拠: mcs/llm/cloud_backlog.py、mcs/llm/cloud_history_scope.py、mcs/extract/llm/extract_llm_selection.py、mcs/semantic/semantic_due_selection.py

#### 投稿の確認記録を表示するときの照合を削減

- 表示時刻以降に行われた確認のうち、指定した時点で撤回されていないものを先に調べます。複数の部屋にまたがる通知や、投稿が別の部屋に移った場合も、これまでと同じ表示記録を使います。
- 根拠: mcs/views/confirmation_view.py、tests/views/test_confirmation_view.py

#### 抽出の品質チェックで使うAIに合わせて停止を通知

- 実行予定が15分以内で、今の抽出結果に未回答の質問がある品質チェックを停止の判定に含めます。
- ローカル判定や回答の再利用では、外部Jevの停止を解除しません。外部Jevに戻したときは、復旧を確認できるまで停止理由を表示します。
- 根拠: mcs/ingest/backlog_health.py、mcs/ingest/health_alert_text.py、mcs/semantic/semantic_qc.py

#### Jevの支払いエラーをまちそいの管理者に通知

- Jevの1日の利用上限と、旧形式の支払いエラーや利用上限の記録も引き続き判定します。
- 根拠: mcs/ops/local_chat/local_chat_notifications.py

#### 新着が続いても、保存できなかった添付資料を再び確認

- 新着、優先する患者の資料、履歴を調べる順番や、1回に調べる件数の上限は変わりません。
- 失敗後の待ち時間と再試行の上限、品質確認で解析を止める条件、クラウドへの送信条件、通知、既読化、承認条件、既定値は変わりません。
- 根拠: mcs/extract/attachment_ocr.py、mcs/extract/attachment_inference.py

#### 薬局を使っていない事業所のレポートと、無効にした職種の訪問の名前を直しました

- 薬局の表が1つもない台帳では、事業所レポートに薬局の節を出しません。表の一部だけがないときは、これまでどおり「取得できない」と示します。
- 保険の人数は共通の表から数えるので、薬局がなくても出ます。
- この版に宣言がない種類の訪問は「訪問」と表示します。統計では「訪問の種類を確認できません」と表示します。
- 報告書の点検表の対象にも、訪問の種類の名前を出します。
- 根拠: #1011、mcs/homecare/pharmacy/pharmacy_statistics.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_monthly.py、mcs/homecare/core/homecare_marks_routes.py、mcs/homecare/core/homecare_recipient_schedules.py、mcs/homecare/core/homecare_search.py、mcs/homecare/core/homecare_notices.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_reports.js、mcs/views/local_chat/statistics.js

#### 薬局に固有の表示名と判定を、薬局モジュールの宣言へ移しました

- 監査ログの種類の表示名は、モジュールが audit_kinds と audit_nouns で宣言します。無効にしたモジュールの過去の記録にも表示名が出ます。
- 患者の画面で未確認の部屋の確認を求めるかどうかは、モジュール名ではなく room_confirmation の宣言で決めます。
- 発行時刻つきの受付番号を使う操作は、モジュールの経路の登録で dated_request_key を宣言します。受付番号の検査と保存期間（24時間）は変わりません。
- 設定画面の見出しは、サーバーが返すモジュールの表示名から作ります。
- 根拠: #1011、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_history.py、mcs/homecare/core/homecare_write_requests.py、mcs/homecare/core/homecare_registry.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/views/local_chat/settings.js

#### 定型投稿の取込みが時間切れになった回に、投稿を読み飛ばすことがある問題を修正

- 投稿の処理中に時間切れになった取込みは、読み取り位置・監査・取込み結果を保存せず、持ち越し（deadline_deferred）として記録します。
- 保存を終えた後、残件数を数える間に時間切れになった場合も持ち越しと記録しますが、取込み結果は保存済みで、次の回はその続きから読みます。その回の取込み件数は実行記録に出ません。
- 本文の不備などで取り込めない投稿は、これまでどおり1件だけ失敗と記録し、後の投稿の取込みを続けます。
- 取込みが2つ以上のとき、実行記録の run.elapsed_s と run.overshoot_s を、取込みごとの割り当てではなく導出全体の期限から計算します。取込みが1つのときの値は変わりません。
- 根拠: #1019、mcs/homecare/core/homecare_post_imports.py、mcs/ingest/run_stage_budget.py、mcs/ingest/run_derive.py

#### 複数の職種の定型投稿を順に取り込めるように変更

- この版に入っている取込みは、薬局の1つだけです。
- 取込みが2つ以上のときは、残り時間から求めた件数（最大200件）を取込みの総数で割り、各取込みが読む投稿の上限を決めます（最低1件）。取込みを始めるたびに残り時間を残りの取込みで等分し、余った時間は後の取込みに回します。結果・エラー・持ち越しは取込みの符号ごとに記録します。
- 取込みの宣言が無い構成で飛ばす理由 pharmacy_module_disabled は変わりません。
- 根拠: #1019、mcs/ingest/run_derive.py、mcs/homecare/core/homecare_modules.py

#### 文書の候補を原文と照合する長さの上限を4,000文字に変更

- 書面と記録の照合（出力前の確認）の上限は、1項目20万文字のままです。
- 根拠: #1105、mcs/homecare/core/homecare_document_checks.py、mcs/homecare/core/homecare_precheck.py

#### 保留になった短縮案を、理由を見て採用できるように

- 保留の文は、薬剤師が見比べた訪問記録の版が変わらない間だけ書面に使います。訂正や担当の交代の後に同じ文を使うときは、もう一度見比べて採用し、保存します。書面の作成中に採用した文も、初めての採用か採用し直しかにかかわらず、見比べた記録の版が同じなら次の作り直しで使います。版が違うときと、まだ一度も作成していない書面では全文のままなので、作成後にもう一度採用してください。
- 見比べ直して同じ値で保存した項目は、どの項目かを監査に残します。文の内容は監査に残しません。
- 書面に載せる内容の選び方が変わって作り直しが要るときの説明を、処方と短縮案のどちらにも当てはまる文にしました。
- 紙面に入力欄がある項目の候補は、ボタンで入力欄に写し、人が「変更を保存」を押すまで保存しません。入力済みの文は置き換えません。
- 候補の作成中は Escape キーでもやめられます。文書の1行の入力欄で Enter キーを押しても、画面は送信も移動もしません。
- 根拠: #1108、mcs/views/local_chat/document_editor.js、mcs/homecare/pharmacy/pharmacy_report_shorten.py、mcs/homecare/core/homecare_document_pipeline.py、mcs/homecare/core/homecare_documents.py

#### 作成した文書の一覧を期間からも開けるように変更

- 文書の「確定する」「取り下げる」「訂正する」は、サーバーが返す状態の表で変えられるときだけ出す。今の表では、出る条件は変わらない。
- 在宅ケアの共通部分が職種のモジュールを直接読み込むと、静的検査（ci/gates.py）が不合格にする。
- 根拠: mcs/views/local_chat/patient_documents.js、mcs/views/local_chat/document_editor.js、ci/gates.py

#### 文書の推論の候補を採用したかどうかを、本文なしで台帳に記録

- 候補を作った職員が30日以内に確定したときだけ記録します。候補が無い・別の職員が確定した・期限を過ぎたときは、記録せずに確定します。
- 記録は消さずに残します。記録を書けないときは、監査を書けないときと同じく確定を取り消します。
- 生成の束縛（30日で消える一時的な記録）に、候補の digest と検査の結果を残します。
- 根拠: #1111、mcs/homecare/core/homecare_document_feedback.py、mcs/homecare/core/migrations/0067_document_feedback.sql、docs/specs/homecare-document-feedback.md

#### 文書の候補の修正を、文体・書式だけの違いかどうかで分類

- 数字・単位・否定・推量・主体・時期・薬名や診断の語が違う修正は、文体や書式の違いとは認めません。
- 候補の本文は残さず、比べるための digest を生成の束縛（30日で消える一時的な記録）に足します。
- 束縛の全体が壊れているとき、1つ前の候補と比べて記録していた問題を直しました。この場合は記録しません。
- 根拠: #1112、mcs/homecare/core/homecare_document_feedback.py、docs/specs/homecare-document-feedback.md

#### 文書の表し方の候補を集めて承認する仕組みを追加

- 候補にするのは、直近90日に異なる患者3人以上で同じ表し方に直した場合だけ。同じ患者への反復は1人と数え、範囲の中で直し方が割れたときは候補にしない。
- 資格や事業所全体の候補には、異なる職員2人以上の修正が要る。
- 集める・承認・見送りは、管理者が職員認証付きのまちそいで行う。承認と見送りは理由を必須とし、監査の記録に残る。
- 候補と監査に、文書の本文と患者は残さない。候補は作ってから90日で期限が切れる。
- 修正の分類で、改行以外の行の区切りの後にある見出しを、書式だけの違いと数えないようにした。
- 候補を集めた結果は、0件のときも欄の中に表示する。
- 根拠: #1113、#1112、mcs/homecare/core/homecare_document_adaptations.py、mcs/homecare/core/homecare_adaptation_routes.py、mcs/homecare/core/homecare_document_feedback.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/migrations/0069_document_adaptation_proposals.sql、mcs/views/local_chat/document_adaptations.js

#### 承認した文書の表し方を下書きに使う仕組みを追加

- 承認と適用は別の操作にする。適用・停止・前の版へ戻す操作は、管理者が職員認証付きのまちそいで行い、理由を必須とし、監査の記録に残る。
- 適用した表し方は90日で期限が切れ、標準へ戻る。
- 職員・資格・事業所の範囲で値が食い違うときは、どれも使わずに標準で作り、設定の画面と文書に示す。
- 表し方が停止か期限切れになるか、下書きを作った職員がその資格を失うと、それを使った確定前の下書きは作り直すまで確定できない。確定した文書は変わらない。
- 更新などで使えなくなった表し方は、標準へ戻しつつ設定の画面に「今は使えない」と示し、停止できる。
- 表し方で変えられるのは、文書の種類ごとに宣言した型付きの値だけ。必須の欄・検査・宛先ごとの欄・確定の資格は変えられない。
- 根拠: #1114、mcs/homecare/core/homecare_adaptation_rules.py、mcs/homecare/core/homecare_adaptation_routes.py、mcs/homecare/core/homecare_document_adaptations.py、mcs/homecare/core/homecare_document_pipeline.py、mcs/homecare/core/homecare_documents.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/migrations/0072_document_adaptation_rules.sql、mcs/views/local_chat/document_adaptations.js、mcs/views/local_chat/document_editor.js

#### 文書の下書きを合成資料で評価し、変更の前後を比べる手順を追加

- 既定では模擬の応答だけを使い、空の一時フォルダで実行する。実際の台帳・設定・薬の辞書は読まない。
- 件数と分母を指標ごとに示し、1つの点数にまとめない。資料・分母・推論の種類が違う報告は比べない。
- 実機のモデルでの実行には、これまでの評価と同じ人の確認と理由が要る。報告は比較用で、用途の承認には使えない。
- 定期処理と製品の画面からは呼び出さない。
- 根拠: #1115、mcs/homecare/eval/homecare_document_bench.py、mcs/homecare/eval/homecare_inference_bench.py、evaluation/homecare_document_cases.json

#### 未応答の検出を職種を引数に取る共通の処理に整理

- 新しい職種の検出は有効にしていません。
- 保存済みのシグナル、対応の記録、外部出力の種別名は変わりません。
- 根拠: mcs/signals/signal_detectors.py

#### 使われていない訪問提案と外部ルート計算の処理を削除

- 更新前から開いたままの画面が古い訪問提案を求めた場合は、これまでどおり画面の再読み込みを求めます。
- 以前の外部サービス用の設定ファイルは形式だけを確かめ、鍵と住所を保持しません。外部用と端末内計算の項目が混ざった設定では、これまでどおり起動を止めます。
- 算定要件の確認では、薬局からの距離を保存済みの薬局の位置だけで計算します。画面が送っていなかった、位置を一時的に指定する引数を外しました。
- 地点の登録・ルート・訪問提案・地図の更新の権限は変えていません。
- 根拠: #1152、#1150、mcs/homecare/core/homecare_route.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_proposals.py、mcs/homecare/core/homecare_locations.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_requirements.py

#### 訪問予定の対象患者を訪問日の入居先でそろえた

- 7日分の件数は、日ごとにその日の入居先で数えます。
- 範囲外の患者の訪問・会議・巡回は、画面で隠すのではなくサーバーが返さないようにしました。起動時の閲覧範囲の制限は変わりません。
- 一部の患者だけが範囲に入る巡回は、これまでどおり訪問ごとに表示します。
- チャットの「訪問の順に開く」も、選んだ範囲の訪問と巡回だけをサーバーから受け取ります。
- 巡回に追加する入居者の候補も、巡回日の入居先で絞り込みます。
- 「自分の担当」で絞ったときは、これまでどおり現在の担当で判定します。患者情報を開けるかどうかも、これまでどおり今日の範囲で判定します。
- 訪問日には範囲に入り、今日は範囲外の患者を一覧で押したときは、画面を移さず、その行に理由と「患者の範囲」を「全体」にすると開けることを表示します。時間表・巡回・会議・薬局業務・訪問の後工程・ほかの未集金の訪問から開くときも同じです。
- 根拠: mcs/homecare/core/homecare_scope.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_visits.py、mcs/views/local_chat/schedule.js、mcs/views/local_chat/chat.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_parts.js、mcs/views/local_chat/pharmacy_visit_run.js、mcs/views/local_chat/pharmacy_visit_tasks.js

#### 訪問の職種に応じて「実施」「中止」の候補を絞り込むように修正

- 有効な職種に報告の語が1つもない場合、「その他の訪問」では職種の語で投稿を絞り込まない。
- 日付・部屋・「実施」「中止」の判定と、候補を人が採用する手順は変わらない。
- 根拠: mcs/homecare/core/homecare_post_suggestions.py、mcs/homecare/core/homecare_modules.py

#### 職種モジュールが印刷・CSVの帳票を足せる仕組みを追加

- モジュールは帳票の表示名・形式（印刷・CSV）・項目・範囲の検査・行の作り方を宣言します。操作者の検査、CSVの数式対策と文字コード、出力の記録は共通の処理を通ります。
- 宣言にない帳票、別のモジュールの名前空間の帳票、形の違う帳票は起動時に拒みます。無効にしたモジュールの帳票は出力できませんが、過去の出力の名前と項目名は履歴に残ります。
- 根拠: #1177、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_report_contract.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/schedule.js、mcs/views/local_chat/staff.js

#### 事業所の休業日・祝日を登録できる設定を追加

- 登録・削除・年の確認は管理者だけができ、監査の記録に残る。ほかの画面で先に変わっていたときは保存しない。
- 祝日は人が登録する。外部からは取得しない。
- 登録を確認済みにしていない年は、計算の結果に未確認の印を付け、祝日がないとは扱わない。
- 期間の開始が終了より後のときのエラーは、ログに `invalid_period` と記録する。
- 根拠: #1178、mcs/core/error_codes.py、mcs/homecare/core/homecare_calendar.py、mcs/homecare/core/homecare_calendar_routes.py、mcs/homecare/core/migrations/0068_office_calendar.sql、mcs/views/local_chat/office_calendar.js

#### 他の事業所の訪問の種類を職種モジュールが宣言できる仕組みを追加

- 宣言にない種類の登録と、無効なモジュールの別の種類への変更は拒みます。
- 患者の画面と検索は、無効にしたモジュールの種類にも表示名を出します。
- 往診への同行を予定できるのは、これまでどおり種類が往診の予定だけです。
- 根拠: #1179、mcs/homecare/core/homecare_external_visits.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_search.py、mcs/homecare/core/migrations/0071_external_visit_kinds.sql、mcs/views/local_chat/coordination.js

#### 定期・緊急・記録対象の訪問を職種ごとの宣言で数えるように変更

- 訪問ルートの自動提案は、薬局の機能が有効なときに表示する。薬局だけを使う環境の表示は変わらない。
- 処方の未着などのお知らせ3種類と、次回処方などの見込み日3種類の名前を先に登録した。お知らせの行や日付はまだ増えない。
- 画面へ渡す設定情報に、文書の種別ごとの対象（document_subjects）を加えた。
- 根拠: mcs/views/office_report_homecare.py、mcs/homecare/core/homecare_stats.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/views/local_chat/visit_route.js

#### 外から受け取った文書の台帳を、職種モジュールが使えるように追加

- 記録は追記だけで残します。新しい版を記録しても前の版は一覧に残り、誤りは打ち消しの記録で取り消します。新しい版を打ち消すと前の版が今の版に戻ります。前の版が通知の対象なら、以前に確認済みにしていても期限のお知らせが再び出ます。
- 相手の名称は受け取ったときのものを残します。あとから事業所の名称を変えても変わりません。
- 起動の範囲外の患者の記録は、読取りも追加も打ち消しもできません。版の名前・メモ・相手の名称は監査ログに写さず、版の名前とメモは記入の有無だけを残します。
- 残すのは写しの記録だけです。正本の作成や外部への送信はしません。
- 増えた表（received_documents）はバックアップの件数の照合に含めます。
- 根拠: #1181、mcs/homecare/core/homecare_received_documents.py、mcs/homecare/core/homecare_received_routes.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_notices.py、mcs/homecare/core/homecare_outlook.py、mcs/views/local_chat/received_documents.js

#### 受け取った文書を指示書として記録できるように追加

- 有効期間は、開始と終わりの両方の日を含めて数えます。上限の日数や月数は、職種モジュールが種類ごとに決めます。
- 受領の記録と医師名は一緒に保存します。途中で失敗したときは、どちらも残りません。医師名は監査ログに写さず、記入の有無だけを残します。
- 新しい版を記録すると前の版のお知らせは消え、その新しい版を打ち消すと、前の版のお知らせがまた出ます。
- 有効期間の終わりが開始より前のときと、上限を超えるときで、入力欄の説明を分けました。必須の日付が空欄のときは「入力してください」と案内します。
- 「受け取った文書」の読込み中と、最初の読込みに失敗したときは「＋ 受け取りを記録」を出しません。文書の種類を宣言した職種を無効にした構成で、記録できないのにボタンが見えていました。
- 薬局の計画書にある医師の指示は、これまでどおりです。
- 増えた表（received_orders）はバックアップの件数の照合に含めます。
- 根拠: #1182、mcs/homecare/core/homecare_orders.py、mcs/homecare/core/homecare_received_documents.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/received_documents.js、mcs/views/local_chat/record_forms.js

#### 会議の種類ごとの項目を職種モジュールが持てる仕組みを追加

- 職種の項目と会議は同じ取引で保存し、片方が失敗すればどちらも保存しません。版は会議の版を共用します。
- 項目の記録がある会議の種類は変更できません。無効にした職種の種類では共通の項目だけを表示し、編集できない理由を示します。記録は残します。
- 項目を読み込めないときは会議の画面にそのことを表示し、保存しても元の項目を変えません。
- 照会回答書の題名には、職種が宣言した会議の種類の名前を使います。
- 根拠: mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_meetings.py、mcs/homecare/core/homecare_api.py、mcs/views/local_chat/meetings.js

#### 施設の入居者ごとの申し送り項目を1画面で確認できる機能を追加

- 職種モジュールは省略できる hook facility_sheet で入居者ごとの項目を返せる。読めなかったモジュールは名前を表示する。
- お知らせと申し送り項目は、1つの職種モジュールの処理がどの種類の例外で失敗しても、ほかの職種の分を表示し、失敗した職種の名前を示す。
- MCSの表示範囲の外にいる入居者は、氏名・患者ID・人数を返さず、該当する人がいることだけを表示する。
- 同じ姓の入居者には、居室と、フリガナか生年月日を添える。病名は載せない。
- 臨時の処方は前回の処方と比べず、件数を表示する。
- 入居者の患者情報を開いて「（施設名）の申し送り項目へ戻る」を押すと、日付・ユニット・スクロール位置が元に戻る。戻る前に利用を終えたユニットは選べないため、すべてのユニットを表示する。
- 根拠: #1184、mcs/homecare/core/homecare_facility_sheet.py、mcs/homecare/core/homecare_facility_sheet_routes.py、mcs/homecare/pharmacy/pharmacy_facility_sheet.py、mcs/views/local_chat/facility_sheet.js

#### 施設や関係機関が確認した事実を、渡した版と一緒に残せるように追加

- 記録する場所は、施設の「伝達と確認」、患者の登録内容の「伝達と確認」、予定表を渡した履歴の下です。相手から聞き取った氏名か役職と、確認した日を入れます。
- 外部の人が台帳にログインする画面や、相手への送信は追加していません。電話の結果や折り返しの予定は、これまでどおり「連絡の記録」に残します。
- 職種モジュールが伝える内容の種類を宣言すると、施設や関係機関へ伝えたこと自体も、そのときの版と一緒に記録できます。いまの薬局モジュールは宣言していないため、この登録欄は出ません。
- 記録は追記だけで残し、誤りは打ち消しの記録で直します。要約と、確認した人の氏名・役職は監査ログに写しません。
- 起動の範囲外の患者の記録は、読取りも追加も打ち消しもできません。範囲外の患者を含む予定表は、渡した日と確認の状態だけを表示します。予定表の「渡した履歴」でも、方法と記録日時は出しません。施設・関係機関に渡した予定表のメモは事業所全体の起動だけに表示し、ほかの起動では、メモの有無をそこで確かめるよう案内します。
- 増えた2つの表（communications、communication_confirmations）は、バックアップの件数の照合に含めます。
- 根拠: #1185、mcs/homecare/core/homecare_communications.py、mcs/homecare/core/homecare_communication_routes.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/communications.js、mcs/views/local_chat/facilities.js、mcs/views/local_chat/recipient_output.js、mcs/views/local_chat/patient_register.js

#### 薬局を使わない事業所のための、保険の期間の登録画面

- 期間が重なる登録や、ほかの人が先に直した記録への保存は受け付けません。入力した内容は画面に残ります。
- 薬局の以前の登録がまだ移っていないときは、その旨と、薬局を有効にする必要があることを示し、入力欄を出しません。未登録とは表示しません。
- 読み込めなかったときも未登録とは表示せず、読み直しのボタンを出します。
- 登録と修正に使う権限、保存前の確認、変更履歴の種類（coverage.* と pharmacy.coverage.*）は変わりません。
- 根拠: #1186、mcs/views/local_chat/patient_coverages.js、mcs/views/local_chat/pharmacy_insurance.js、mcs/views/local_chat/patient_register.js、mcs/homecare/core/homecare_coverages.py、mcs/homecare/core/homecare_tables.py

#### 保険の別（医療・介護）を職種共通の患者の記録へ移動

- 登録済みの期間は、番号・版・内容を変えずに全件を写します。介護保険の確認記録と、保存済みの文書の根拠は、同じ期間を指したままです。
- 元の表の行は消しません。控えとして残し、書き込めないようにします。
- 薬局を無効にした台帳に、まだ写していない薬局の登録が残っている間は、職種共通の経路からの登録と変更を拒みます（coverage_migration_pending）。薬局を有効に戻して台帳を開くと写しが済み、登録できるようになります。
- 写しが済むまで、統計の「保険の登録なし」は表示しません。業務月報の「利用中の患者・現在」は、保険の人数を0人と出さず、まとめて集計不可とします。
- 変更履歴の種類は、薬局の経路では従来の pharmacy.coverage.*、職種共通の経路では coverage.* です。
- 増えた表（patient_coverages）はバックアップの件数の照合に含めます。
- 根拠: #1186、mcs/homecare/core/homecare_coverages.py、mcs/homecare/core/homecare_coverage_routes.py、mcs/homecare/pharmacy/pharmacy_coverages.py、mcs/homecare/core/migrations/0079_patient_coverages.sql、mcs/homecare/pharmacy/migrations/0050_coverages_to_core.sql

#### 訪問を日数で数える予定チェックの仕組みを追加

- 中止した訪問は数えない。翌日に終わる訪問は開始日に数える。
- 期間の端にかかる週・月は、選んだ期間内の訪問だけを数える。
- 目安を超えても予定の登録は止めない。
- 根拠: mcs/homecare/core/homecare_counting.py、mcs/homecare/core/homecare_checks.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/schedule_checks.js

#### 1件の訪問に、同行する職員を選んで記録できるように

- 同行にできるのは、職員の台帳にいる在籍中の職員です。主の担当本人と、同じ人の重複は受け付けません。同行の職員を主の担当に変えるときは、先に同行から外します。
- 訪問予定のカード、時間表、巡回、患者の訪問の履歴に、同行する職員の名前が出ます。時間表ではそれぞれの列に1件ずつ出ます。職員で絞り込んだときの件数は主の担当の分だけを数え、同行の分は「同行 1」のように分けます。
- 空き時間の検索では、同行の職員の予定と重なる候補に「同行の職員と重なります」と表示します。候補からは外しません。
- 職員で絞り込んだ訪問一覧の印刷・CSVは、同行する訪問も含むようになります。同行がいる訪問では、担当の欄に同行する職員の名前も出ます。職員で絞り込んだ地図にも、同行する訪問の地点が出ます。同行だけの地点は、ルートの準備の「残りNか所」と「次の未確認へ」には数えません。
- 同行する職員には通知を送りません。
- 1日の目安の件数、統計の「職員の負荷」の週の件数、職員を無効にする前の「今後の予定訪問」の件数には、同行の分も数えます。週40件の確認は、主の担当の分だけを数えます。
- 同行がいる訪問は、ルート案で時刻を動かさず、担当なしの訪問の割当ての候補にも出しません。開始時刻が未定の訪問は、ルート案で時刻を決めず、理由を付けて対象から外します。その日の案は、訪問予定で開始時刻を入れるまで予定に反映できません。
- 巡回の担当を、その巡回の訪問に同行している職員へ変える操作は受け付けず、該当する患者を示します。
- 巡回と繰り返し予定から作る訪問には、同行を写しません。まとめての操作を取り消すと、同行も元に戻ります。同行だった職員が退職しているときは、その訪問を戻しません。
- 同行の職員に資格を求めるかは、職種モジュールが訪問の種類ごとに宣言します。薬局モジュールは求めません。
- 同行の追加と解除は変更履歴に残します。増えた表（visit_staff）はバックアップの件数の照合に含めます。
- 根拠: #1188、mcs/homecare/core/homecare_visits.py、mcs/homecare/core/homecare_schedule.py、mcs/homecare/core/homecare_checks.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_local_route.py、mcs/homecare/core/homecare_route_candidates.py、mcs/homecare/core/homecare_constraints.py、mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_outputs.py、mcs/homecare/core/homecare_visit_map.py、mcs/views/local_chat/visit_companions.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/schedule.js

#### 複数の職種で使う共通の資格を追加

- 共通の資格は、それを使う職種の機能が有効なときだけ職員の画面で選べる。
- 職種の機能を無効にしても職員の資格は残り、画面には符号ではなく資格の名前を表示する。
- 同じ名前の資格が2つになる職種の組み合わせは、起動時に拒む。
- 画面へ渡す設定情報に、資格の表示名（qualification_labels）を加えた。
- 根拠: mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/homecare.js

#### 利用者ごとの工程（進み具合と期限）を職種モジュールが宣言できる仕組みを追加

- 宣言にない状態への変更は拒みます。別の人が先に変えていたときも上書きせず、読み直しを求めます。
- 宣言で資格を求めた状態へ変えるには、職員認証でのログインとその資格が要ります。起動の範囲外の患者の工程は、読取りも変更もできません。
- 期限の営業日は、事業所に登録した休業日・祝日で数えます。登録を確認済みにしていない年が入るときは、その旨を表示します。
- 月ごとの工程は、記録がなければ、期限を宣言した月の次の月末まで知らせ、患者の画面からその月の分を始められます。患者を登録した月より前の分は知らせません。
- 変更の履歴は追記だけで残します。理由・メモは患者の履歴に残し、監査ログには写しません。
- 宣言から外れた状態のまま残った記録は、進められないため、お知らせと予定チェックには出しません。患者の画面には残ります。
- 増えた表（patient_workflows・patient_workflow_events）はバックアップの件数の照合に含めます。
- 予定チェックで工程の項目を確認済みにするときは、訪問予定ではなく工程についての確認文を出します。
- 根拠: #1190、mcs/homecare/core/homecare_workflows.py、mcs/homecare/core/homecare_workflow_routes.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/homecare_notices.py、mcs/homecare/core/homecare_checks.py、mcs/homecare/core/migrations/0070_patient_workflows.sql、mcs/views/local_chat/patient_workflows.js

#### 記録の保存期間を設定で持ち、過ぎた記録を示す仕組みを追加

- 期限は完結の日から数えて同じ月日までで、当日は期間内、翌日から「過ぎた」とします。2月29日に完結した記録は、うるう年でない年では2月28日が期限です。
- 完結の日がない記録は「完結の日が登録されていません」と示し、期限を推測しません。期間が未設定の種類は表示しません。
- 設定を変えても記録は消えません。既存の削除処理（録音・取り下げたファイル・再送用の応答）はこの設定を使いません。
- 根拠: #1191、mcs/homecare/core/homecare_retention.py、mcs/homecare/core/homecare_retention_routes.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/patient_sheet.js

#### 在宅ケアの機能別の経路を1か所で合流させる構成に整理

- 経路の一覧・段階・患者の範囲の検査・画面へ返す符号の集合は、変更前と同じです。
- 根拠: #1198、mcs/homecare/core/homecare_routes_extensions.py、mcs/homecare/core/homecare_transcript_routes.py、mcs/homecare/core/homecare_api.py

#### 訪問前の連絡を訪問ごとに記録

- 不在・留守電・折り返し待ちは、連絡の画面から1回押すと保存します。連絡がついたときは、この日時で確定、日時を変更、見送る、未定のままから選びます。日時の変更は警告を確かめてから、見送りは確認してから、訪問の予定も一緒に変えます。
- 施設の巡回では、施設の連絡先への1回の連絡を予定中の全員に記録します。記録する画面に、前回の施設への連絡を表示します。1人でも記録できないときは、全員分を記録しません。日時の変更と見送りは訪問ごとに記録します。
- 連絡した後に日付・時刻・担当が変わった訪問は、ルート案や振り直しによる変更も含めて「連絡後に変更あり」になります。お知らせを確認済みにしていても、日時を決めた後に担当だけが変わるとお知らせがもう一度出ます。
- これまでの「時刻連絡済み」の表示は、相手や結果の記録がなければ「連絡済み（記録なし）」に変わります。患者情報、訪問予定、「今日」で同じ語を使います。巡回に残る別の日の訪問など、記録を読んでいない訪問の印は「時刻連絡済み」のままです。これまでに付けた印は消えません。
- 患者の画面で訪問を編集するときの確認では、連絡済みの印を「時刻の連絡」の行に分けて表示します。
- 「今日」に、今日と明日の訪問のうち連絡が確定していないものを表示します。20行を超える分は、残りの件数を付けた「続きを表示」で開きます。一覧から患者を開いて戻ると、同じ訪問の行に戻ります。この一覧に出ている訪問は、「今日」のお知らせの欄には重ねて出しません。一覧を読み込めないときと、入力中で読み直しを保留している間は、お知らせにも出します。「統計」の「未確認」の件数には、この一覧に出ている分も含め、その旨を表示します。ここかお知らせで連絡を記録すると、同じ画面のお知らせ、返事待ち、訪問の一覧も読み直します。入力中の一覧はそのまま残し、読み直しのボタンを出します。
- 実施のときに選んだ理由は変更履歴に残ります。患者の画面の編集や巡回の一括実施では理由を聞きません。
- 記録の取消しは理由を付けて「連絡の記録」から行い、巡回の連絡は全員分をまとめて取り消します。連絡で変えた日時や中止した訪問は元に戻りません。
- 月の実績に、訪問ごとの連絡の記録の有無を表示します。記録がない訪問のうち、連絡が不要な種類と、集金や契約などの用件は「連絡不要」と表示します。CSVには選んだときだけ列を足します。月の締めの確認には影響しません。
- 起動の範囲外の患者の訪問は、一覧にも出ず、記録もできません。範囲外の患者を含む巡回にも記録できません。
- 増えた表（contact_log_visits）はバックアップの件数の照合に含めます。
- 根拠: #1205、mcs/homecare/core/homecare_contacts.py、mcs/homecare/core/homecare_contact_routes.py、mcs/homecare/core/homecare_schedule.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_checks.py、mcs/homecare/core/homecare_notices.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_monthly.py、mcs/homecare/core/migrations/0080_visit_contacts.sql、mcs/homecare/pharmacy/pharmacy_visit_run.py、mcs/views/local_chat/contacts.js、mcs/views/local_chat/visit_run.js、mcs/views/local_chat/today.js、mcs/views/local_chat/monthly_outputs.js、mcs/views/local_chat/patient_visits.js、mcs/views/local_chat/statistics.js

#### ケアボードの締めの履歴・急な訪問・患者画面で、遅れて届いた結果を捨てる処理を共通化

- 対象の画面が個別に持っていた読取りの番号をなくし、sectionRuntime を使います。
- 締めの履歴、急な訪問の空き検索、アレルギー欄では、新しい読取りに置き換わった古い読取りを中断します。
- 急な訪問の予定案は、読取りと画面に出ている案を分けて管理します。条件を変えた案を登録できない動作は変わりません。
- 根拠: mcs/views/local_chat/office_status.js、mcs/views/local_chat/clinical.js、mcs/views/local_chat/coordination.js、mcs/views/local_chat/urgent.js

#### 急な訪問と予定チェックの表示を修正

- 保存を伴わない照会の失敗は、共通の送信処理で保存の失敗・結果不明と区別する。
- 残薬の活用の確認だけでは、画面の未処理件数を読み直さない。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/urgent.js、mcs/views/local_chat/homecare.css

#### 急な訪問の予定案から登録へ進めない問題を修正

- 患者一覧（patients?directory=1）の応答に、予定案との照合に使う version を足しました。
- 起動範囲の外の患者と、患者を選ぶ候補（choices=1）に返す項目は変わりません。
- 根拠: #1575、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py

#### 確定した薬歴・報告書を確認できない訪問を一覧に出す

- 同じ工程の訪問業務が取消以外で1件でもある訪問は、済みの業務も含めて重ねて出しません。オンライン服薬指導など進行の記録を持たない訪問は対象外です。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_marks.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/pharmacy_visit_tasks.js

#### 訪問の進行を予定に表示し、進行中の訪問を経路の提案で動かさない

- 提案とルートの試算は、進行の記録がある訪問の時刻を固定します。開始時刻がない場合は計算から外し、提案は開始時刻を入れるまで反映できません。
- 提案を表示した後に出発や到着が記録されると、その提案は反映せず再計算を求めます。
- 繰り返しの変更と終了、不在期間の一括取り消し、まとめた操作の取り消しでは、進行の記録がある訪問だけを残し、ほかの訪問を変えます。終了と取り消しの確認画面には、残す訪問を表示します。
- 進行の記録がある訪問を含む巡回は、担当・時刻の変更と取り消しができません。個別の訪問では、未定の開始時刻や担当を補記できます。
- 進行の記録がある担当未定の訪問は、提案の候補に出しません。担当は訪問予定で決めます。
- 今日の訪問を実施として記録すると、同じ担当の次の訪問を表示し、訪問予定のその行へ移れます。
- 訪問中の保存結果が届かなかったときは記録を再取得し、保存済みか未保存かを表示します。確かめられないときは、これまでどおり開き直しを求めます。
- 出発や到着の保存中に訪問を閉じたときは、結果が届いてから訪問予定を更新します。別の訪問を開いているときは、その訪問を閉じたときに表示を更新します。ほかの欄に入力しているときと確認画面を開いているときは自動で更新せず（保存が止まった訪問を閉じたときも同じ）、訪問の「訪問予定を更新する」を押すと最新の予定を表示します。
- 訪問を閉じた後に訪問予定を読み込めなかったときは、読み込めなかったことだけを表示します。その訪問が一覧にないとは表示しません。
- 訪問で受け取った処方箋をすべて処方に結ぶと、訪問の「入力」の作業が済みになります。誤って記録した受取を取り消し、残りがすべて結ばれているときも同じです。結び付けを外したときと、済みになった後に新しい受取を記録したときは、「入力」を新しく作ります。中断中の作業は変えません。
- 根拠: mcs/homecare/core/homecare_local_route.py、mcs/homecare/core/homecare_route_suggestions.py、mcs/homecare/core/homecare_series.py、mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_absences.py、mcs/homecare/core/homecare_visit_batches.py、mcs/homecare/pharmacy/pharmacy_episodes.py、mcs/homecare/pharmacy/pharmacy_receipts.py、mcs/views/local_chat/schedule.js、mcs/views/local_chat/visit_run.js

#### 「今日」に、訪問・やること・完了の一覧を出す

- 1つの一覧を読み込めないときは、その一覧だけに失敗と再試行を表示します。
- 根拠: mcs/views/local_chat/today.js、mcs/views/local_chat/pharmacy_visit_tasks.js、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/core/homecare_visits.py

#### 在宅台帳の経路に、閲覧の段と出力の宣言を加えました

- 閲覧の経路の段は、すべて従来どおり、どの起動からも使える値です。
- 出力の印は可否を変えません。出力できる条件は従来と同じです。
- 根拠: #457、mcs/homecare/core/homecare_registry.py、mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_api.py

#### 今日の締めに、返事の記録がない連絡の件数と次の担当を表示

- 対象は、不在・留守電・折り返し待ち・返事待ちのまま、返事か伝えたことの記録がない用件です。翌日以降の締めにも、次の担当と一緒に残ります。
- 件数は確認画面を開いた時点のものです。締めの記録と履歴には保存せず、用件は「今日」の「連絡の返事待ち」に残ります。
- 起動の範囲外の患者の連絡は数えません。確認画面に患者名・相手・メモは出しません。
- 締めの対象の投稿、確認状況の件数、照合値、承認の手順は変わりません。連絡の記録を読めなくても締められます。
- 根拠: #515、mcs/views/followup_queue.py、mcs/views/closing_view.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_closing.py、mcs/views/local_chat/today.js

#### 保留になった部屋の受け入れと、投稿の記録がない部屋の整理

- 取得が終わっていない部屋は「未取得」、投稿日時を確認できない部屋、起動の範囲外にもう一方の部屋がある部屋は、それぞれ件数を別に表示し、一覧に入れない。部屋の登録がないまま職員が別々に対応付けた部屋は組とみなさず、1室ずつ判断する。
- 一度に変更できるのは100室まで。「すべて選ぶ」は、100室を超えるとき先頭から100室以内を選び、選んだ室数と全体の室数を示す。確認後に1室でも通知レベルが変わっていれば、どの部屋も変更しない。
- 緊急または未判定の投稿、自事業所宛ての依頼、宛先が不明な依頼は、「まとめのみ」でもすぐに通知する。この動作は変更していない。
- 受け入れでは患者の新規登録と部屋の対応付けを一緒に保存する。その後、担当と通知レベルを順に保存し、項目ごとの結果を表示する。途中で失敗しても、保存できた項目は残る。
- 人の確認が必要な操作 ops.patient_notify_level_batch を追加した。
- 根拠: #548、mcs/homecare/core/homecare_links.py、mcs/homecare/core/homecare_mcs_import.py、mcs/ops/commands/mcs_operations.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/ops/local_chat/local_chat_requests.py、mcs/views/local_chat/link_intake.js

#### 所要時間が未入力の訪問に使う時間を事業所で決められるようにしました

- 使う順は、訪問ごとの所要時間、施設の設定、事業所の既定、60分の目安です。
- 施設の時間は固定時間1回分に人数分を足します。固定時間と1人あたりの時間の片方だけでは使いません。
- 所要時間を入力した訪問と未入力の訪問が同じ施設にあるときは、入力した時間を足し、残りの人を施設の設定で計算します。
- 同じ患者の訪問が同じ停車に複数あるときは1人と数えます。未入力の訪問は、所要時間を入力した訪問か別の未入力の訪問があれば時間を足さず、訪問時間の確認をルートの内訳に表示します。
- 予定案とルート候補で所要時間を省くか null で送ると、事業所の既定（未設定なら60分）で計算します。これまで null は受け付けませんでした。
- 急な訪問の検索は、600分を超える所要時間を受け付けなくなりました。これまで上限はありませんでした。
- 急な訪問とルート提案の画面では、所要時間の初期値が事業所の既定（未設定なら60分）になります。
- 訪問の変更画面で空き時間を探すとき、日付を変えるなどして所要時間が検索前に決まらない場合は、検索後に分数と出所を表示します。
- 空き時間・急な訪問・予定案・ルートの応答に、時間の出所を追加しました。
- 根拠: #565、#1154、mcs/homecare/core/homecare_schedule.py、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_local_route.py、mcs/homecare/core/homecare_proposals.py

#### MCSの投稿から入院・退院・退去の候補を作成

- 家族の入院、否定、条件つき、過去の経過、カンファレンスの案内、施設の共有部屋、自事業所の職員と確認できる投稿からは候補を作らない。職員名簿を取得できていないときも、MCSにログインしている本人の投稿からは作らない。
- 原文に年月日が書かれているときだけ日付を入れ、投稿日を入院日や最終日として扱わない。
- 採用時に、患者、対象の記録と版、個人部屋の対応付け（その患者だけの部屋か）、投稿の内容が候補を作ったときと同じかを確かめる。違うときは記録しない。
- 不採用にした候補は、同じ投稿から再び作らない。
- 未取得の投稿や解析できていない投稿がある部屋は、候補なしとせず人数を表示する。
- 退去・転居は抽出の対象を変えず、投稿の本文から、主語がないか「本人」で転出を終えたと書いた文だけを探す。施設への入居、居室の移動、病院や自宅（市営住宅などの住宅を含む）からの転出、行き先も転出元も書かれていない転居は対象にしない。施設へ移った報告は、施設から移ったことも書かれているときだけ対象にする。施設へ移った報告で、元の場所が集合住宅の名前にも使う「荘」「ハウス」のときは対象にしない。退去と行き先を別の文に分けた報告も対象にする。
- 投稿からの入院・退院・退去の読取りは、閲覧範囲を制限した起動でも在宅台帳の書込みを待たせずに行い、保存の直前に範囲と台帳の状態を確かめ直す。
- 根拠: mcs/homecare/core/homecare_absence_suggestions.py、mcs/homecare/core/homecare_suggestions.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/suggestions.js、mcs/views/local_chat/absences.js、mcs/views/local_chat/facility_residents.js

#### 施設を開いた上部に窓口の電話番号を表示

- 利用を終えた窓口は表示しません。電話番号を押すと発信できます。内線だけの登録は文字のまま表示します。
- 根拠: #593、mcs/views/local_chat/facilities.js

#### 患者一覧に直近の処方・次回処方の見込み・薬が切れる見込みを追加

- 処方元が複数ある患者には、最も近い日付と「ほか n 件」を示します。薬剤師が次回処方の見込みを補正したときは、補正した日付を優先します。薬が切れる見込みは、補正した日付も含めて最も早い日付を先に示します。薬剤名と処方元名は一覧に出しません。
- 左の一覧と幅の狭い画面では、見込み日を1つだけ表示します。「見込み日が近い順」では最も近い日付を表示し、「次の訪問より前」の印が別の日付に付いていれば、その日付も表示します。
- 「次の訪問より前」の印は、「次の訪問より前に薬が切れる見込み」のお知らせを有効にしたときだけ付きます。お知らせの既定（無効）は変わりません。
- 取り消した処方、休止や終了の患者、閲覧範囲外の患者には見込み日を付けません。見込み日を読み取れないときは、その旨を一覧に表示し、「日付なし」とは数えません。
- 根拠: #625、mcs/homecare/core/homecare_outlook.py、mcs/homecare/pharmacy/pharmacy_outlook.py、mcs/views/patient_directory.py、mcs/ops/mcs_local_chat.py、mcs/views/local_chat/homecare.js

#### 処方と訪問のお知らせ3種類を、設定で有効にできるように追加

- 見込み日を過ぎたお知らせは、処方元ごとに猶予の翌日から14日間出します。それより長く記録がない患者は、お知らせではなく「処方の記録が止まっている」の人数で示します。
- 処方箋の受け取りを記録し、処方が未入力の患者は「処方箋を受け取り、処方が未入力」の人数で示し、見込み日を過ぎたお知らせには出しません。会計や取込の有無では判定しません。処方を入力したあとも、受け取りの記録を処方に結ぶか取り消すまでは未入力として数え、次の見込み日を過ぎてもお知らせが出ないことがあります。
- 処方のあとの訪問の予定がない患者は、同じ患者の「次の訪問が決まっていない」と1件にまとめ、その行から訪問を予定できます。規則が無効のときと、読み取りに失敗したときは、これまでどおり「次の訪問が決まっていない」を出します。
- 取り消した処方・臨時の処方・休止や終了の患者・施設の入居者は対象外です。施設の入居者は人数を示します。
- 人数の一覧から患者を開いて「今日に戻る」を押すと、開いた人数の一覧と患者の行へ戻ります。
- 確認の記録は処方ごとに残るので、理由だけで確認済みにしても、次の処方の見込み日を過ぎれば新しいお知らせが出ます。
- 根拠: #627、mcs/homecare/pharmacy/pharmacy_notices.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_settings.py、mcs/homecare/core/homecare_notices.py、mcs/views/local_chat/today.js

#### 患者ごとの月のカレンダーと、見込み日を直す画面を追加

- 印は字と形で区別します。同じ日の印は種類ごとにまとめ、内容は下の一覧に文字で出します。
- 見込み日を直す・取り消す操作は、資格のある薬剤師がログインしているときだけ出ます。理由の入力と履歴の記録はこれまでと同じです。
- 表示した後に処方や補正が変わっていたときは保存せず、入力を残して読み直しを求めます。
- 処方元が複数あるときは、もとにする処方を選びます。直した日と元の計算日は、カレンダーに並べて出します。
- supply.adjust は expected_basis_version、supply.clear は expected_version が必須になりました。
- 表示中の月は画面のアドレスにだけ残し、端末には保存しません。1回に読む期間は最大93日です。
- 根拠: #628、mcs/homecare/core/homecare_marks_routes.py、mcs/homecare/pharmacy/pharmacy_supply.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_outlook.py、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/month_calendar.js、mcs/views/local_chat/pharmacy_previsit.js

#### 候補の採用・不採用の件数を管理者が読取りAPIで取得可能に

- 既存の inference-purposes の詳細（details=1）に suggestions を足しました。患者の範囲を限定した起動や、管理者以外の職員には返しません。
- 件数には、決定済みのものを含むすべての候補を数えます。職員が手動で出した候補は、種類の文字列を返さず manual にまとめます。
- 推論の用途が登録されていない構成でも、候補の件数は返します。
- 根拠: mcs/homecare/core/homecare_inference_runs.py

#### 訪問で確かめた残りの日数から、見込み日の候補を出す

- 残薬なし（0日）と、確かめていない状態を分けて保存します。同じ訪問・処方元の記録は1件で、保存し直すと置き換わります。
- 薬剤師以外の職員も保存できます。計算に使うのは、実施済みの訪問で薬剤師が確認した最新の1件だけです。同じ処方元の新しい処方が入ると使われなくなります。
- 訪問日の分を含むか、数えた薬が前の薬だけか手元の全部かで計算を分け、処方の日数を二重に足しません。
- 頓用・外用・注射、服用開始日か日数が未入力の薬、間隔指定のある薬は計算から外し、理由を表示します。錠数から日数への換算はしません。
- 計算から外した薬でも、処方から計算した日が先に来るときは、薬が切れる見込みを残薬から出しません。
- 確定は既存の見込み日の補正で行います。元にした残りの日数の記録番号と版を補正に、訪問も含めて監査に残します。
- 確定した後に残りの日数を数え直したり取り下げたりしても、補正の日付は自動では変わりません。残薬からの日付が補正と違うときは両方を並べて表示します。改めるときは、補正を取り消してから確定します。
- 根拠: #638、mcs/homecare/pharmacy/pharmacy_supply_observations.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/homecare/pharmacy/pharmacy_supply.py、mcs/homecare/pharmacy/migrations/0051_supply_adjustment_observations.sql、mcs/views/local_chat/pharmacy_previsit.js

#### 患者のタグと、利用の開始日・終了日を追加

- タグの一覧は管理者が「事業所」の「設定」で変えます。最初は「鍵・入り方」「家族への連絡」「薬の渡し方・置き場所」「集金・支払い」の4つで、「鍵・入り方」は訪問票だけに出ます。
- タグの名前は12字までです。出す範囲は追加した後に変えられません。無効にしたタグは新しく付けられず、付けてある患者には残ります。残ったタグも5個の上限に数えます。
- 「訪問先は個別に確認」と表示される予定（集金のみ（ご逝去後））には、タグを出しません。
- タグを付け外しできるのは、記録を書ける職員です。ほかの人が先に変えていたときは保存せず、読み直しを求めます。付け外しの履歴は残り、監査ログにはタグの番号だけを書きます。
- 起動の範囲外の患者のタグは、読取りも変更もできません。
- 文書の下書きや訪問メモの整理のためにAIへ渡す材料には、タグを含めません。
- 終了日は開始日より前にできません。開始日が空欄のときは、初回の訪問日より前にできません。初回の訪問日は表示するだけで、台帳には書き込みません。
- 増えた表（tags・patient_tags）はバックアップの件数の照合に含めます。
- 根拠: #645、mcs/homecare/core/homecare_tags.py、mcs/homecare/core/homecare_tag_routes.py、mcs/homecare/core/homecare_records.py、mcs/homecare/core/homecare_api.py、mcs/views/patient_directory.py、mcs/views/local_chat/patient_tags.js

#### 連絡した事実の記録と、相手に伝える文面を追加

- お知らせに「連絡する」、患者の画面に「連絡の記録」が出ます。訪問の日時を伝えた連絡は訪問から記録するため、ここの用件の選択肢には出ません。連絡を記録しても、お知らせ・照会・訪問の状態は変わりません。
- 日がたっただけでは閉じません。お知らせを出す日数が過ぎたときや、お知らせの設定（有効・無効、期限や猶予の日数、連絡が不要な種類）を変えたとき、薬局のお知らせに置き換わったとき、有効な職種の数が変わったときも残ります。
- お知らせが消えて終わった用件は、同じお知らせが後で再び出ても戻りません。そのお知らせに、返事の記録がないまま終わった前の連絡が出ます。お知らせが消えた後に続きを記録した用件は、返事か伝えたことを記録するまで残ります。
- 選べる相手は、患者本人、キーパーソン、入居中の施設の連絡先、いま結んでいる関係機関の担当者だけです。投稿の中の番号は使いません。
- 薬の名前や提案の内容は、区分が医療機関の関係機関の担当者に伝える文面にだけ入ります。ほかの相手への文面に入るのは名前と日時だけで、記録のメモはどの文面にも入りません。
- 提案・照会の実施を記録するときに相手を選ぶと、連絡の記録も同時に1件残ります。相手を選んだときは、実施日時に先の日時を使えません。回答を記録するか、提案・照会を取り下げると、その用件は閉じます。取り下げたときは、返事があったとは記録しません。
- 記録は追記だけです。取り消せるのは用件の最後の記録だけで、理由を付けた取消しの記録を足します。文面を作った日時と相手は出力履歴に残り、文面とメモは監査ログに写しません。
- 起動の範囲外の患者は、読取りも記録もできません。
- 増えた表（contact_logs）はバックアップの件数の照合に含めます。
- 根拠: #655、#1205、mcs/homecare/core/homecare_contacts.py、mcs/homecare/core/homecare_contact_texts.py、mcs/homecare/core/homecare_contact_routes.py、mcs/homecare/core/homecare_modules.py、mcs/homecare/core/migrations/0075_contact_logs.sql、mcs/homecare/pharmacy/pharmacy_api.py、mcs/homecare/pharmacy/pharmacy_module.py、mcs/views/local_chat/contacts.js、mcs/views/local_chat/today.js、mcs/views/local_chat/pharmacy_inquiries.js

#### アレルギー・副作用歴の表示の判定を1か所にまとめる

- 3か所の画面で別々に持っていた判定を1つの関数にまとめました。
- 根拠: mcs/views/local_chat/clinical.js、mcs/views/local_chat/patient_profile.js

#### 「やること」の並び順を職種に合わせる

- 職員の資格の登録で並び順を決めます。操作する職員を切り替えると並びも変わります。
- 根拠: mcs/views/local_chat/pharmacy_visit_tasks.js

#### FileVaultをオンにしない場合の代わりの対策を、診断から案内する

- 案内を足すのは、FileVaultがオフと確認できたときだけです。状態が不明・確認できないときの文は変わりません。
- 根拠: mcs/ops/diagnostics/environment_diagnostics.py

#### 訪問前の確認を1か所にまとめて表示

- 先頭に、患者、今回の訪問、比較の起点、MCSの記録の時点、台帳の読取り時刻を表示します。実績の時刻がない訪問では、予定時刻か当日0時を起点にしたことも示します。
- 用件が配薬だけの訪問も、これまでどおり実施済みなら比較の起点になります。起点の訪問の種別を表示します。
- 変化、連絡、シグナル、処方の違い、残薬、申し送りに、表示している範囲と全体の件数を「1〜5件目 / 6件」の形で表示します。
- 連絡は、前回の訪問より後の依頼、前からの依頼、投稿日時が未確認の依頼に分けて表示します。
- MCSの記録と台帳は別々に読み込みます。片方を読めないときは、その欄にだけ未確認と再読込のボタンを表示します。ページを送った後や続きを読めなかった後も、キーボードの操作位置はその欄に残ります。
- 投稿を開く直前に担当範囲を確かめ直します。続けて同じ患者の患者情報に戻ると、開いていた欄と投稿の位置に戻ります。別の画面や別の患者を開いたときは戻りません。連携先の部屋、担当範囲、起点の訪問が変わったときは、前の内容を残さずに読み直します。
- 根拠: mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/patient_brief.py、mcs/notify/notify_views.py、mcs/homecare/core/homecare_api.py

#### 患者の状態を項目ごとに時点・対象者・根拠つきで確認できる画面を追加

- 項目は、服薬、食事・水分、排泄、痛み、睡眠、移動・転倒、介助、本人と家族の希望など。記録ごとに伝聞か引用かも示す。
- 状態には「終了を確認」もある。
- 「先週の記録では」のような引用や、「本日は全量、先週は半量」のように今日と以前の時点が並ぶ記録は「時点不明」とし、原文をそのまま示す。
- 後の日に、時点や関係を決められない記録が届くと、それより古い記録は「最終報告」「継続を確認」「終了を確認」と示さず「関係未確認」にする。家族など別の人の記録と分かるものでは、本人の状態を変えない。
- 食事や排泄など、薬や症状の名前がない記録は、日付の分かるものが複数あると「関係未確認」になる。
- 公開済みの患者コンテキストの根拠から表示のたびに計算し、結果は保存しない。LLMは呼び出さない。
- 編集・削除された投稿の記録と、訂正・撤回された記録は除き、件数を示す。
- だれの希望かが書かれていない希望は「本人の希望」に入れず、「希望（だれの希望か未確認）」に示す。
- 記録がない項目は「記載が見つからない項目」、解析が終わっていないときは「記載の有無が未確認の項目」として示す。
- 既存の抽出で属性がない値（摂取量、睡眠時間など）は推定せず、原文の引用で示す。
- 根拠: #928、mcs/patients/patient_state_items.py、mcs/views/patient_brief.py、mcs/views/patient_context_view.py、mcs/views/local_chat_view.py、mcs/views/patient_channel_view.py、mcs/views/local_chat_vocabulary.py、mcs/views/local_chat/panels.js

#### 状態を変える操作の表示をサーバーの規則にそろえる

- 資格・請求や入金の記録・患者の範囲の検査は、これまでどおりサーバーが行います。
- 状態の規則を返さない旧サーバーにつながった画面では、操作と表示名は従来のままです。
- 「終了」の状態の計画には、サーバーが受け付けない「見直す」を出しません。この状態にする操作はまだありません。
- 根拠: #934、#943、mcs/homecare/core/homecare_states.py、mcs/homecare/core/homecare_modules.py、mcs/views/local_chat/state_actions.js

#### 予定の制約の判定を1か所にまとめました

- 必須違反・希望との違い・判定できない点を固定コードで分けて返す homecare_constraints.py を追加しました。
- 台帳・地図・画面・職種には依存しません。
- 根拠: #938、mcs/homecare/core/homecare_constraints.py、mcs/homecare/core/homecare_proposals.py、mcs/homecare/core/homecare_local_route.py、mcs/homecare/core/homecare_route_candidates.py、mcs/homecare/core/homecare_schedule.py

#### 添付が届き続けても最近動きのある患者の資料を定期的に確認

- 最初に確認した候補の処理が始まらない場合だけ、次の候補を調べる。
- クラウド解析の処理順、再試行の条件、結果の採用条件は変わらない。
- 根拠: mcs/extract/attachment_ocr.py、mcs/extract/attachment_inference.py

#### 再読込後の操作位置と、出力の表示・一覧の余白を直す

- 再読込に続けて失敗したときは、新しい「もう一度読み込む」へ操作位置を移します。読み込んでいる間にほかの場所へ移ったときは動かしません。画面全体を描き直す再読込は、これまでどおりです。
- 印刷の結果を受け取れなかったときは「サーバーの応答を確かめられず、出力を確認できませんでした。」と表示します。CSVの出力と同じ文です。
- 今日のお知らせで、確認のボタンと次の見出しの罫線の間を空けました。訪問業務の一覧で、件名と担当の間を空けました。
- 根拠: mcs/views/local_chat/ui_kit.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/staff.js、mcs/views/local_chat/homecare.css

#### 保存に失敗したときに、入力した理由・メモを残す

- 残すのは、同じ操作者が同じ対象に同じ操作をするときの理由・メモだけです。選択・日付・確認の印は毎回入れ直します。画面を読み直すと消え、端末には保存しません。
- 保存の結果が分からないときと、別の人が先に変えていたときは、これまでどおり読み直しを求めます。
- 保存に失敗して操作位置が画面の先頭へ外れたときは、失敗の説明へ移します。ほかの場所へ移っていたときは動かしません。
- 「他の事業所の訪問」を読み込んでいる間、その旨を表示します。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/coordination.js、mcs/views/local_chat/staff.js

#### 連絡の返事待ちから元の行へ戻れるようにし、退去の候補と訪問前の確認の誤解を招く表示を直す

- 施設から施設へ移った報告は、離れた施設の名前が、患者の入居先の登録名と同じときだけ退去の候補を作ります。「施設」とだけ書かれたときなど、どちらの入居か決められないときは候補を作りません。以前は候補を作っていた書き方の一部が対象外になります。
- 採用時の検査（患者、記録の版、部屋の対応、投稿の内容）は変えていません。候補の一覧を開くとき、保存済みの投稿が編集されたか、今も読めるかを照合します。MCSへの通信と既読化は増えません。
- 返事待ちの担当は、締めの確認画面と同じく、同姓同名なら職員IDを付け、担当がなければ「担当未定」と表示します。
- 患者の範囲を絞って締めるとき、返事の記録がない連絡は範囲を「全体」にすると見られることを確認画面に書きます。
- 訪問前の確認で複数ページある欄は「9〜11件目 / 11件」の形で範囲を表示します。続きを読めないときも欄の見出しを残します。残薬の記録は重複を除いて数えます。未保存の入力を残して投稿を開くのをやめたときは、戻り位置を残しません。
- 受け取った文書の種類を変えても、期間の前後逆や入力途中の日付の誤りは表示を残します。
- 確認画面を閉じたとき、登録・新しい版の保存後、連絡の取消し後に、キーボードの操作位置が画面の先頭へ外れないようにします。ほかの場所へ移っていたときは動かしません。
- 連絡の文面の欄は、対応するブラウザーで文面の長さに合わせて広がります。お知らせの行にボタンが3つあるときは、内容の下に横に並べます。
- 根拠: #568、#655、#927、mcs/homecare/core/homecare_absence_suggestions.py、mcs/homecare/core/homecare_suggestions.py、mcs/homecare/core/homecare_api.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/contacts.js、mcs/views/local_chat/today.js、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/homecare.js

#### 表示を更新した後の操作位置と、訪問前の1枚の読取り失敗の案内を直す

- 表示を更新した後の操作位置は、その欄に残します。更新中にほかの場所へ移っていたときは動かしません。
- 伝達や相手の確認を保存する前に内容が変わっていたときは、表示を更新するボタンに操作位置を移します。
- 根拠: mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/communications.js

#### 「訪問を始める」で実施を記録した直後に、元の訪問の表示も実施に変える

- カードの表示だけを直すので、ほかの場所で入力中の内容は残ります。実施にした訪問のカードからは「変更」のボタンが消えます。
- 患者の訪問一覧では、上の「次の訪問」と、その行の「印」も実施後の内容に変わります。表示を更新できないときは、確認できなかったことを示します。
- 患者の訪問一覧で開いたままの編集欄は、保存前の内容のままです。続けて直すときは「訪問を始める」の画面を閉じ、一覧を更新してください。
- ほかの場所で入力中のために表示の更新を保留したときは、実施にした訪問の「訪問を始める」が「訪問予定を更新する」に変わります。
- その日の件数と時間表は、これまでどおり「訪問を始める」の画面を閉じたときに更新します。
- 実施の記録に必要な資格、確認、保存の内容は変わりません。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/schedule.js、mcs/views/local_chat/patient_visits.js

#### MCSの定型投稿の取込みを職種共通の部品に分離

- 取込む投稿の種類、患者への反映、監査の記録、保存済みの表は変わりません。
- 根拠: mcs/homecare/core/homecare_post_imports.py、mcs/homecare/pharmacy/pharmacy_cooperation_import.py

#### 取り消した台帳の推論を起動前に停止

- 職員と患者の閲覧範囲、資料とその版を照合します。依頼の受付記録と日ごとの上限は維持します。
- 根拠: mcs/homecare/core/homecare_inference.py、mcs/homecare/core/homecare_inference_runs.py、docs/specs/homecare-local-inference.md

#### 訪問先での読込みを減らし、通信が途切れたときも選んだ順に戻れるように

- 台帳で薬局の訪問記録の「下書きを編集」を開き、「選択肢を表示」を押すと、訪問と下書きを照合して現地と同じ選択肢を表示します。入力中の内容があれば、先に下書きを保存してください。「前回と同じ」を使えるのは服用、保管、支援の3項目です。前回の自由記述は写しません。
- 患者シートで「直近の投稿」を開くと、原則として表示する3件だけを取得します。投稿時刻が不明な場合など、並び順を確かめる必要があるときは、従来どおり最大50件を照合します。通常のタイムラインの表示は変わりません。
- 「訪問前の1枚」で「元の訪問記録を見る」を選ぶと、対象の記録だけを取得します。訂正などで内容が変わっていたら、最新の記録を確認してください。
- 報告書の短縮案は、推論を始める直前にも取り消されていないか確かめます。すでに始まった推論は最後まで動くことがありますが、取り消した後は結果を使いません。
- 出発や到着を記録するときは、その日の往診先の名前をまとめて読み込みます。同行の変更を保存する前の照合と、履歴の記録はこれまでどおりです。
- チャットを最初に開いたときに通信が途切れても、画面を隠している間や職員端末がオフラインの間は、投稿の取得を繰り返しません。画面や接続が戻ると、もう一度取得します。
- 報告書の短縮案を作成している間に画面を隠すと、結果の確認と表示を一時停止します。画面に戻ると、同じ依頼の結果を確認します。推論は続きます。中止の方法と処理の上限は変わりません。
- 画面幅が700px以上のときは、「薬局の確認」の「未入力の処方箋」で「処方を入力」を押すと、新しい処方の入力欄が開きます。受取の医療機関や処方医を原本と照合し、「医療機関・処方医を空欄に入れる」を押してください。受取の内容が変わった場合や、入力済みの医療機関や処方医と違う場合、診療科を入力した場合は写しません。処方日と受付日時は変わりません。処方を登録した後、受取と処方を結ぶ操作は別に行います。
- 「訪問の順に開く」から予定に移ると、選んだ訪問が開きます。移動前に確認する予定もその訪問に絞ります。チャットの部屋を探すときは、患者と部屋の対応だけを取得します。一覧の閲覧記録には、画面に返した部屋だけを残します。
- 「元の発言」を押したときに録音や文字起こしの版が一致しなければ、録音の一覧を一度更新します。それでも発言を確認できないときは、画面に案内を表示します。
- 薬局の「現地」では、患者の全履歴の代わりに対象の訪問記録と処方の違いを読みます。準備画面や患者の履歴で見られる内容は変わりません。録音の一覧は同じ訪問の下書きでも使います。
- 訪問記録の入力欄を離れている間は、会話やメモから作成中の下書きの結果を入力欄に反映しません。欄に戻ると同じ依頼を確認します。ほかの端末でも使える推論は画面を離れても続きます。中止するには「やめる」を押してください。録音の同意、推論の上限、保存と確定の条件は変わりません。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/pharmacy_conversation.js、mcs/homecare/pharmacy/pharmacy_api.py、mcs/views/local_chat/visit_transcript.js、mcs/views/patient_directory.py、mcs/homecare/core/homecare_visits.py、mcs/views/local_chat/pharmacy_editor.js、mcs/homecare/pharmacy/pharmacy_receipts.py、mcs/homecare/pharmacy/pharmacy_visit_run.py、mcs/views/local_chat/document_editor.js、mcs/views/local_chat/app.js、mcs/homecare/core/homecare_inference_runs.py、mcs/views/local_chat_view.py、mcs/views/local_chat/pharmacy_previsit.js、mcs/views/local_chat/pharmacy_records.js

#### 測定値のページを切り替えたときの再読み込みを削減

- 稼働中の台帳を読むときや、読み取りを記録する場合、処理の中断を確認しながら読む場合は、毎回読み直します。
- 再利用する測定値は保存時と返却時に複製し、表示用の項目名を加えても次の表示に影響しないようにしました。
- 根拠: mcs/views/local_chat_view.py、tests/views/test_measurements_panel_reuse.py

#### 別の処方元の薬が先に切れる患者を、訪問の候補と休日準備で見落とす問題を修正

- 補正した処方元のほかに日数や終了日が未入力の薬があるときは、訪問の候補で「要確認」に出ます。
- 「休日準備」は患者ごとに1行のままで、期間内で最も早い見込み日を示します。
- 直近の処方が外用だけなどで見込み日を計算できない患者も、別の処方元の見込み日があれば、その日付で候補と「休日準備」に出します。「要確認」と「見込み日を計算できない患者」にも引き続き名前を出します。
- 「訪問前の1枚」では、別の処方元の薬が先に切れる可能性があるとき、その日付と処方元を「先に切れる可能性」として示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_visit_candidates.py、mcs/homecare/pharmacy/pharmacy_holiday_prep.py、mcs/homecare/pharmacy/pharmacy_expected.py、mcs/views/local_chat/pharmacy_previsit.js

#### 「訪問前の確認」に遅れて届いた応答を画面の表示時点に使わないよう修正

- 応答の患者と部屋が、読み込みを始めたときの患者と部屋に一致することを確かめてから採用します。「対応・確認が要る投稿」と同じ照合です。
- 画面に出さない欄に別の部屋の投稿が混ざった応答も、全体を「確認できませんでした」にします。既読化、通知の条件は変わりません。
- 根拠: mcs/views/local_chat/patient_sheet.js

#### 画面と設定の名前を、実際の内容にそろえる

- 在宅協力の画面のボタンを「MCSの対応付けを確認」に、患者一覧に患者を表示できないときのボタンを「MCSの対応付け」にそろえた。
- 保持日数の対象は、取り下げた患者ファイルの中身だけである。取り下げていない同じ中身のファイルがある間は消さない。印刷・CSVの出力はこの設定の対象ではない。
- 移行ファイルの検査の案内文と、旧版からの意味解析の移行を止める処理の説明を、実際の動作に合わせた。動作は変わらない。
- 根拠: mcs/views/local_chat/link_intake.js、mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_cooperation.js、mcs/homecare/core/homecare_settings.py、mcs/homecare/core/homecare_schema_contract.py、mcs/semantic/semantic_conversion.py

#### 検索索引の作成中もスナップショットの検証時間を見直すよう修正

- ディスクにまだ反映されていない分も含めて、SQLiteのページ数とページサイズから容量を求めます。索引作成の上限は従来どおり30秒です。
- 根拠: mcs/core/search_text_index.py、mcs/core/snapshots.py、tests/views/test_search_all_index.py

#### MCS単独で使うSlack SDKを3.53.0に更新

- 再導入後、更新前のPython実行環境を退避していない場合は、自動で旧版に戻せません。
- 根拠: deployment/requirements-standalone.txt、deployment/requirements-standalone.lock

#### 患者ごとに連携先の変化を調べ、担当者と電話番号を別々に確認

- 氏名の出典は投稿です。登録と比べるのは、同じ部屋で送信者IDと種類が一致する投稿です。別の部屋の投稿は同じ患者と相手であることを職員が確かめて出典に追加します。投稿時の情報は現在と異なる場合があります。
- 担当の継続、登録の更新、兼務先の追加、紐付けの終了を職員が確認して記録します。チームでの保留と自分だけの後回しを分け、次回訪問日までの再確認日を指定できます。登録の更新や終了にはすべての出典の閲覧権限が必要です。連携先の登録を終了しても関係機関と電話番号は残ります。電話の紐付けを外したときや、部屋をつなぎ直したとき、別の職員が番号を変えたときは、発信前に再確認を促します。名簿の取得を停止して再開しても、以前の名簿や電話の確認結果は引き継ぎません。
- 同じ代表番号を複数の担当者に紐付けている場合は、1人の紐付けを外した後に、ほかの担当者の番号も確かめ直してください。「関係機関」で注意の出ていない番号を選ぶと、台帳の最新の記録と照合します。電話をかけるには「表示中の番号に電話」を選んでください。照合中や通信が途切れたときも、表示中の番号に発信できます。
- MCSの本人IDを照合できた場合だけ、個人の部屋ごとに前回の試行から24時間以上あけて名簿を取得します。前回の取得に失敗した部屋も同じ間隔をあけます。氏名や電話番号は日次取得で保存しません。管理者は24時間未満と48時間未満の取得率や繰越を確認できます。
- 名簿の取得範囲と通信回数・時間の上限は変わりません。患者情報や訪問準備で未確認の件数を集計するときは、電話番号や確認者の氏名を読み込みません。連携先の確認にLLMは使いません。通知、既読化、クラウド予算、承認の条件は変わりません。
- 根拠: mcs/homecare/core/homecare_team_view.py、mcs/homecare/core/homecare_team_review.py、mcs/core/ledger/member_observations.py、mcs/views/local_chat/professional_review.js、docs/guides/manual/patients.md、docs/guides/LOCAL_CHAT.md

#### 更新後に照合できなかった設定を復旧報告に記録

- data/recovery_report.json の detail に、提供元設定の移行を確認できない場合は provider_settings_migration_unverified、導入設定を照合できない場合は install_options_unverified を記録します。
- 設定値や読み取りエラーの原文は報告に含めません。更新の確定を保留し、自動で巻き戻したり、完了を通知したりしません。
- 根拠: mcs/ops/update/update_apply.py、docs/guides/UPGRADE_AGENT.md

#### 訪問中の記録を項目の一覧にし、入力を下書きとして自動で保存

- 文の入力は、入力が止まってから約1.5秒後に保存します。欄を離れたとき、選択肢を押したとき、項目を閉じたとき、次の段へ進むとき、画面を移るとき、訪問を閉じるとき、実施を記録するときは、その場で保存します。日本語の変換中の文字は保存しません。
- 見出しの下に「下書き保存済み」と時刻を表示し、一覧を下へ送っても見える位置に残します。保存できなかったときは理由と「もう一度保存」を表示し、入力は残します。
- 応答が返らなかったときは、同じ入力を送り直す前に台帳の記録を読みます。保存されていれば続け、保存されていなければ「もう一度保存」を表示します。圏外などで台帳も読めないときは、入力欄を止めずに「保存できたか確かめる」を表示し、確かめるまで次の保存を送りません。台帳の記録が保存した内容と一致しないときと、記録がほかで変わっていたときは、入力欄を止めて「画面を更新する」を表示します。
- 保存の応答を待っている間に画面を移ろうとしたときは、最長で約3秒待ち、それでも返らなければ、これまでと同じ「保存結果を確認しています」の確認に進みます。
- 残薬を記入したまま「残薬なしを確認」に印を付けた場合は、これまでどおり保存しません。操作者が途中で変わった場合も保存しません。
- 「メモを項目に分ける」「会話から下書きを作る」の候補を欄に入れると、その文と元の依頼の番号を同じ保存で記録します。採用・修正・不採用の集計は、これまでは「下書きを保存」を押した時点、訪問中はこの最初の自動保存の時点の内容で数えます。
- 候補や処方の違いを、閉じている項目の欄に入れたときは、その項目を開きます。
- 薬ごとに残薬を数える欄は、「残薬・残薬の調整の要否」の項目の中に移しました。数量の保存は、これまでどおり薬ごとに行います。
- 訪問の準備の段にだけ出ていたアレルギーの表示は、見出しの下の表示に統合しました。確認の記録がない場合は「確認の記録なし」と表示します。
- 実画面は、合成データだけの事業所でまちそい全体を起動し、Chromeの幅320px・390px・1440pxで変更前後を比べました。選択肢を押した保存、文の入力後の保存、更新後の表示も同じ画面で確かめました。実機のSafari、読み上げ、圏外での動きの実機確認は未確認です。
- 根拠: mcs/views/local_chat/pharmacy_record_checklist.js、mcs/views/local_chat/visit_run.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/pharmacy_conversation.js

#### 訪問の画面を「行く前」「訪問中」「終えたら」の3段に。残薬の数は自動で保存

- 段の名前は、すべての訪問で「行く前」「訪問中」「終えたら」です。これまでの「準備・出発」「同行」「現地」「処方箋」「後工程」と「準備」「現地」「後工程」を置き換えます。出発か到着を記録した訪問は「訪問中」から再開します。「訪問中」から次へ進むボタンは「訪問を終える」です。
- 「往診への同行」と「処方箋の受け取り」の見出しには「未記録」か記録した内容が出ます。「足りない記録」の項目を押すと「訪問中」に戻り、該当する見出しが開きます。同行と受け取りが足りないまま実施を記録できない点は変わりません。
- 「処方箋の受け取り」の入力欄は、見出しを開いたときに作ります。受取日時の初めの値は開いた時刻です。同行を記録した後は、まだ入力していなければ、その医師・医療機関で作り直します。
- 訪問記録の下書きの中で数える残薬は、入力が止まってから約1.5秒後、次の段へ進むとき、画面を閉じるときに保存します。「＋」「−」を続けて押した場合は、最後の数を1回保存します。確認の画面は出ません。単位が空欄の数は保存せず、理由を表示します。保存できなかった数があるうちは、これまでどおり次の段へ進めません。
- 残薬の数を保存している間も、数え続けられます。保存の応答が返らなかったときは、送り直す前に台帳の記録を読みます。圏外で読めないときは入力を残し、「保存できたか確かめる」を表示します。保存できなかったときは理由と「もう一度保存」を表示します。保存した数は、この画面では空欄（未確認）に戻せません。記録を取り消すときは、これまでどおり患者の「処方」の「残薬」で取り消します。
- 訪問全体の「残薬なし」は、下書きの「残薬なしを確認」の印で記録します。下書きの中の「残薬なし」のボタンは出しません。その訪問の確認結果を患者の「処方」の画面で別に記録してある場合だけ、これまでのボタンが出ます。患者の「処方」の画面での残薬の記録は、これまでどおり保存ボタンと確認の画面があります。
- 「実際の開始」に入るのは、訪問日と同じ日に記録した到着の時刻です。別の日の到着、すでに時刻を入れてある場合、ほかの項目を入力した後は入れません。入った時刻は直せて、実施を記録する前の確認画面に表示されます。「実際の終了」は自動では入りません。
- 左右に並ぶのは、訪問の画面の入力欄の幅が広いときだけです。スマートフォンでは、これまでと同じ縦1列で、確かめる内容、訪問記録の下書き、処方箋の受け取りと提案の順に並びます。
- 実画面は、合成データだけの事業所でまちそい全体を起動し、Chromeの幅320px・390px・1440pxで確かめました。出発と到着の記録、残薬の数の自動保存と台帳への反映、実際の開始への入力、未保存の確認が出ないことを同じ画面で確かめました。実機のSafari、読み上げは未確認です。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/pharmacy_visit_run.js、mcs/views/local_chat/pharmacy_residuals.js、mcs/views/local_chat/pharmacy_receipts.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/pharmacy.js、mcs/views/local_chat/record_forms.js、mcs/views/local_chat/homecare.css

#### 訪問の保存と処方・記録・報告の読み込みを整理

- 通常の登録画面では、従来どおり最初に全欄を読みます。訪問記録の編集と訂正では、実際の訪問時刻と保存済みメモの最初の読み込みをまとめます。推論の直前にはメモを読み直します。
- 訪問状況の保存では、後工程を保存後に一度だけ集計します。保存と集計を同じ取引の中で行い、失敗した場合は保存を取り消します。
- OS通知が使えず、画面を表示していないタブで未読件数だけを更新するときは、新着の明細を取得しません。表示に戻ったときに受け取る通知や再通知、既読の条件は変わりません。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/pharmacy/pharmacy_visit_run.py、mcs/views/local_chat/patient_register.js、mcs/views/local_chat/pharmacy_records.js、mcs/views/local_chat/notifications.js

#### 更新失敗後に保留中のデータベース復元を再確認できるように修正

- 更新ツールと独立復旧ツールの両方で、失敗した操作の記録と巻き戻し前後の版を照合します。復元を再確認しても、失敗した更新を成功扱いにしたり、収集を自動で再開したり、完了を通知したりしません。
- 復元への同意や照合を待つ間も在宅台帳を使えるように、まちそいの起動を試みます。対象は、導入済みで停止しているまちそいだけです。
- 独立復旧ツールの --status は通常、従来の4項目を返します。更新の後処理を確認できないときだけ、update_completion_pending を true として追加します。
- 根拠: mcs/ops/update/update_recovery.py、deployment/recovery/mcs_recover.py

#### 初回導入の設定を戻したあとに古い確認記録を受け付けないよう修正

- 初回導入で設定ファイルを入れ替えた後の復元には、保存前に内容とファイルの識別情報を確認した別のコピーを使います。
- 後から別のファイルが作られた場合は上書きせず、復元結果が不明な場合は保留します。外部送信の許可や予算は変更しません。
- 根拠: mcs/core/provider_settings_write.py、tests/ops/test_install_options.py

#### 送信を保留した要約を新着通知から除外

- 送信直前にも保留を確認します。通知を一部送信した後に保留が分かった場合は、残りの送信を止めます。
- 根拠: mcs/notify/notify_event_format.py、mcs/notify/notify_flush.py、mcs/semantic/semantic_send_gate.py

#### 他職種一覧でMCSの事業所・スタッフを職種から探せるように

- 所属が分かる直近の投稿を使い、複数の所属は投稿の表記を保ちます。自事業所の職員と判別できた人と、その職員とIDが重なり区別できない人は除きます。現在の所属や担当は別途確認してください。
- 日次取得は部屋ごとに前回の試行から24時間以上あけます。定期処理の通信枠を薬剤・検査値の取得と共有します。取得失敗・未取得・期限切れを参加者0人と区別します。
- 日次取得では氏名や連絡先を保存しません。事業所と職種を投稿者の氏名に結び付けず、担当者や関係機関の自動登録はしません。既読化、通知、承認の条件は変わりません。
- 根拠: mcs/homecare/core/homecare_professionals.py、mcs/ops/local_chat/local_chat_homecare.py、mcs/views/local_chat/staff.js、mcs/ingest/project_metadata.py

#### ガイドの図を更新したときのリリース検査を修正

- 登録済みの図のHTML原本9件は、変更前後がともに実行権限のない通常のファイルであれば文書に分類し、画面の検査を求めます。
- 原本の追加や削除、リンクへの置き換え、未登録の図のHTMLは、引き続き未分類として扱います。
- 根拠: scripts/development/release_readiness_inventory.py、tests/release/test_release_readiness.py

#### 新着通知を作り直したときも、保留中の要約通知と簡易通知の重複を防止

- 通知を登録するときと送信する直前に、作り直した新着通知と元の記録を照合します。元の記録や対象の投稿を確認できない場合は送信を見送ります。
- 新着通知を作り直した後も、登録済みの要約通知は元の記録と照合して送信できます。対象の新着カードがすでに届いた場合や、送信許可が出て結果を確認できない場合は、代わりの簡易通知を送りません。
- カードの送信準備が試行上限に達した場合は、カードの配送記録も確認します。送信許可が出たまま結果が分からない場合や、進捗を読み取れない場合は要約通知を見送ります。
- 再起動後にまとめ配送へ投稿を追加してからテキスト配送に切り替えても、追加前と追加後の投稿を要約通知の対象にできます。
- まとめ配送から即時配送に移した投稿は、元のまとめ配送から要約通知や簡易通知を送りません。全件を移した場合も一部を移した場合も、送信前なら元の通知を終了し、送信を始めていれば進捗を残して保留します。
- 送信準備に失敗した元の通知が再試行待ちでも、受領記録と進捗から未送信と確認できれば、元の通知の終了を待たずに訂正後の要約を即時配送の対象にできます。送信済みの要約も受領記録と照合し、参照先や記録の順序に矛盾があれば新しい通知を見送ります。
- 根拠: mcs/semantic/semantic_notice.py、mcs/semantic/semantic_send_gate.py

#### 添付資料の解析を再開するときに元の投稿を照合

- 解析の途中記録を読み込むときと、次に処理する位置を更新するときに、添付資料のある投稿のIDを照合します。再試行の上限や公開条件は変わりません。
- 根拠: mcs/extract/attachment_inference_checkpoints.py

#### チャットの要約を読み込むときのデータベース処理を軽く

- 要約に使う2種類の抽出結果を問い合わせの中で指定します。投稿の番号は毎回渡し、保存した結果が現在の投稿に対応しているかをこれまでどおり確認します。
- 対象外の抽出種別を固定する指定があると、問い合わせを実行する前にエラーとして扱います。
- 根拠: mcs/core/mcs_queries.py

#### ローカルAIへの送信後に処理が止まっても概況の作成回数を維持

- 初回の試行で送信前に止まったと確認できた場合だけ回数を戻します。同じ入力で再開しても、回数は増えません。
- 患者ごとに日本時間の1日4回まで、原則3時間以上の間隔という制限は変わりません。
- 根拠: mcs/patients/patient_context_quality_controller.py

#### 患者資料が長すぎてローカルAIが読み取れないときは区間を分割

- 分割できない区間は失敗として記録し、読み取り済みにはしません。
- 患者資料の処理でローカルAIの回答形式を確認した際、回答が空だったり途中で切れたり、サーバーエラーが起きたりした場合は、本文を別の形式で処理しても次回は元の形式を再確認します。確認を終えた形式をAIが拒んだ場合の再確認間隔は変わりません。
- 根拠: mcs/patients/patient_context_quality_controller.py

#### 調剤指図の読み込み中に移動した先で操作を継続

- 指図を開いた直後は、これまでどおり詳細の見出しに移ります。読み込み中は「一覧に戻る」を残し、結果を読み上げ用のメッセージでも伝えます。
- 患者や訪問で絞り込んだ場合は、上部の「報告書」などに移った操作位置を詳細の同じボタンに引き継ぎます。ボード内で操作中に訪問の取り消しで指図が閉じると、「絞り込み解除」に移ります。
- 根拠: mcs/views/local_chat/pharmacy_dispensing.js

#### 過去の抽出エラーが多くても再試行できる投稿を見落とさないように修正

- 本文が空の投稿や一部しか取得できていない投稿は、本文を取得するまで再試行の枠を使いません。
- 再試行の候補は、失敗記録を読み取れて、更新後の記録を保存用の形式に変換できる投稿に限ります。書き込む直前と直後にも、投稿の削除や記録された本文ハッシュの不一致を確認します。
- 同じ本文の失敗記録をまとめて確認し、最後の失敗から6時間待ちます。通常の再試行を待っている記録があれば、その時刻までは対象に戻しません。
- 読み取れない記録や再試行の上限に達した記録があれば、その投稿を保留します。現在の本文に対応する失敗記録があれば、本文のハッシュがない旧記録は再試行の回数に含めません。処理できない旧版の失敗記録は残します。
- 1投稿の抽出履歴が256件を超える場合、同じ本文の失敗記録が30件を超える場合、抽出履歴のメタデータが1件でも128KiBを超える場合は、記録を変更せずにその投稿を保留します。
- 自動再試行の対象に戻すときだけ、台帳を開く際に他の処理の書き込みを待つ上限を30秒から200ミリ秒に短縮しました。競合が続くときはその回の処理を見送ります。
- 確認に時間がかかるときや照合の上限に達したときは処理を区切り、次回は未判定の投稿から再開します。同じ位置で時間が足りずに処理が進まないときは、先頭の投稿を保留して後続の投稿を先に確認します。保留した投稿は一巡後に改めて確認します。
- どこまで確認したか読み取れないときは、再試行の回数を引き継いで先頭から確認し直します。UTF-16の台帳にも対応しています。
- 1回に確認する抽出履歴は32,768件、再試行の候補は120投稿までです。待機中の投稿や再試行の上限に達した投稿は候補に含めません。今回の確認で上限に達していると分かった記録だけを見送り件数に数えます。
- 再開位置のすぐ次の記録が再試行の対象なら、後続の履歴を調べる前にその投稿を処理します。確認に時間がかかる投稿では、再試行の対象に戻す時間を確保するために後続の確認を次回に回します。それ以外は抽出履歴が1件の投稿を優先し、複数ある投稿は対象の失敗記録が先に見つかった順に確認します。1回30件の処理上限と、同じ本文の自動再試行の上限は変わりません。
- 根拠: mcs/extract/llm/extract_llm_errors.py、mcs/extract/llm/extract_llm_resident.py、mcs/extract/llm/extract_llm_selection.py

#### Jev の送信件数と利用制限の記録を修正

- 送信の有無が分からないタイムアウトや接続拒否は件数に含めます。
- 応答本文が 262144 バイトを超えると、Jev クライアントは HTTP 429 を受け取っても protocol_error（response_too_large）に分類します。抽出結果の品質確認がこのエラーで完了した場合、extract_qc の成果物に qc=unevaluated と reason=protocol_error が残り、実行記録の jev_error は null になります。ロックの再取得が遅れて応答を破棄した場合は、どちらのエラーも記録しません。
- 根拠: mcs/semantic/semantic_jev.py、mcs/semantic/semantic_drain_accounting.py

#### ロックの再取得が遅れたときの Jev の送信件数を修正

- 日次予算の予約や再送の条件は変わりません。
- 根拠: mcs/semantic/semantic_jev.py

#### Jev への送信件数から通信処理の起動に失敗した分を除外

- 日次予算の予約や再送の条件は変わりません。
- 根拠: mcs/core/bounded_http.py、mcs/semantic/semantic_jev.py

#### 旧設定の再確認中に移行の記録が消えても読み取りを保留

- リンクと親ディレクトリを経由する場合は、実際の読み取り先とパスを整理した後の参照先の両方で、移行中の設定を拒否します。
- リンク先だけにある設定は、確定記録がなければ読み込めません。記録がないことだけで移行中とは判断しません。
- 根拠: mcs/core/mcs_util.py、tests/core/test_legacy_config_read_races.py

#### ローカルAIの処理枠が埋まっている間の負荷を軽減

- 応答を確認できない処理が占有する枠は引き続き使いません。待機の終了時刻と昼夜の切り替わりは、実行許可の照会後に判定します。
- 根拠: mcs/llm/admission/llm_slot_schedule.py

#### ローカルAIの障害中に別の処理が失敗しても再試行までの待ち時間を維持

- 待機中に届いた失敗で再試行時刻を消したり延ばしたりしません。
- 根拠: mcs/llm/admission/llm_availability.py

#### ローカルAIの混雑が解消したら回答形式を再確認

- 形式確認でHTTP 408、429、503を受け取った場合や、次の形式を試す前に期限を迎えた場合は、送信済みの確認記録を残して処理を保留します。
- 回答形式の確認中に、入力の長さやモデル名、利用枠が原因で処理できないと分かった場合は、本文を送らずに保留します。次回は元の回答形式から確認します。
- サーバーエラーや応答の破損に加え、回答が空だったり途中で切れたりしたときも、次の処理では元の形式から試します。実際に形式を拒否された場合の再確認間隔は変えません。
- 根拠: mcs/llm/transport/local_llm.py

#### ローカルAIが入力の長さを理由に要約を断ったときは候補を分割

- HTTP 400と同じ分割処理を使い、投稿本文や前後のやりとりを切り捨てません。入力の長さを括弧付きで示す表記や、上限を「8,192 tokens」のように示す一部の英語表記にも対応しました。
- HTTP 400・404・422で、利用上限（rate_limit_exceeded、insufficient_quota）やモデルが見つからないこと（model_not_found）を示す値がエラーの「code」か「type」にあるときは、回答形式を変えて同じ本文を再送したり、要約を分割したりしません。
- モデル名が長すぎる場合や利用上限を超えた場合も、説明文の表現によっては原因を判別できません。原因が分からないときに形式を変えて再送するのは、切り替え先の回答形式があり、再送に必要な時間が残っている場合だけです。回答形式を指定せずに要約を依頼した場合は、初回のHTTP 400でも事実候補を分けて要約することがあります。
- 回答形式のエラーで引用された例文のうち、ローカルAIの説明文と区別できた部分は、利用制限や入力上限の判定から除きます。
- 根拠: mcs/semantic/semantic_transport.py、mcs/llm/transport/local_llm.py

#### 会議を入力しながら主催の事業所の一覧を再読み込み

- 登録済みの事業所が候補にないときも、その事業所を選択したままにします。開催場所などを変更して元に戻したときに、主催欄の影響で未保存の表示が残る問題も修正しました。
- 再読み込みの前や途中で表示範囲が変わったときは、候補を更新せずに「登録内容」を開き直すよう案内します。
- 根拠: mcs/views/local_chat/meetings.js

#### 通知を開いたまま新着のお知らせを操作

- 長い通知が同時に届いても、緊急の見出しと一覧へのボタンが見える配置です。設定を編集中に新着が届いたり、画面を回転したりしても、操作中の欄を見える位置に保ちます。
- 未保存の設定に戻った場合も、表示時間内なら同じお知らせを開き直せます。閉じたお知らせや表示時間を過ぎた操作は、キーボードでも実行できません。通知と再通知の条件、既読にする操作は従来どおりです。
- 根拠: mcs/views/local_chat/notifications.js、mcs/views/local_chat/homecare.css

#### 通知がないときの集計を削減

- 同じ時点の通知を照会し、対象がないと確認できた場合に限り、3つの集計を省きます。検索や絞り込みで一覧だけが空になった場合は、従来どおり集計します。
- 根拠: mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_notifications.py

#### 元の投稿を照合できない添付資料があっても、ほかの資料の文字認識を継続

- 原本を読み込んだ後と結果を保存する前にも元の投稿を照合します。取得時刻が残っていない資料も、処理中に投稿が編集された場合は結果を保存しません。
- 元の投稿を照合できずに保留した資料は、1回の処理で一度だけ数えます。優先順と履歴順の対象が重なって進めない場合は、続けてもう1回だけ調べます。
- 根拠: mcs/extract/attachment_ocr.py、mcs/ops/mcs_ocr.py

#### 旧ログの手動復旧中に追記を見落とす問題を修正

- 元のログと退避コピーの再照合中に検出した変更を、復旧時に扱う既存の欠落や差し替えと区別します。ログの保存形式は変わりません。
- 根拠: mcs/core/run_log.py、tests/core/test_run_log_device_change.py

#### 旧ログの初回照合で一時的な書き換えを見逃す問題を修正

- 初回の照合で不一致が見つかった場合も再確認し、不一致の内容が変わらなければ従来どおり手動で復旧できます。保存形式は変わりません。
- 根拠: mcs/core/run_log.py、tests/core/test_run_log_device_change.py

#### 古い失敗記録が読めなくても、後続の意味解析や抽出チェックを再試行

- 意味解析と抽出チェックの入力記録を、1回につき種類ごとに最大1,024件、8 MiBまで確認します。残りは次回に回します。処理待ちに戻すのは、これまでどおり各20件までです。
- 再試行の上限で見送った件数は今回確認した範囲で数えます。入力や旧版の記録を確認できる件数や容量に達し、残りを次回に回すときは、実行結果に scan_pending を表示します。
- 更新時刻が負の値になっている記録は再試行の対象外です。ほかの種類の失敗が多いときは、確認する時間帯を区切り、残りを次回に回します。
- 処理順や保留を管理する記録が壊れている場合や、更新で容量の上限を超える場合は、実行結果に skipped_scheduler_invalid が出ます。その時点で再試行の登録を止め、すでに処理待ちに戻した件数を報告します。
- 再開位置の番号が誤って小数で保存されていても、確認をやり直して次の記録へ進みます。
- 抽出チェックを処理待ちに戻す直前に、投稿日時をもう一度確認します。日時が不明なときや正しく読めないとき、投稿から60日を超えたときは、失敗の理由を残したまま見送ります。
- 再試行の登録時に、対象の返信が別のスレッドに移っていないか確認します。移動した返信は失敗の理由を残して見送ります。
- 旧版で失敗した意味解析は、1回につき20件まで照合します。親投稿と対象の投稿がすべて元のスレッドにあり、入力が変わっていないことと、新着通知の記録がまだ使えることを確認できた場合に限り、再登録と同時に現行版へ移します。試行回数と通知できる範囲はそのままです。
- 旧版の意味解析で実行世代を指定していた場合や、履歴だけを処理する場合、通知の記録を正しく読めない場合は、失敗の理由を残して見送ります。旧版の抽出チェックも同様です。
- 旧版で失敗した意味解析を再試行するときは、返信の取得や自分の投稿の確認で見つけた新着も対象に含めます。親投稿と返信の通知元が違っても、元の記録を個別に照合します。過去の投稿と新着の返信が混在していても、通知できるのは新着だけです。
- 通知の試行回数や進捗が読めなくても、別の投稿だと確認できれば対象の通知を続けます。保留中の通知は、投稿番号が異なっていても保存済みの通知レシートで対象を確認します。保留理由の記録がなく、試行回数が0回でも、同じ新着から同じ投稿の通知を再登録しません。どの投稿の記録か分からないときは通知を見送ります。
- 同じ投稿に新着の記録が複数ある場合、保留中の通知を元の新着記録と保存済みの通知レシートの両方に照らし合わせます。新着記録と対象の投稿が一致すれば、保留するのは元の通知だけです。同じ投稿のレシートがない場合や照合できない場合は通知を見送ります。重複防止の条件は従来どおりです。
- 旧版で作られたレシートのない通知は保留のまま残します。旧版の記録と重複防止キーを照合し、元の新着に今回の投稿が含まれず、別のスレッドだと確認できた場合に限り、今回の通知を続けます。
- 保留中に本文だけが訂正されても、同じ新着から同じ投稿の簡易通知を再登録しません。通常通知と簡易通知はどちらも、登録後に同じ新着と投稿の組が保留になった場合、送信直前に見送ります。
- 処理待ちの間に通知元が取り消され、古い通知記録の文字を正しく読み取れない場合は、通知を見送り、解析結果を保存します。
- 自動再試行に使った実行世代の記録が不正な場合は、再試行の上限を延長しません。この記録がない場合の扱いは変わりません。
- 再解析の進捗を記録している場合は、再試行の登録と同時に進捗の番号も更新します。番号が無効と記録されている場合や、番号を正しく更新できない場合は、その項目の再試行は登録しません。
- 根拠: mcs/semantic/semantic_drain.py、mcs/semantic/semantic_runtime.py、mcs/semantic/semantic_notice.py、mcs/semantic/semantic_due_selection.py、mcs/semantic/semantic_scheduler_state.py、mcs/semantic/semantic_intake_hold.py、mcs/semantic/semantic_qc.py

#### 更新直後に履歴を読み取れないときの記録消失を防止

- 更新履歴の形式を保ち、処理中の更新を照合する記録を別に保存します。更新先や承認が一致しないときや、再起動を要求したか分からないときは、次の更新と自動復旧を保留します。
- 通常の更新で更新ツールと更新先がともにv1.5.3以降の場合は、設定と履歴の照合が済んでから、更新を適用したことを知らせる通知を登録します。承認条件、通知先、再送の条件は変わりません。
- 適用や巻戻しの途中で止まった場合や、旧版の更新で後処理だけが残った場合も、承認結果と適用先を照合します。適用中の記録に導入設定の照合値がある場合は、設定の一致も確認します。旧設定の退避直後に中断した場合は、クラウド予算の旧既定値を移行する前に、退避した内容と移行後の選択を照合します。旧ファイルが元の場所にも残っているときは、再び退避せずに復旧を保留します。履歴の保存を確認できなければ、完了を通知せず後処理を保留します。まちそいの起動失敗を知らせる通知では、更新の完了を断定しません。
- MCS単独で使う場合は、常駐処理の再起動を要求したあとも、更新履歴の保存を確認します。再起動の再試行を予約できた場合は、更新の適用と再起動要求の失敗を別々に知らせます。再試行で適用通知を再送することはありません。Hermes連携では、これまでどおり更新履歴を確認してから再起動前に通知を引き渡します。
- 保留中は記録を削除せず、管理者に確認してください。過去に失われた履歴は自動復元しません。
- 根拠: mcs/ops/update/update_apply.py、mcs/ops/update/update_execution.py、deployment/recovery/mcs_recover.py、docs/guides/UPGRADE_AGENT.md

#### 訪問予定の再読み込み後も比較中の7日間を維持

- 日別の予定を読み直すときは、最初の読み込みが終わっていなくても7日間の件数を取り直します。「7日分」を閉じていた場合は、件数を取得できなかったときだけ開いてお知らせします。入力途中の予定を破棄する前の確認は従来どおりです。
- 根拠: mcs/views/local_chat/schedule.js

#### 訪問メモを開くときの履歴表示の処理を軽く

- 初回の表示で、過去の版ごとに記入者と日時、本文の欄を作り直す処理を省きました。保存や照合の後は、引き続き履歴を更新します。
- 根拠: mcs/views/local_chat/visit_memos.js

#### 閲覧のみのときは訪問メモの入力前に案内

- 訪問順にチャットを開いたときの案内も、メモを書き込めるかどうかに合わせます。
- 根拠: mcs/views/local_chat/chat.js、mcs/views/local_chat/visit_memos.js、docs/guides/LOCAL_CHAT.md

#### 訪問準備で読み込めなかった投稿をその場で再確認

- 患者や部屋が一致しないときや、投稿を読むために画面の更新が必要なときは、投稿を表示せずに画面上部の丸い矢印での更新と訪問の開き直しを案内します。読み込み中や、同じ時点の投稿を取得済みの場合は、欄を開き直しても重ねて読み込みません。
- 閉じた訪問の投稿や、別の部屋の投稿が含まれる応答は、次の訪問の表示には使いません。通信が途切れたときの案内も、再接続と画面の読み直しを区別しました。
- 根拠: mcs/views/local_chat/visit_run.js、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/app.js、mcs/views/local_chat/ui_kit.js、docs/guides/LOCAL_CHAT.md

#### 訪問中に未確認の残薬数が0に変わる問題を修正

- 空欄で「−」を押すと数量欄にカーソルが移ります。小数点だけを入力した段階では上下の矢印キーを押しても数値に変わりません。
- Chromeでは数量欄の中の小さな矢印を隠し、ホイールで次の薬にスクロールしても数量が変わらないようにしました。入力した数量は左右の「−」「＋」や上下の矢印キーで増減できます。
- 根拠: mcs/views/local_chat/pharmacy_residuals.js、mcs/views/local_chat/homecare.css

#### 一部の部屋の自動アーカイブ理由に不備があっても、ほかのお知らせを作成できるように修正

- 理由が未記録または null の場合は、従来どおり参加状況の確認を案内します。保存済みの記録は変更しません。
- 根拠: mcs/ops/local_chat/local_chat_notifications.py

#### 保存した処理位置が大きすぎると添付の読み取りが止まる問題を修正

- 文字認識、ローカル抽出、クラウド抽出の各処理で、保存した位置を読み込むときに値の範囲を確かめます。
- 根拠: mcs/extract/attachment_ocr.py、mcs/extract/attachment_inference.py

#### 未送信の通知が多いときの添付ファイルの選択を効率化

- 添付の選択時だけ、未送信の新着通知から有効な投稿IDを従来の順序で重複も含めて先頭500個まで読み取ります。引数なしの取得では引き続き全件を返します。
- 根拠: mcs/ingest/collection_stages.py、mcs/core/ledger/ledger_outbox.py、mcs/core/ledger/ledger_capture.py

#### 暗号化外部バックアップの設定を保存できない問題を修正

- 提供元ごとにファイルを分けた形式と `config.json` にまとめた形式の両方で、バックアップ設定の保存元を共通設定と同じ `settings` として記録します。記録形式や費用上限は変わりません。
- 競合や書き込み前の中断で設定を保存しなかった場合と、保存結果を確認できない場合を区別して表示します。
- 根拠: mcs/ops/mcs_setup.py、tests/ops/test_backup_setup.py、docs/guides/CLOUD_LLM.md

#### 会議一覧で出席者の読み込み回数を削減

- 日別の一覧は従来どおり患者の所属を判定し、対象の会議がある場合だけ、同じ読取トランザクションで出席者を一括取得します。
- 根拠: mcs/homecare/core/homecare_meetings.py

#### 未解消のシグナル一覧で根拠投稿の読み込みを削減

- 一覧では保存済みのシグナルから根拠の投稿IDを選びます。通知での原文表示や検索時の引用先の確認は従来どおりです。
- 根拠: mcs/views/patient_brief.py

#### MCSとの一括対応付けで保存結果が分からないときの再送を防止

- 一括対応付けは1人ずつ保存します。保存先でエラーが起きても、それまでに保存した対応付けは残ります。
- 根拠: mcs/views/local_chat/homecare.js

#### チャット一覧で要約の「要確認」が「処理待ち」になる問題を修正

- モデルごとに投稿の順序を保って最大64件ずつ進捗を照会し、そのモデルの照会がすべて成功してから結果を反映します。
- 根拠: mcs/views/extraction_progress.py

#### 患者一覧と添付ファイルで部屋情報の重複読み取りを削減

- 旧版のスナップショットに保存済みの見出しがあれば、その行を引き続き使います。同名の確認方法は変わりません。
- 根拠: mcs/views/local_chat_view.py、mcs/notify/notify_signal_text.py

#### クラウド抽出で書き込みが競合した箇所を正しく記録

- 準備や抽出でエラーが起きたときも、解放時のデータベースエラーで元の原因を上書きしません。
- 処理権の解放だけに失敗した場合は、従来どおり解放のエラーを報告します。
- 根拠: mcs/extract/llm/extract_llm_runner.py

#### AI利用記録が壊れているときに料金表の期限切れとして処理を進める問題を修正

- 当月の利用額に加え、期間予算が有効な間は期間の開始までさかのぼって利用額と記録の欠落を確認します。
- 送信先の停止記録で、停止の種類や根拠の形が正しくないものは、停止なし・認証停止・支払い停止と読まずに料金の未確認として扱う。古い記録へは戻らない。
- 失敗の範囲の形が壊れた応答は、支払い拒否であっても0円で精算せず、結果を保存しない。予約した最大額を保つ。
- 壊れた回路の記録は、料金表が有効なら従来どおり一定時間後に送信を再開できる。料金表も期限切れの間は、時間が過ぎても期限切れとは扱わない。
- 料金、予算の上限、送信先の切替、再開の承認条件は変わらない。
- 根拠: mcs/llm/cloud_policy.py、mcs/llm/cloud_inference.py、mcs/llm/admission/cloud_circuit.py、mcs/llm/transport/failure_scope.py、mcs/patients/patient_context_refresh_unit.py

#### 読取りが中断したときにクラウドの未処理分を多く見積もる問題を修正

- 未処理分を確認できないときは `plan`・`estimate` で `state` が `partial`、`send_decision` が `observation_incomplete` になる。`section_reasons.routes` に理由を示し、`routes`、一度限りの再抽出分、推奨する1日の要求件数は `null` とする。
- 部分報告では料金の確認日、日次・月次の上限、切替先、比較集計などを省く。使用実績による補正値の項目名は `usage_calibration.tokens_per_character` から `usage_calibration.tokens_per_char` に変わる。未精算の記録も確認するため、読取りに時間がかかる場合がある。
- `log`・`compare` は確認できた履歴・比較結果を保ち、`observation` に中断を示す。4操作とも部分報告を表示できれば終了コードは0。
- 比較件数にも矛盾がある場合、通常の報告で終了コード1だった `plan`・`estimate`・`log` が、比較を再集計しない部分報告では0になることがある。`compare` は読み取れた履歴を再集計し、同じ矛盾があれば1で終了する。
- 根拠: mcs/ops/cloud_cli.py、tests/ops/test_cloud_cli.py

#### バックアップの成否とクラウド送信の失敗理由を分けて判定

- 成否欄で受け付ける値は ok、failed、null です。欄の省略は引き続き認めます。不正な値があると backup_record_invalid を返します。
- クラウド送信の失敗理由は既知のエラーコードと一致する文字列だけを返します。配列やオブジェクトは表示しません。
- 根拠: mcs/ops/backup/backup_evidence.py

#### 手順を保存した後も入力中の完了メモを残し、画面に収まらない通知の件数を表示

- 手順の保存結果が遅れて届いた場合、すでに表示した新しい版や、同じ版で取得したしおりや経過メモを保ちます。
- 残りの件数から一覧を開くと、通知ベルの検索と絞り込みが解除され、「すべて」に切り替わります。
- 根拠: mcs/views/local_chat/collab_feed.js、mcs/views/local_chat/notifications.js

#### 履歴や添付の取得中に届いた操作を集計前にも取り込む

- 更新や復元の保留、設定の変更、処理期限の到達を確認したときは追加の取込みを行いません。
- 根拠: mcs/ingest/run_check.py

#### 投稿の集中を調べるときのメモリ使用量を削減

- 過去の投稿数と職種の変化を集計するときに、投稿を1件ずつ読み取ります。
- 根拠: mcs/signals/signal_detectors.py

#### 患者情報の表示時に根拠の照合を効率化

- 出所の種類、投稿ID、本文のハッシュが一致する候補について、従来どおり対象者や引用位置、詳細を照合します。
- 根拠: mcs/views/patient_context_view.py

#### 協力薬局が同じ依頼を再び引き受けると事業所の統計が一部欠ける問題を修正

- 依頼と精算は依頼日で、インシデントは発生日で集計します。受諾までの時間は、案件の登録時刻以降に「依頼中」から「引受け」「報告済」「精算済」のいずれかに変わった最初の記録を使い、案件ごとに1回だけ集計します。
- 受諾率と精算額の計算方法は変わりません。必要な監査記録を読み取れない場合は、その期間の協力薬局の集計ができないことを示します。
- 根拠: mcs/homecare/pharmacy/pharmacy_statistics.py、tests/views/test_office_report.py

#### 協力薬局の受諾履歴の不整合を示す診断名を登録

- 在宅専用のエラーコードに invalid_cooperation_history を追加しました。患者要約の診断名や解析候補の指紋は変わりません。
- 根拠: mcs/core/error_codes.py、tests/core/test_error_code_registry.py

#### 直近7日の緊急の印を確認項目と同じ条件に修正

- 初回の集計で投稿、確認項目、過去の印がどれもない場合は、台帳に集計用の記録を書き込みません。過去の印だけが残っている場合は、緊急の印を見直します。
- 残っている緊急の確認項目は元の日付で数えます。確認項目が保存期限を過ぎ、投稿からも本人の緊急状態を確認できない場合、以前の緊急の印は集計から外れます。ほかの種類の印は、この再判定では消しません。
- 投稿の追加や訂正で通常の集計をやり直すときも、緊急以外の確認項目が保存期限を過ぎて件数が減った場合は、その日の記録を残します。新旧の件数は足しません。投稿から抽出した依頼には訂正を反映します。
- 患者名または部屋の種類が変わったときは、保持している35日分の緊急の印を作り直します。
- 投稿に変化がなくても、緊急の確認項目が増えたり、同じ件数のまま入れ替わったりした日の緊急の印を更新します。最後の項目が保存期限で消えただけでは、その日は再集計しません。ほかの印は従来どおり、投稿やその修正、抽出結果の更新時に集計します。集計に失敗した場合は次の集計で更新します。
- 根拠: mcs/views/patient_day_marks.py

#### 定期処理で投稿の変化を確認する負荷を軽減

- 投稿の件数と最大IDを1つのSQL文の中で別々に集計し、保存済みの入力指紋と同じ形式を保ちます。
- ジョブの接続で入力に書き込みがあった場合は、従来どおり処理前後の入力指紋を比較します。
- 根拠: mcs/ingest/derive_inputs.py、mcs/ingest/run_check.py

#### 薬剤の照合で投稿ごとに同じ検索文を作る処理を削減

- 薬剤の照合元を選ぶSQLをモジュールの読み込み時に組み立てます。投稿IDは照会のたびに渡し、取得した行は再利用しません。
- 根拠: mcs/medications/drug_map.py

#### クラウド抽出の後始末中に更新すると、古い処理が未着手の投稿まで解放する問題を修正

- 解放を見送った投稿の処理期限は変更しません。
- 最初の準備に失敗し、後始末でもデータベースエラーが起きた場合は、準備時のエラーを報告します。
- 根拠: mcs/extract/llm/extract_llm_runner.py

#### 抽出の再試行時刻を調べる際の処理を削減

- 記録のメタデータが不正なJSONの場合や、投稿が別の部屋にある場合、投稿が削除済みの場合は、引き続き再試行の対象から除きます。
- 根拠: mcs/extract/llm/extract_llm_selection.py

#### 施設一覧で確認項目の集計に不要な読み込みを削減

- 施設を開いたときのボードと患者ボードでは、これまでどおり直近7日間の変化と次回の訪問予定を読み込みます。
- 施設の次回巡回、表示範囲、取得不足や未集計の扱いは変わりません。閲覧記録が必要な場合は、従来と同じ対象を記録できたときだけ結果を返します。
- 根拠: mcs/views/facility_board.py、mcs/views/patient_board.py

#### 抽出の終了時に起きる書き込み競合と保留の取り消しを修正

- 終了時に書き込みを続けられる場合は、解放に失敗した投稿や、処理を始める前に中断した投稿の解放を試みます。
- 根拠: mcs/extract/llm/extract_llm_runner.py

#### 部屋の自動アーカイブ時に通知用の記録が抜ける問題を修正

- 部屋ごとに最終同期の予約、解析対象の世代更新、通知用の記録をまとめ、確認待ちの解除と同時に確定します。
- 根拠: mcs/ingest/frontier_retry.py、mcs/core/ledger.py

#### 収集後に部屋の一覧を読み直す処理を削減

- 一覧に戻った部屋や無効な記録を除いた後に、照合が必要かを判定します。最新の投稿と履歴の先頭の両方で確認した初回の失敗は従来どおり記録し、引き継ぐ記録があればアーカイブ状況を照合します。
- 根拠: mcs/ingest/frontier_retry.py、tests/ingest/test_walk_tick_cap.py

#### 患者一覧などの表示に使うキャッシュの更新処理を軽量化

- 同じ世代の総件数が対象グループの上限未満なら、追加時の全件走査を省く。上限以上ではキーの先頭要素を直接比較する。
- 根拠: mcs/views/generation_store.py

#### 保留中の通知が参照する添付ファイルの容量を重複して表示する問題を修正

- 件数と容量を添付IDごとに集計します。容量が不明な添付は従来どおり件数に含めます。
- 根拠: mcs/core/maintenance.py

#### 抽出の書き込みが競合した後も保留期限を維持

- 処理権の解放に失敗した後で、持ち越した抽出結果を新たに保留する場合は、その時点で決めた期限を使います。処理期限を延長した後も、新しい保留や終了時の解放を反映します。
- 投稿を取得するたびに処理の記録を分けています。元の処理が解放や延長をやり直しても、すでに確定した保留や、次に投稿を取得した処理の期限を上書きしません。
- クラウドで過去の投稿を抽出する際、保留の再試行や新しい保留への切り替え時に、履歴の条件も本文の変更も確認できなければ、有効な処理期限を残します。
- 根拠: mcs/extract/llm/extract_llm_errors.py

#### 保存先の名前に記号があっても指定したフォルダだけを整理

- 日次と更新前のバックアップ、中断したコピー、定期整理の一時ファイルで、ファイル名だけをパターンに照合します。
- 根拠: mcs/core/local_backup.py、mcs/core/maintenance.py

#### 収集台帳のコピーと一時ファイルに関する訂正

- 次の項目の末尾にある「別の設置先に及ぶことがあります」は、まちそいの台帳を先に修正した時点の記録です。今回の追加修正で、収集台帳のコピーと一時ファイルも自分の設置先だけを整理します。以前に削除されたファイルは元に戻りません。

#### 添付のバックアップが消える問題と、別の設置先を操作する問題を修正

- 一覧の読み取りエラーで整理を見送った場合、日次コピーを新たに公開した回は収集の実行記録の `homecare_backup_skipped` に `files_failed` が残ります。どの添付が利用中か分からないコピーも見つかった場合は `files_unreadable` が優先されます。続く圧縮処理でエラーが起きたときは `errors` を確認してください。同日分を再利用した回は記録に出ないことがあります。
- 日次処理では、最新の日次コピーで利用中の添付に加え、ほかのコピーだけで使う添付も原本が残っていれば中身を確かめ直します。保管先の添付が同じ大きさのまま破損していた場合は、原本の内容を照合してから写し直します。コピーの一覧を読み取れなかったり、時間切れになったりして、原本の保持期限までに写し直せないと、添付を復元できないことがあります。
- 必要なら対象の世代を新しい私有ディレクトリに復元し、稼働先を入れ替えずに `files_restored` と `files_missing` を確認してください。台帳の検査に通っても、原本から補えて不足が0件でも、保管先にすべてそろったとは限りません。
- 日次コピーの一覧を読み切れなければ、まちそいの台帳の古い世代の削除と圧縮も見送ります。更新前コピーの一覧を読み切れなければ、その入れ替えを見送ります。これらの見送りだけでは実行記録に残りません。システム状態の画面を開いたときに日次コピーの一覧を読み切れなければ、日次の写しは「日付未確認」と表示されます。
- 失敗した更新の後始末では、自分の設置先に作った更新前コピーだけを削除します。この修正より前に別の設置先で圧縮・削除されたコピーや添付は元に戻りません。
- エラーが出ずにコピーが一覧から抜けた場合や、保存済みの添付の一覧が台帳と食い違う場合は、必要な添付が消えることがあります。残す世代の数、圧縮の形式、原本の保持期限は変わりません。収集の台帳のコピーの整理と、作成途中で残った一時ファイルの片付けも変わらず、設置先のパスに記号が含まれると別の設置先に及ぶことがあります。
- 根拠: mcs/core/local_backup.py、tests/core/test_local_backup_homecare.py、docs/guides/BACKUP.md

#### 巻戻し直前の在宅台帳を見落としてまちそいが起動する問題を修正

- 退避先を確認するときに、リンクが切れている場合や、一覧を途中までしか読めない場合も起動を保留します。退避先が未作成の場合や、一覧に所定の名前のコピーがないと確認できた場合は、この確認だけで起動を止めません。
- 初回の確認と再確認のどちらでも、更新記録に破損の印と退避情報がそろっていれば、退避先の一覧や実行中の版を調べずに起動を保留します。別の場所に復元したコピーの扱いは変わりません。
- 根拠: mcs/core/local_backup.py、mcs/ops/update/update_homecare.py

#### 更新や巻戻しの中断後に、古い在宅台帳のまま復旧が完了する問題を修正

- 本体と独立復旧ツールで、退避先の記録が残る場合にプログラムの版を照合します。中断した統合を取り消した直後も同じ確認を行います。
- 既存の保留を優先します。版の再確認だけで止まった場合は端末に案内を表示し、完了通知や収集の再起動は求めません。
- 独立復旧ツールでは、保留の案内を端末に表示できなくても、保留の理由と終了コードを維持します。
- 根拠: mcs/ops/update/update_recovery.py、deployment/recovery/mcs_recover.py

#### 巻戻し中にまちそいが古い在宅台帳を開いてしまう問題を修正

- 読み直した更新記録に破損の印がなく、退避情報がある場合は、その記録から台帳に対応する旧版を特定します。実行中の版が一致しない場合や、版を確認できない場合は起動を保留します。別の場所に復元したコピーの扱いは変わりません。
- 根拠: mcs/ops/update/update_homecare.py

#### 退避した在宅台帳を選ぶときに更新記録が読めなければ返却を中断

- 退避した台帳を選ぶときにも、退避先の記録を保存するときと同じ方法で、更新記録の破損と処理中の記録の有無を確認します。
- 根拠: mcs/ops/update/update_homecare.py、tests/ops/test_update_homecare_restore.py

#### まちそいが復旧前の在宅台帳を新しい形式に変えてしまう問題を修正

- 操作名が巻戻しを示さず、巻戻しの指定もない記録は、これまでどおり通常の更新として扱います。退避の記録が残っていても、台帳に対応する旧版だと確認できれば開けます。
- 標準の台帳を別名で指定した場合も同じ確認を行います。別の場所に復元したコピーの扱いは変わりません。
- 根拠: mcs/ops/update/update_homecare.py、mcs/ops/update/update_recovery.py

#### 通知カードが多い期間の確認集計を改善

- 期間の終了前に記録され、撤回されていない確認のうち、カードごとに最も早い時刻を使います。
- 月初などで対象のカードが少ないときは、集計にかかる時間が増えることがあります。
- 対象の確認が多いときは、集計中に使うメモリやディスクの一時領域が増えることがあります。
- 根拠: mcs/views/inflow_stats.py、tests/views/test_mcs_stats.py

#### 定期収集で履歴の取得や再照合を予約する際の照会を削減

- 再照合の予約が待機中の患者を候補から外し、残った候補は登録直前にも予約の有無を確認します。
- 患者を指定せずに全履歴の取得を予約するときは、すでに全履歴を取得した患者を一覧の作成時に除きます。
- 根拠: mcs/ingest/job_ops.py

#### 初回取り込み時のまちそいの通知を効率化

- 新しい部屋の同期位置は、処理したページの進み具合を反映して一度だけ保存します。
- 根拠: mcs/homecare/core/homecare_notifications.py

#### 台帳を開く際の投稿集計を効率化

- 最大の投稿IDと投稿総数を同じSQL文の中で別々に集計し、最大IDより小さい投稿が後から加わった場合も検出します。
- 根拠: mcs/core/ledger_relation_guards.py

#### 設定の移行中に未確定の値や一時的な欠落を採用する問題を修正

- 旧形式の設定を返す前に、同じ入力先でファイルの内容と移行に関わる名前を再確認します。ディレクトリの更新時刻が変わらない場合も、退避ファイルや一時ディレクトリを確認します。
- 書式だけの違いを検出したときも読み取りを保留します。既存の data 内で無関係なファイルが更新されただけなら、設定の読み取りを続けられます。
- 再確認の後の変更や、確認の合間に複数回移行して元に戻した場合は、変化を検出できないことがあります。
- 設定の保存形式、読み取りの上限、提供元の選択、費用上限、承認条件は変わりません。
- 根拠: mcs/core/mcs_util.py

#### MCSの対応付け候補を探すときに保持する患者情報を削減

- 従来どおり患者一覧の全項目を最後まで読み取り、患者ID、氏名、かな、版、生年月日だけを照合と表示に使います。連携済みの患者を含め、読み取れない欄があれば照合を始めません。
- 根拠: mcs/homecare/core/homecare_api.py、tests/homecare/test_mcs_patient_import.py

#### マニュアルの最初に使い方ダイジェストを追加

- 公開版の資料案内から、同じコミットの管理用ガイド10件をGitHubで開けます。
- 根拠: scripts/development/manual_site/layout.mjs、docs/guides/manual/errors.md

#### 登録情報を表示するときの重複処理を削減

- 最新の取得記録と直近の成功記録は従来どおり両方を取得して検証します。両方のJSONが同じ型の文字列またはバイト列で、内容も一致するときだけ、その呼び出しでの復号結果を再利用します。
- 根拠: mcs/views/project_metadata_view.py

#### 移動先のない通知を選んだ後も未保存の入力を保護

- ベルの一覧で移動先のない件名を選ぶと、一覧が閉じてベルにフォーカスが戻ります。ベルが隠れているときは、見出し、本文、「本文へ移動」の順に、表示できる場所に戻ります。途中で別の操作に移ったり、画面を離れたりした場合は、フォーカスを戻しません。
- ベルから開いた通知設定に未保存の変更がある場合は、これまでどおり閉じる前に確認します。
- 通知の配信先や既読にする条件、移動先がある通知の動作は変わりません。
- 根拠: mcs/views/local_chat/notifications.js

#### MCSの再通知で既読を確認する処理を軽くする

- 投稿ごとにすべての既読記録を調べていました。今後はその投稿の宛先候補に絞り、部屋・投稿・職員が一致する既読の記録を探します。既読の記録がなければ照合を省きます。
- 根拠: mcs/homecare/core/homecare_notifications.py、tests/homecare/test_homecare_notification_sync.py

#### 今日の17時を選ぶと再通知が2時間後に変わる問題を修正

- 「後で」に移ったときに候補を更新します。今日の17時を選んだときにも時刻を確認し、指定できなくなっていれば保存せずに選び直すよう案内します。
- 根拠: mcs/views/local_chat/notifications.js

#### 時間切れで未配送の添付が追跡終了の確認から漏れる問題を修正

- 受領記録の照合を始めた件数だけ再開位置を進めます。最初の照合前に時間切れになった場合は、確認件数を0件とし、再開位置を維持します。
- 追跡を終了できる条件、処理件数と時間の上限、監査記録と保存形式は変わりません。
- 根拠: mcs/notify/notify_auto_repair.py

#### 意味解析の待ち件数を調べる際のデータベース負荷を軽減

- 同じ読み取りで集計した意味解析の待ち件数から新着分を引いて、履歴の待ち件数を求めます。
- 根拠: mcs/ops/semantic_observe.py

#### 投稿の再取得時に添付の読み取り結果への照会を削減

- 添付一覧が省略された場合と、添付がないことが明示された場合を区別します。削除済みの投稿は、本文を一部しか取得できない場合も添付を撤回します。
- 根拠: mcs/core/ledger/ledger_capture.py

#### 関係者・事業者の一覧を開くときの読み込みを削減

- patient_context --view participants では設定を読み込んだ後、投稿者の記録を直接参照します。「記録の食い違い」では引き続き患者の記録と投稿者を照合します。
- 根拠: mcs/views/mcs_view.py

#### 患者一覧でMCSの連携状況を集計するときの読み取りを削減

- 台帳の連携先と保留の情報を1回の集計内で再利用します。MCSの公開コピーとの照合結果は次の集計に持ち越しません。
- 根拠: mcs/homecare/core/homecare_participation.py、mcs/homecare/core/homecare_api.py、mcs/homecare/core/homecare_links.py

#### 直近7日の変化を表示するときの読み込みを削減

- 投稿件数の印は台帳に保存し、患者一覧の照会でのみ除外します。
- 根拠: mcs/views/patient_board.py

#### 患者一覧の集計を補う際の重複処理を削減

- 集計が不足している部屋の候補は、最新の投稿時刻が新しい順に並べます。同時刻ならMCS IDの昇順です。投稿時刻が分からない部屋と投稿がない部屋は最後に並べます。
- 根拠: mcs/patients/patient_list_stats.py

#### 患者情報の同じ画面で連絡先や次の訪問を確認しやすく

- 文字が大きい場合や幅が足りない場合は操作欄を折り返します。患者の注意事項と本人確認の表示、読込条件、編集権限は変わりません。
- 根拠: mcs/views/local_chat/patient_profile.css、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/homecare.css

#### 調剤方法の変更履歴と訪問報告書の作成画面で表示範囲を明示

- 履歴は全期間、報告書の作成画面は前回の訪問日の翌日から今回の訪問日までが対象です。前回の訪問がなければ今回の訪問日までの記録を表示します。
- どちらの画面でも新しい順に20件まで表示し、ほかにも記録があるときは一覧の前にお知らせします。
- 根拠: mcs/views/local_chat/pharmacy_defaults.js、mcs/views/local_chat/pharmacy_documents.js

#### 「訪問前の1枚」で直近の確定記録を取り出す処理を改善

- 訪問の新しい順にすべての記録を読み、最初に見つかった確定済みの1件だけを辞書に変換します。
- 根拠: mcs/homecare/pharmacy/pharmacy_previsit.py、mcs/homecare/pharmacy/pharmacy_records_reports.py

#### 直近の投稿を優先して抽出するときの集計を効率化

- 直近30日の開始時刻を含めて集計し、保管中かどうかを患者ごとに判定します。
- 根拠: mcs/extract/llm/extract_llm_selection.py

#### 保存先に記号があると復旧後に別の台帳を開く問題を修正

- 通常の更新時と同じ方法で保存先を SQLite の URI に変換します。台帳を開けない場合は引き続き失敗として記録します。
- 根拠: mcs/ops/recovery_postcheck.py、tests/ops/test_recovery_postcheck.py

#### 登録データの一覧で観測項目の定義を照合する際の重複計算を削減

- 取得に成功した記録の照合では、カルテ番号と正規化した全項目の定義が同じ場合に限り、計算結果を再利用します。照合用の値が保存されている場合は、参照先の定義を毎回読み直します。初回の取得に失敗した項目の名称も従来どおり検証します。
- 一覧で定義を照合するときは、読み終えたデータへの参照を順次外し、一時的なメモリ使用量を抑えます。
- 根拠: mcs/views/project_metadata_view.py、mcs/views/registered_data.py

#### 複数の患者の登録データを読み出す際のメモリ使用量を削減

- 未取得の観測項目を補うために先読みした索引は、その患者の最後の項目を処理するまで再利用します。
- 根拠: mcs/views/registered_data.py

#### 更新前の準備と公開後の稼働を版ごとに確認

- 確認したコミットと検証結果を版ごとに記録し、中断した操作を再開する前に適用先と照合します。
- 技術的な受入、本番での稼働、自動公開の条件、正式公開と中央登録を分け、体験版とマニュアルの配信を個別に確認します。
- 根拠: scripts/development/release_readiness.py、scripts/development/release_readiness_migrations.py、scripts/development/release_readiness_health.py

#### 閲覧用コピーの作成中に台帳の更新ログがたまる問題を軽減

- コピー中は読み取り時点を固定し、コピーが成功した直後に専用接続の読み取りを終了します。ほかの接続が古い時点を読み取っている間は、引き続き更新ログの整理が制限されます。
- 根拠: mcs/core/snapshots.py

#### 配布元の照合に使うファイル一覧を更新

- 配布するソースと照合用の一覧が一致しない場合は、公開前に処理が止まります。
- 根拠: mcs/ops/release_owner_source.py、deployment/sdc-release-owner.json

#### 自動更新の通信準備中にほかの処理のタイマーが止まる問題を修正

- 通信前にシグナルハンドラーの登録が拒否された場合は、タイマーを解除せずに MAIN_THREAD_REQUIRED を返します。
- 根拠: adapters/sdc/release_auto_transport.py

#### 依頼一覧で関連する対応候補の読み取り回数を削減

- ページ内で同じ部屋の依頼が1件だけの場合は、従来どおりその依頼を指定して読み取ります。
- 根拠: mcs/views/mcs_view.py、mcs/ops/commands/request_loops.py

#### 訪問を選び直すと残薬の確認欄が二重に出たり消えたりする問題を修正

- 訪問の選択を空欄に戻したときも、前の読み込み結果やエラーは表示しません。
- 残薬の確認結果を待つ間に操作者が交代し、同じ画面にとどまったときは、訪問を選び直すよう案内します。
- 元の操作者に戻っても、交代前の読み込み結果やエラーは表示しません。薬の年表で前後14日の照会・提案を追加で読むときも同じです。操作者を初めて選んだときは読み込みを続けます。
- 根拠: mcs/views/local_chat/pharmacy_residuals.js、mcs/views/local_chat/pharmacy_drug_timeline.js、mcs/views/local_chat/homecare.js

#### 連携サマリーの旧版が多いときの照合を効率化

- 対象の患者とカルテごとに、紐付けが一致する最新の成果IDを同じSQL文の中でまとめて求めます。最新版のコメントが空の場合や本文が壊れている場合も、コメントが残る旧版を従来どおり点検します。
- 根拠: mcs/core/inference_dependency_loss.py、tests/core/test_inference_dependency_loss.py

#### 一部の部屋の記録に不備があっても、ほかの部屋の保留を確認できるように修正

- 理由が未記録の旧形式と、理由が null の記録は引き続き有効です。自動アーカイブの条件は変わりません。
- 根拠: mcs/ingest/frontier_retry.py

#### 失効した通知に新しい担当者が登録される問題を修正

- 対象は、送信結果が不明のまま失効の時刻が残っている通知です。巡回では、いちばん新しい通知が失効していても、古い通知や投稿ごとの記録には切り替えません。
- 通知カードで本人が担当を外す操作、古い表示からの引き継ぎの拒否、二重に押したときの扱いは変わりません。
- 同じ操作を再送したときは、最初の結果を返します。通知の状態が変わった後は、もう一度操作すると確認し直します。
- 根拠: mcs/ops/commands/mcs_operations.py、mcs/notify/notify_actions.py

#### 巻戻しの記録が食い違うときに、復旧とまちそいが処理を進めてしまう問題を修正

- 巻戻しの指定がない通常の更新と、正しい巻戻しの扱いは変わりません。操作名と指定の両方が失われた巻戻しは、通常の更新と区別できません。
- 在宅台帳の退避が記録されていて、更新前後の版を示す番号の形式が不正な場合も、標準の台帳を開きません。停止中の収集や通知は、保留が解消するまで再開しません。
- 根拠: mcs/ops/update/update_journal.py、mcs/ops/update/update_homecare.py、mcs/ops/update/update_recovery.py、deployment/recovery/mcs_recover.py

#### 巻戻しの記録を確認できないときに結果の確定を保留

- 手動・予約の巻戻しや実行環境の移行中断からの復旧で、結果を保存する直前に入出力エラーが起きた場合に限り、記録を一度読み直します。受付、対象の更新、復元の保留状態を照合し、確認できなければ既存の復旧処理に引き継ぎます。
- 根拠: mcs/ops/update/update_apply.py、mcs/ops/update/update_journal.py

#### 巡回の「やり直す」で後から設定した担当が外れる問題を修正

- 一括確認の明細がない場合に、別の投稿の担当登録や依頼の作成を指定すると、従来どおり取消対象が見つからなかったと記録します。
- 巡回から通知カードに担当を設定したときだけ、受領に担当の版番号（triage_revision）を追加します。汎用の受領照会でもこの番号を取得できます。依頼の版番号（revision）や画面での表示範囲は変わりません。
- 通知に失効の記録が残っていると、担当を引き受けた直後でも解除できないことがあります。同じ時刻に同じカードの同じ版を指す有効な担当設定の受領が複数ある場合も、解除しません。
- 一括確認の明細と担当設定の受領が同じ操作IDで台帳に残っている場合は、どちらも取り消せません。別の一括確認や通知の再表示など、担当設定と関係のない操作と判別できる場合は、本人の明細だけを取り消せます。
- 根拠: mcs/ops/commands/mcs_operations.py、tests/ops/test_mcs_operations.py

#### 巡回の保存に失敗しても巡回や訪問の変更が残る問題を修正

- 巡回と入居者ごとの訪問、その監査記録を、重複の確認が終わってからまとめて確定します。
- 根拠: mcs/homecare/core/homecare_rounds.py、mcs/homecare/core/homecare_api.py

#### 保存先のデバイス番号が変わったときの旧ログの照合を修正

- 元のログと退避コピーを開き直し、取り込み済みの範囲をそれぞれ保存済みのSHA-256と照合します。再照合の前後にファイルの属性も確認します。
- 根拠: mcs/core/run_log.py、tests/core/test_run_log_device_change.py

#### 調剤グループや混合の指定がない処方の比較を効率化

- 指定がなければ、明細の追加や変更、今回記載されていない行を調べた段階で比較を終えます。
- 片方でも指定があれば、どの調剤グループや混合に属するかを特定できない明細も含めて従来どおり比較します。
- 根拠: mcs/homecare/pharmacy/pharmacy_copy.py

#### 処方の「別の剤へ移す」で使える数字キーだけを表示

- 移動元の剤を除いた順に1〜9を割り当てます。「新しい剤へ」は引き続きNで選べます。
- 根拠: mcs/views/local_chat/pharmacy_rp_table.js、tests/views/local_chat_dom/suites/rx_reception.js

#### 処方の初期値を作るときに用法の対応表をまとめて取得

- 初期値に使える対応と、解除済みの行を含む各行の版を同じ検索結果から取得します。
- 登録時には対応表を読み直し、撮影後にほかの人が変更した対応をそのまま残します。
- 根拠: mcs/homecare/pharmacy/pharmacy_read_session.py、mcs/homecare/pharmacy/pharmacy_read_mappings.py

#### 患者コンテキストの資料選びで添付の重複確認を削減

- 通常投稿の選択には、同じ設定で患者全体を確認したときのOCRモードを使います。添付の状態と署名は患者全体と選択した資料の範囲でそれぞれ確認します。
- 根拠: mcs/patients/patient_context_refresh_readiness.py

#### 新着の意味解析で保留が多いときの照合処理を軽量化

- ジョブIDと入力世代の組をまとめて照合します。世代が記録されていないジョブは、従来どおり入力内容から世代を判定します。
- 根拠: mcs/semantic/semantic_due_selection.py

#### 設定確認で意味解析の結果を調べる際の読み取りを削減

- 比較用の結果がない場合は、AI解析結果の正確な件数を調べます。
- 検証済みの結果を採用する設定で比較用の結果がある場合だけ、公開結果の有無を確認します。
- 根拠: mcs/ops/setup/setup_check_warnings.py

#### 職員別サマリーで連携IDを照合できないときの集計期間を修正

- 台帳が未導入の場合や有効な連携IDがない場合は、従来どおり職員の内部IDで確認履歴を照合します。
- 確認時刻を取得できた場合の上限は従来どおり7日です。
- 根拠: mcs/notify/notify_digest.py

#### Slack通知の更新や返信で不要な照会を削減

- 親の通知と返信の送達履歴を別々に調べ、送達済みの添付がある場合だけ添付の確認記録を照会します。本文の手動修正と送達結果が不明な添付の扱いは従来どおりです。
- 根拠: mcs/notify/notify_attachment_identity.py

#### カード通知の本文や添付を送る際の重複した確認を削減

- Slackで添付をまとめて共有する直前に、履歴から復元したファイルIDと今回の送信で得たファイルIDを使い、不足がないかを確認します。
- 根拠: adapters/common/worker_parts.py

#### Slackで回答の送信に失敗しても「表示しました」と案内する問題を修正

- 送信先や権限の確認方法は変わりません。Slackの送信制限（429）では従来どおり待機後に送信できるかを確認し、許可されていれば1回だけ再送します。
- 案内の送信に失敗しても回答本文は再送しません。
- 根拠: adapters/slack/actions.py

#### 処方元の統合候補を探すときの重複処理を削減

- 未統合の処方元ごとに、正規化した名称とそこから「医療法人」などの語を除いた名称を用意して比較します。
- 根拠: mcs/homecare/pharmacy/pharmacy_sources.py

#### 職員の予定の保存に失敗しても変更が残る問題を修正

- 職員の予定と監査記録は、訪問との重複警告を作成できた時点でまとめて確定します。
- 根拠: mcs/homecare/core/homecare_api.py

#### 職員一覧の表示内容と閲覧範囲を確認する試験を追加

- 資格は無効にしたモジュールの分も含めてコード順に返します。外部IDは解除済みの連携も含めて登録が新しい順に、当番は終了済みのものを除いて登録順に返します。
- 根拠: tests/homecare/test_homecare.py、mcs/homecare/core/homecare_records.py

#### 統計で職員の稼働設定をまとめて取得

- 在籍職員と稼働設定を左結合し、稼働曜日と1日の目安件数を取得します。設定がない場合だけ既定値を使い、保存済みの稼働曜日が空なら週の目安は従来どおり0件です。
- 根拠: mcs/homecare/core/homecare_stats.py

#### 確認待ちの候補一覧で、元の投稿を照合するための読み込みを削減

- 閲覧できる患者と部屋の絞り込みは、これまでどおりページを分ける前に行います。次のページの有無を調べるために読み込む101件目は、実際に表示するときに照合します。
- 根拠: mcs/homecare/core/homecare_api.py

#### MCS投稿の通知先を確認する際の重複処理を削減

- 配信前の確認結果は同期ごとに破棄します。再通知と個別の通知では、その都度確認します。
- 根拠: mcs/homecare/core/homecare_notifications.py

#### 薬の年表で照会・提案を追加で読んだときに未保存の入力が消える問題を修正

- 同じ交付日の別の処方は個別に読み込めます。待っている間に別の欄へ移したフォーカスはそのままにします。
- 患者や閲覧範囲の変更、操作者の交代、年表の再読み込みで古くなった追加取得の結果やエラーは表示しません。操作者を初めて選んだときは読み込みを続けます。
- 根拠: mcs/views/local_chat/pharmacy_drug_timeline.js、tests/views/local_chat_dom/suites/rx_drug_timeline.js

#### 訪問の「会話の文字」を読むときのメモリ使用量を削減

- 全発言を読み取って件数を照合し、表示する発言と続きの有無を確かめる1件だけを辞書にします。下書きと処方の照合には引き続き全発言を使います。
- 根拠: mcs/homecare/core/homecare_transcription.py、mcs/homecare/core/homecare_transcript_routes.py

#### 薬局の訪問記録を折りたたんでも発言の再生が続く問題を修正

- 音声の先読みを中止し、後から届いた音声も再生しません。録音や同意の扱い、閲覧権限、確認手順は変わりません。
- 根拠: mcs/views/local_chat/visit_transcript.js

#### 未割当タスクの期限超過通知で、当番交代時の通知漏れと不要な書き込み待ちを修正

- 当番と通知履歴を同じ時点で確認します。当番がいない場合は在籍中の管理者が対象です。作成者も含め、同じタスクの同じ確認日分は1人につき1件まで登録します。深夜には前日分と当日分が続けて登録されることがあります。
- 作成・更新時の即時通知、担当者がいるタスクの通知、既読・非表示・先送りの扱いは変わりません。
- 根拠: mcs/homecare/core/homecare_tasks.py、tests/homecare/test_unassigned_notification_poll.py

#### 訪問歴で各訪問日の入居先をまとめて取得

- 同じ日の訪問は入居先を共有し、訪問日が1日だけのときは従来の照会を使います。退居日を含める規則と、転居日の入居先の優先順は変わりません。
- 根拠: mcs/homecare/core/homecare_facilities.py、mcs/homecare/core/homecare_visit_history.py

#### 患者の範囲を切り替えるときに訪問報告書の確認画面が重なる問題を修正

- このとき「戻る」を選んだだけでは報告書は確定しません。「まとめて確定」をもう一度押すと、宛先ごとに書面を読み直して照合します。改めて内容を確認してから確定できます。
- 別の書面の提供記録で一覧が更新されても、確定する報告書とその内容が変わらなければ、「まとめて確定」の下に「確定していません。もう一度押してください。」と表示します。職員や患者の範囲が変わった場合や、確定する権限がなくなった場合は表示しません。
- 根拠: mcs/views/local_chat/homecare.js、mcs/views/local_chat/pharmacy_documents.js

#### 患者を1人に絞ったときの訪問件数の集計を効率化

- 対象が空か有効な患者IDが1件のときは、集計前にSQLで対象を絞ります。複数人のときは、従来どおり患者別に集計して職員の並び順を保ちます。
- 根拠: mcs/homecare/core/homecare_visits.py

#### 患者情報、調剤、訪問予定で対象と操作を確認しやすく

- 共通の表見出し、入力欄のラベル、タブの選択表示を見直しました。チャットの本文と操作、通知の件名と説明、検索結果の項目の間隔を広げました。
- 調剤の工程別の見出しと一覧を分け、訪問予定の管理では患者ごとの会議と職員の予定を区切りました。
- 根拠: mcs/views/local_chat/style.css、mcs/views/local_chat/homecare.css、mcs/views/local_chat/patient_sheet.js、mcs/views/local_chat/pharmacy_dispensing.js、mcs/views/local_chat/schedule.js

</details>
