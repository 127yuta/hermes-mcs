# 4職種の Module 宣言の設計案と、契約に足りないもの

訪問看護・訪問クリニック・ケアマネージャー・介護施設の4つの調査文書をもとに、在宅台帳のモジュール契約（`Module`）へ載せるときの宣言の案をまとめます。あわせて、今の契約では書けないものを一覧にします。**この文書は設計案です。実装したのは、[未応答の検出の共通関数（#1130）](#未応答シグナルと患者の状態項目の職種一般化1130)と、[不足の表](#契約に足りないもの)で「対応済み」とした行だけです。** 残りの実装は職種ごとに issue（#1012〜#1015）で範囲を決めてから行います。

- 調査文書: [訪問看護](visiting-nursing.md)・[訪問クリニック](visiting-clinic.md)・[ケアマネージャー](care-manager.md)・[介護施設職員](facility-staff.md)
- 契約の説明: [在宅台帳のモジュール契約](../specs/homecare-module-contract.md)
- コードの基準: `group/hc-module-slots`（2026-12-20）。統計（`statistics`）・予定チェックの種別の表示名（`check_rules`）・取込みの実行（`api.run_importer`）の口が入った後の契約です。

## 前提にする所有者の判断（2026-12-19）

- **ケアプランは写しを受け取る。** hermes-mcs が持つのは、受け取ったケアプランの写し（版と受け取った日）と進行状態だけです。正本は介護ソフトとケアプランデータ連携システムに置き、hermes-mcs から正本を作ったり送ったりする経路は作りません（[care-manager.md「所有者の決定」](care-manager.md#所有者の決定2026-12-19)）。
- **施設向けの面は居住系施設を主な対象にする。** 対象はグループホーム・有料老人ホーム・サービス付き高齢者向け住宅で、特養は主な対象にしません。施設職員の業務システムは作らず、訪問側の製品に施設との境界の面を足します（[facility-staff.md「所有者の決定」](facility-staff.md#所有者の決定2026-12-19)）。

## 今の契約でできること

`mcs/homecare/core/homecare_modules.py` の `Module` が宣言を受け、`Registry` が有効なモジュールの宣言を集めます。動きを持つのは次のものです。

| 宣言・口 | 動き |
| --- | --- |
| `migrations`・`tables` | モジュールの表を作り、表の分類を検査する |
| `qualifications`・`roles`・`done_requires` | 職員の資格、患者ごとの担当の役割、実施済みにできる資格 |
| `shared_qualifications` | 複数の職種で使う共通の資格（看護師・准看護師・医師）のうち、使うもの |
| `visit_kinds`・`visit_counting` | 訪問の種類と、月・週の回数に数える種類 |
| `visit_limits` | 患者か職員の週・月ごとの回数・日数と、予定チェックで確かめる上限 |
| `event_kinds`・`unavailable_events`・`meeting_kinds` | 訪問以外の予定と会議の種類 |
| `system_actors` | 取込みなど人でない実行者と、書いてよい監査の種類 |
| `settings`・`errors` | システム設定のキーと、ブラウザへ返してよいエラーコード |
| `record_retention` | 記録の種類ごとの保存期間の設定と、完結の日の読取り（表示だけで、削除はしない） |
| `workflows` | 利用者ごとの工程の状態・遷移・期限と、状態を変えるのに要る資格 |
| `check_rules` | 予定チェックの判定の種別と表示名（種別は `<名前>_` で始まる） |
| `importers`＋`api.run_importer` | 定期の導出が起動する取込み（複数を有効にできる） |
| `statistics` | 統計の画面への寄与（事業所の件数・台帳の統計・日付つき事業所レポート） |
| `report_words` | 部屋の投稿を自分の訪問の報告と見なす語。自分の訪問の種類にだけ使う |
| `regular_kinds`・`urgent_kinds`・`record_kinds` | 事業所レポートと台帳の統計で数える、定期の訪問・緊急の訪問・訪問記録を伴う訪問 |
| `api` | `read`・`write`、省略できる `sheet`・`schedule_checks`・`notices`・`outlook`・`tasks` |

`outlook_kinds`・`notices`・`schedule_checks`・`suggesters`・`drafters`・`outputs` の dict は符号と表示名の対応を画面へ渡すだけです。点検はモジュールの `api.schedule_checks`、お知らせは `api.notices` が動かします。帳票はモジュールの `api.REPORTS` で足せます。core は「その日の訪問の一覧」を持ち、薬局が足している帳票はありません。

訪問の実際の開始・終了時刻は所有者の決定（2026-12-19）にもとづいて core の `visits` に予定とは別の欄として入りました（`0049_visit_actual_times.sql`）。4職種の調査が「最重要の不足」とした点は、この欄で受けます。

## 職種ごとの設計案

符号はどれも案です。モジュール名は英小文字で、宣言する符号は `<名前>.` で始めます（`check_rules` だけは `<名前>_`）。

### 訪問看護（`nursing`、#1012）

| 宣言 | 案 |
| --- | --- |
| `shared_qualifications` | `core.nurse`（看護師・保健師・助産師）・`core.assistant_nurse`（准看護師） |
| `qualifications` | `nursing.pt`・`nursing.ot`・`nursing.st` |
| `roles` | `nursing.primary_nurse`（担当看護師。`core.nurse` か `core.assistant_nurse`）・`nursing.manager`（管理者。`core.nurse`） |
| `visit_kinds` | `nursing.regular`・`nursing.emergency`・`nursing.rehab`・`nursing.mental`（精神科訪問看護。第1段に入れるかは未定） |
| `done_requires` | 上の全種類。`nursing.rehab` はリハビリ職と看護職員 |
| `visit_limits` | `nursing.weekly_days`（患者の週の日数の目安。単位は `days`） |
| `received_kinds` | `nursing.order`（訪問看護指示書。`order` を付け、`warn_days` に下の設定を指定する）。期限切れ・期限が近いお知らせと、患者一覧の期限は core が出す |
| `event_kinds` | `nursing.oncall`（オンコール当番。訪問に出られる予定なので `unavailable_events` には入れない） |
| `check_rules` | `nursing_weekly_days`（週の日数の目安を超える。`visit_limits` の判定の表示名） |
| `settings` | `nursing.order.expiry_warning_days` など |
| 表 | 指示書の訪問看護の項目（`nursing_orders`、装着医療機器・リハ指示。種類・指示医・交付日・有効期間・版は core の指示書の型）、計画書・報告書（薬局の計画書と版の型を踏襲）、訪問記録（訪問1件ごと） |
| `api` | `read`・`write`・`sheet`（今日の指示書と計画）。指示書の期限のお知らせと週の日数の点検は、上の宣言だけで core が行う |
| `statistics` | 指示書の期限切れ・計画書と報告書の下書きの件数 |
| `report_words` | 「看護」「訪看」「バイタル」など（訪問看護の訪問の種類にだけ使う） |

計画書を作れるのは准看護師を除く看護職員です。`done_requires` は「実施済みにする」ときだけ効くので、作成の資格はモジュールの書込みの経路で確かめます（薬局の計画書が `require_pharmacist` を呼ぶのと同じ形）。

### 訪問クリニック（`clinic`、#1013）

| 宣言 | 案 |
| --- | --- |
| `shared_qualifications` | `core.physician`・`core.nurse`（事務は core の `core.clerk`） |
| `roles` | `clinic.attending`（主治医。`core.physician`）・`clinic.deputy`（代医。`core.physician`） |
| `visit_kinds` | `clinic.regular`（定期の訪問診療）・`clinic.house_call`（臨時の往診） |
| `done_requires` | 両方とも `core.physician` |
| `visit_counting` | `clinic.monthly`（月2回以上の判定に数える種類） |
| `outlook_kinds` | `clinic.order_expiry`（発行した指示書の有効期間の終わり） |
| `event_kinds` | `clinic.oncall`（24時間体制の当番） |
| `check_rules` | `clinic_order_expiring`・`clinic_monthly_visits` |
| 表 | 発行した指示書（訪問看護側と同じ骨格。発行・期限・再発行の版）、往診の記録（要請時刻・理由・対応）、訪問先の運用情報（駐車場・玄関・鍵の場所） |
| `api` | `read`・`write`・`sheet`（訪問先の運用情報）・`schedule_checks`・`outlook` |
| `importers` | 段階1では宣言しない |

診療録の正本、処方箋の発行、算定は範囲外です。訪問診療の診療時間（開始・終了）は core の実時刻の欄で持ちます。

### ケアマネージャー（`caremanager`、#1014）

| 宣言 | 案 |
| --- | --- |
| `qualifications` | `caremanager.cm`（介護支援専門員）・`caremanager.chief`（主任介護支援専門員） |
| `roles` | `caremanager.primary`（担当ケアマネ。`caremanager.cm` か `caremanager.chief`） |
| `visit_kinds` | `caremanager.assessment`・`caremanager.monitoring` |
| `done_requires` | 両方とも `caremanager.cm` か `caremanager.chief` |
| `visit_counting` | `caremanager.monthly`（モニタリングの月1回） |
| `outlook_kinds` | `caremanager.certification_renewal`（要介護認定の更新時期）・`caremanager.monitoring_due` |
| `meeting_kinds` | core の `core.care_team_meeting` をそのまま使う。主催側の調整はモジュールの表に持つ。会議の画面に項目を足すなら、自分の種類を宣言して `api.MEETING_FORMS` を使う（core の種類には足せない） |
| `check_rules` | `caremanager_monitoring_overdue`・`caremanager_renewal_near` |
| 表 | ケアプランの写し（版・受け取った日・受け取り元。追記専用）、計画の進行状態（アセスメント・原案・会議調整・同意待ち・運用中）、モニタリングの当月の状態、会議の招集と回答 |
| `api` | `read`・`write`・`sheet`（今月のモニタリングと計画の進行状態）・`schedule_checks`・`outlook` |

判断②により、ケアプランを作る・編集する・外へ送る経路は持ちません。写しの受け取りは人が登録するか、受け取った文書の台帳（不足の一覧を参照）から行います。給付管理と請求は範囲外です。

### 介護施設職員（#1015）: モジュールにしない

調査の結論と判断③により、施設職員の業務を `Module` として足すことはしません。施設は「勤務」と「入居者の24時間」が中心で、訪問と患者の台帳を骨格にする契約と合わないためです。施設向けの面は、訪問側のモジュールと core の次のものとして作ります。

- 施設・入居・巡回の台帳（実装済み）と、施設の1枚（入居者ごとの申し送り票）への各モジュールの寄与
- 施設の窓口への伝達と確認の記録（[施設在宅の計画](facility-home-care.md) の S12〜S14）
- 居住系施設を主な対象にした印刷の出力

施設職員の資格や役割を `qualifications`・`roles` に持たせる必要は、今の案ではありません。施設の職員は台帳の利用者ではなく、受け取る側だからです。

## 契約に足りないもの

4職種の案を今の契約で書こうとして、書けなかったものです。「対応済み」と書いた行を除き、実装はしていません。どれも職種の issue で必要になった時点で、core の共通経路として設計します。

16と17は、合成の看護モジュール1つで宣言の口を通した確認（`tests/homecare/test_homecare_second_module_walkthrough.py`、#1011）で見つかったものです。ほかの口は、core のファイルを変えずに使えました。バックアップで数える表だけは、`mcs/homecare/homecare_backup_tables.py` の `DECLARED` に1行足します。

| # | 足りないもの | 必要な職種 | 今のコード | 方向の案 |
| --- | --- | --- | --- | --- |
| 1 | 投稿の語（`report_words`）の職種別化 | 4職種とも | 対応済み（#1176）。`Registry.report_words_for` が、訪問の種類を宣言したモジュールの語だけを返す | 追加の作業なし |
| 2 | 出力・点検・お知らせの宣言が表示名だけ | 4職種とも | 対応済み（#1177）。帳票は `api.REPORTS`、点検は `api.schedule_checks`、お知らせは `api.notices` で中身を足せる | 追加の作業なし |
| 3 | 週の日数の数え方 | 訪問看護 | 対応済み（#1187）。`visit_limits` に回数・日数の数え方と上限を宣言すると、予定チェックが超えた週・月を出す | 追加の作業なし |
| 4 | 複数名での訪問 | 訪問看護・薬局 | 対応済み（#1188）。同行の職員を `visit_staff` に持ち、空き・予定チェック・ルート案で拘束する。件数は1件のまま。資格は `companion_requires` で求められる。訪問の編集で選び、訪問予定・地図・印刷に出る | 職員の台帳にいない人の同行は #1345 で決める |
| 5 | 資格の重複 | 訪問看護・クリニック | 対応済み（#1189）。共通の資格を core の `SHARED_QUALIFICATIONS` に置き、モジュールは使うものを `shared_qualifications` に宣言する | 追加の作業なし |
| 6 | 進行状態の宣言口 | ケアマネ・訪問看護 | 対応済み（#1190）。`workflows` に工程の状態・遷移・期限を宣言すると、core が保存と検査を受け持ち、期限をお知らせと予定チェックに出す | 追加の作業なし。薬局の訪問の進行は移していない |
| 7 | 会議の種類ごとの項目 | ケアマネ・クリニック | 対応済み（#1183）。`api.MEETING_FORMS` に会議の種類ごとの項目を宣言すると、core が会議と同じ取引でモジュールの子の表へ保存し、会議の画面に出す。1つの会議が持つ値は項目ごとに1つ | 招集の相手ごとに回答を分けて持つ形は、ケアマネの issue で決める |
| 8 | 営業日 | 4職種とも | 対応済み（#1178）。事業所の休業日・祝日を core に登録し、期限は `homecare_calendar` の関数で数える | 追加の作業なし。訪問の候補日には適用していない |
| 9 | 受け取った文書の台帳 | ケアマネ・訪問看護・クリニック | 対応済み（#1181）。`received_kinds` に文書の種類を宣言すると、core が受け取った日・相手・版・有効期間を追記だけで残し、期限をお知らせと患者一覧に出す | 追加の作業なし。指示書は15 |
| 10 | 保存期間 | 4職種とも | 記録の保存期間は職種と自治体の条例で違う（ケアマネは省令2年、条例で長くなる）。対応済み（#1191）。`record_retention` に種類ごとの期間の設定を宣言すると、患者の画面が期間を過ぎた記録を示す | 自動削除は作らない。削除の手順は別の issue で設計する |
| 11 | 施設の1枚への寄与 | 4職種（施設向けの面） | 対応済み（#1184）。`api.facility_sheet` が入居者ごとの項目を返し、core が部屋・巡回順の1枚に並べる | 追加の作業なし。票の保存・確定・印刷は #572 で扱う |
| 12 | 外部の読み手 | 施設向けの面・ケアマネ | 対応済み（#1185）。`communication_subjects` に伝える内容の種類を宣言すると、core が施設・関係機関への伝達と、相手が確かめた版を追記だけで残す。予定表と文書の提供の記録にも確認を付けられる | 追加の作業なし。相手が開く画面は #720・#726、投稿からの確認の候補は #573 の後に扱う |
| 13 | `external_visits.kind` の固定値 | 4職種とも | 対応済み（#1179）。`external_visit_kinds` に種類を宣言すると、core の4種類と並べて登録できる | 追加の作業なし。職種ごとの種類は各職種の issue で宣言する |
| 14 | 医療保険・介護保険の属性 | 訪問看護・クリニック・ケアマネ | 対応済み（#1186）。保険の別を core の `patient_coverages` に期間つきで持ち、薬局の登録もここへ移した | 追加の作業なし。事業所レポートの「医療保険・介護保険」の人数は、薬局の寄与のまま |
| 15 | 指示書の型 | 訪問看護・クリニック | 対応済み（#1182）。`received_kinds` の種類に `order` を付けると、core が指示した医師・交付日・有効期間を必須にし、期間の上限を検査する | 発行と履行、職種ごとの項目はモジュールが持つ |
| 16 | 薬局の表がない台帳での事業所レポート | 薬局を一度も有効にしていない事業所 | 対応済み（#1011）。薬局の表が1つもない台帳では、薬局の寄与（`pharmacy_statistics.py`）は節を足さず、続く職種の寄与が呼ばれる。表の一部だけがないときは、取得できない節として扱う | 追加の作業なし。薬局の表がない台帳では「最新処方の服用終了見込み」を出さず、導入済みで対象がない場合だけ0人と出る（#1995） |
| 17 | 無効にしたモジュールの訪問の種類の表示名 | 4職種とも | 対応済み（#1011）。サーバーは `Registry.visit_kind_label`、ブラウザーは `homecare.js` の `visitKindName` で、同梱の全モジュールの宣言から表示名を引く | 追加の作業なし |

## 当番表との関係（#695）

夜間・休日の当番は core の当番表（`duty_assignments`、`homecare_duty.py`、#695で実装済み）が種類・日時の範囲・順番で持ち、連絡先は事業所の当番用番号だけです。各職種の `event_kinds` のオンコール（`nursing.oncall`・`clinic.oncall`）は職員の予定としての印で、訪問に出られる予定なので `unavailable_events` に入れません。当番表の割当とオンコールの予定をどう対応づけるか（同じ登録から両方へ写すか）は、職種の issue で決めます。

## 未確定の点

- 職種ごとの符号は案です。各職種の issue で、実際の利用者の業務と照らして決めます。
- 精神科訪問看護、在宅緩和ケア、包括型の訪問看護は、記録の粒度が違う可能性があり、第1段に含めるかを決めていません。
- 居住系施設の実態は調べていません。施設向けの面は実証先の施設で確かめます（[facility-staff.md「未確定の点」](facility-staff.md#未確定の点仮説と明記)）。
- 取込みは、複数のモジュールで有効にできます（#1019 の段階3）。結果の形と件数の配分は[モジュール契約](../specs/homecare-module-contract.md)のとおりです。

## 未応答シグナルと患者の状態項目の職種一般化（#1130）

投稿解析のうち、未応答の検出と患者の状態項目は薬局の視点で作られています。ほかの職種のモジュールが入るときの形を、所有者の決定（2026-12-20・2026-12-22、#1130）にもとづいてまとめます。検出の処理は共通関数にしましたが、有効なのは薬局の2種別だけです。それ以外は設計で、実装していません。

### 未応答の2つの型

| 型 | 対象 | 薬局での種別 | 共通関数（`mcs/signals/signal_detectors.py`） |
| --- | --- | --- | --- |
| 宛先の職種を属性に持つ未応答 | 自分の事業所の職種に宛てられた依頼 | `pharmacist_request_unanswered` | `_unanswered_request` |
| 自分たちが出した依頼の返事待ち | 自分の事業所が出した依頼 | `pharmacist_inquiry_unanswered` | `_unanswered_inquiry` |

- 他職種どうしのやり取りと、家族・本人宛ての依頼は検出しません。
- 決定では返事待ちの宛先を問いません。薬局の種別は医師宛ての薬の照会だけを検出しており、この範囲は変えません。宛先を広げるのは、新しい職種の検出を足すときです。
- 宛先の語は設定か取得したプロフィールの職種から `addressee.own_target_words` が選びます。プロフィールが看護師なら、今も看護師宛ての依頼を `pharmacist_request_unanswered` として検出し、文言は「薬剤師宛」になります。職種ごとの検出を足すときは、同じ依頼を2つの種別で検出しないように、語を職種ごとに分けて渡します。
- 応答した人の判定（`self_professions`・`self_organizations`）は事業所全体で1組です。1つの事業所で複数の職種を有効にするときは、職種ごとに分けるかを決めます。
- 宛先の語彙は #1193 の対応表を使います。

### 種別名の扱い

| 案 | 利点 | 欠点 |
| --- | --- | --- |
| 種別名を残し、宛先の職種を属性に足す（採用） | 保存済みのシグナル、対応の記録、抑止、外部出力をそのまま使える。移行は不要 | 薬局の種別名に職種が残る |
| 新しい種別へ移し、旧名を読み替える | 名前がそろう | シグナルのキー（`種別:患者:投稿`）が変わるため、読み替えがないと対応済みの件が再び通知される。外部の受け手にも変更が要る |

種別名は、保存済みのシグナルとそのキー、通知の段階（`signal_store.SIGNAL_TIERS`）、外部出力の一覧（`export_schema.SIGNAL_TYPES`）と契約の fixture（`tests/ops/fixtures/ext_contract_c0/`）、投稿の反応を見直す SQL（`message_observations.py`）が使っています。

属性はまだシグナルに書いていません。足すときは、属性のない保存済みの行を薬局の種別として読み、過去の行は書き換えません。外部出力へ属性を出すかは、契約の版と一緒に決めます。

### 職種の検出を足す手順

1. 職種モジュールの issue で、種別名、宛先の語、返事待ちの条件、文言を決める。
2. 共通関数の呼出しとして足す。種別は `mcs_signals.DETECTORS` のほか、解消の理由、通知の段階、表示名、外部出力の一覧にも登録する。
3. 返事待ちの種別では、`mcs_signals.py` の `_response_causes` に解消の判定を足し、`_inquiry_replied` へ検出と同じ宛先の職種を渡す。省略すると「医師」で判定するため、ほかの職種からの返答で解消されない場合がある。
4. 既定は無効にする。薬局の設定で結果が変わらないことを `tests/signals/test_signal_request_equivalence.py` で確かめる。

### 患者の状態項目

職種モジュールは `patient_state` に、採用する抽出済み項目のキー・表示名・集約の上限を宣言します。宣言の形は `patient_state_contract.py`、構成からの解決は `patient_state_configuration.py` が持ち、患者処理は職種の API・画面・移行・台帳機能を読み込みません。集約（`rollup_builder.py`）、表示（`notify_patient_summary.py`）、抽出の文脈（`extraction_context.py`）は同じ宣言を使います。

薬局の宣言は `pharmacy_patient_state.py` にあり、従来の9項目と全体の保持件数を変えません。互換 API の `PHARMACY_STATE_KEYS` と `pharmacy_state_items()`、保存・表示キーの `pharmacy_state`、項目の順序と fingerprint、薬局だけの抽出参照の形は残します。同じ項目を別職種が採用するときは所有職種を fingerprint と抽出参照へ入れて区別します。薬局だけの構成では集計世代と抽出 frame の識別も変えず、第2職種または集計・抽出に効く宣言の変更だけが必要な範囲の再集計・再抽出を起こします。

既存の抽出 detail 検証（出所・原文・本人/家族・薬剤にだけ使う項目のカテゴリ）は承認済み候補の互換性のため共通側に残し、職種の宣言はその抽出済みキーを選ぶだけにします。新しい職種の判断を共通処理へ足さず、確認済み台帳を原文や過去の推定値で書き換えません。

この変更では次を確かめます。

1. `python3 ci/stored_result_identity.py <比較元のコミット>` を実行し、保存結果の識別が変わらないことを確かめる。
2. `python3 ci/meaning_contract_gate.py <比較元のコミット>` を実行し、承認済み候補の指紋が変わらないことを確かめる。
3. `tests/patients/test_pharmacy_reports.py` と職種宣言の試験で、項目ごとの `fingerprint`・順序・値が変わらないことを確かめる。
4. 値を動かさずに移せない場合は、進めずに所有者へ確認する。
