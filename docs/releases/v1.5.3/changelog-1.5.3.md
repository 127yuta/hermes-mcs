## [1.5.3] — 2026-12-27

**まちそいの患者情報・調剤・訪問予定を見やすくし、緊急の印を修正**

まちそいの調剤ボードで、操作する直前にも患者名と処方IDを確認できます。「直近7日の変化」の緊急の印は、本人について根拠のある投稿に限ります。タスクの手順を保存している間に入力した完了メモは、同じタスクの画面が更新されても残ります。

| これまで | v1.5.3 | 確認できること |
| --- | --- | --- |
| 家族の記述にも緊急の印が付くことがある | 確認項目と同じ条件で判定 | 本人についての根拠を原文で確認 |
| 画面に通知が3件までしか並ばない | 4件以上なら残りの件数と一覧へのボタンを表示 | 表示されなかった通知も一覧で確認 |
| 操作方法を章ごとに探す | マニュアルの先頭にダイジェストを追加 | 出勤から訪問記録、引き継ぎまでの流れ |

> **更新前にご確認ください**
> - MCS単独で使っている場合は、[Macで更新](docs/guides/UPGRADE_AGENT.md#v153-へ更新するとき)してください。Slack用の接続ライブラリを3.53.0に更新します。Slackを使っていなくても再導入が必要なため、v1.5.2の画面からは予約できません。
> - 更新前にバックアップと空き容量を確認してください。台帳を更新前のコピーに戻すと、更新後の入力が失われます。復旧が保留中なら、記録を消さずに管理担当者に相談してください。
> - 独立復旧ツールを使っている場合、v1.5.3以降の更新ツールは[更新前に復旧ツールを照合](https://github.com/127yuta/hermes-mcs/blob/v1.5.3/docs/guides/UPGRADE_AGENT.md#recovery-before-update)します。v1.5.2の画面から予約した場合を含め、更新後は管理担当者が本体と復旧ツールの版を確認してください。古い版が残れば、承認を得て前回の除外設定を維持したまま再導入してください。
> - Slack・Discordのカード通知を使っている場合は、利用中の独立アダプターかHermes gatewayを再起動してください。LINE WORKSではcheckの後に独立アダプターを再起動してください。
> - 最初の集計で過去35日分の緊急の印を見直します。本人の緊急状態を確認できない旧印は集計から外れます。印がなくても、急ぎの連絡はMCS本体で確認してください。

更新時には、巻戻しの記録を確認できなければ結果の確定を保留します。取り下げた添付も、古いバックアップが参照し、原本が残っていれば、同じサイズの破損を調べて写し直します。

![スマホのマニュアルの比較。v1.5.2の検索欄の上に、v1.5.3では使い方ダイジェストを読むボタンが加わります](https://github.com/127yuta/hermes-mcs/releases/download/v1.5.3/manual-start.png)

エラーコードが分かるときは、検索欄の下の「エラーコード集」から対処を調べられます。AIに説明を頼むときは、患者情報やログを渡さず、利用中の版と操作、コードだけを伝えてください。

[全変更の説明と更新時の注意](https://github.com/127yuta/hermes-mcs/blob/v1.5.3/docs/releases/v1.5.3/changes-1.5.3.md)

### 新機能

- **患者ごとに連携先の変化を確認できます**
  患者の「関係機関」で、登録内容とMCSの投稿を比べたり、参加者名簿の変化を調べたりできます。名簿で確認できない人も、自動で担当から外れません。担当者と電話番号は別々に確認してください。

- **他職種一覧で、連携先の事業所やスタッフを探せます**
  「事業所」の「他職種一覧」では、追加設定なしでMCSの投稿者を氏名や職種で絞り込めます。参加メンバーの事業所と職種の取得は、新規導入時も更新時も未設定ならオンです。以前にオフを選んだ場合は、更新後もオフのままです。MCSの本人IDを照合できた場合だけ、個人の部屋ごとに前回の試行から24時間以上あけて取得します。この取得では氏名や連絡先を保存せず、担当者の自動登録も行いません。
- **使い方とエラーの対処をマニュアルの先頭から探せます**
  まず「使い方ダイジェスト」で一日の流れを確認できます。「エラーコード集」には、利用者が試せる操作と、AIや管理担当者が原因を調べるときの確認事項、GitHubの参照先をまとめました。

### 改善

- **過去に解析できなかった投稿を順に再確認します**
  抽出や意味解析に失敗した投稿は、再試行できるものから処理します。待機中の投稿が先頭に並んでも、後続の候補を探します。通常の更新で、保存済みの要約や患者の概況をすべて作り直す必要はありません。
- **ローカルAIがモデル名や利用枠を理由に拒否したときの再送を見直しました**
  ローカルAIの応答からモデル名や利用枠が拒否の理由だと判別できた場合、形式を変えたり本文を分割したりして同じ内容を送り直す処理を止めます。長すぎる本文の分割や、対応していない形式の切り替えは続けます。
- **訪問準備で読み込めなかった投稿だけを取り直せます**
  「投稿だけ読み直す」を押すか、欄を閉じて開き直してください。残薬を数える前の空欄で「−」を押しても、数量は0になりません。残薬がない場合は0を入力してください。
- **患者情報、調剤、訪問予定で、次の操作に必要な情報をまとめました**
  患者情報では画面幅に合わせて操作ボタンを並べ、連絡先や次の訪問を見やすくしました。広い画面ではMCSのやりとりと連絡・タスクを左右に表示します。調剤の操作欄でも患者名、患者ID、工程、処方ID、指図番号を確認できます。スマホの訪問予定では、時刻の下に訪問先と注意事項を広く表示します。
- **収集が長引いたときも、巡回の操作を集計前に取り込めるようにしました**
  通常の操作が待っていないことや、更新や復元の状態、残り時間を確認してから取り込みます。ロックの待ち時間の上限は変わりません。
- **一覧や通知で同じ記録を繰り返し読む処理を減らしました**
  患者や職員の一覧、訪問履歴、処方の確認、通知先の照合などが対象です。

### 不具合修正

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

- 在宅台帳をお使いの場合は、更新前に台帳と添付ファイルのバックアップを確認してください。薬局機能の利用にかかわらず、共通の台帳に確認履歴と登録元の部屋を記録する表を追加します（0081）。登録元の部屋を特定できない人は履歴に残し、現在の担当者として表示しません。

- 巡回操作を受け付けるすべての処理を更新してから「やり直す」を使ってください。旧版の処理が残ると現在の担当が外れることがあります。更新前に記録した担当は新版の「やり直す」では取り消せません。
- 取り下げた添付は、原本が消えると復元できないことがあります。期限前に `data/backups/` が読めることを確認してください。保管物を手で消したり、空き容量の下限を下げたりせずに空きを確保し、拒否された登録はやり直して結果を確認してください。
- 版を確認できない場合は、導入先の版と更新記録を照合してから復旧してください。保留が続く場合は `data/` の中を変えずに管理担当者へ相談してください。復旧後は端末から再起動してください。常駐のまちそいは登録が有効なら自動で再試行します。
- 旧形式の設定を初めて移行する際は、対象の処理を停止してください。バックアップの設定保存が途中で止まった場合は `config.json` の `backup` 欄と作成済みの policy JSON を確認し、再作成には新しいファイル名を使ってください。
- 料金を確認できず処理が止まった場合は、利用記録を確認し、これまでと同じ承認操作で再開してください。過去の通知の自動再送はありません。

### 技術詳細

<details>
<summary>技術詳細・根拠を表示</summary>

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

#### 選んだ患者の訪問記録・処方・課題・投稿を検索

- 期間は最長731日です。訪問日、処方の発行日、課題の登録日、投稿日時で絞ります。情報を取得できないときは、一致する記録がない場合と区別します。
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

#### 複数の職種の定型投稿の取込みを同時に動かせる仕組みに変更

- この版に入っている取込みは、薬局の1つだけです。
- 取込みが2つ以上のときは、1回に読む投稿の上限（最大200件）と残り時間を等分し、結果・エラー・持ち越しを取込みの符号ごとに記録します。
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

#### ほかの職種の投稿から訪問の候補が出ないように修正

- 「その他の訪問」には、これまでどおり有効な全職種の語を使う。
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

- 記録は追記だけで残します。新しい版を記録しても前の版は一覧に残り、誤りは打ち消しの記録で取り消します。打ち消すと前の版が今の版に戻り、期限のお知らせも、以前に確認済みにしていてもあらためて出ます。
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
