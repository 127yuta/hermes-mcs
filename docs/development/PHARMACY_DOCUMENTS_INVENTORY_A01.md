# 薬局の文書機能の棚卸し（A01）

#1099 の成果物。#1098（職種横断の文書作成・根拠管理・修正フィードバック基盤）の第1段階として、
薬局の既存の文書機能を固定SHAで棚卸し、正本と互換経路・責務境界を決める。挙動の変更はない。

- 固定SHA: `9cffe88d3cb6b789817a11da175c0db8638d27e3`（2026-12-20 の origin/main）
- 棚卸しの実施日: 2026-12-20
- 対象ファイル（#1099 の指定）:
  `mcs/homecare/pharmacy/pharmacy_records_reports.py`（302行。指定区間 175-301 は報告の書込みと写しの部分）、
  `mcs/homecare/pharmacy/pharmacy_document.py`（24行）、
  `mcs/homecare/pharmacy/pharmacy_plan_document.py`（88行）、
  `mcs/homecare/pharmacy/pharmacy_cooperation.py`（960行）、
  `mcs/homecare/pharmacy/migrations/0012_visit_records_reports.sql`、
  `mcs/views/local_chat/pharmacy_reports.js`（227行）、
  `mcs/views/local_chat/pharmacy_documents.js`（60行）、既存テスト4ファイル

## 1. 機能の全体像

薬局の文書機能は4つの系に分かれる。いずれも規則だけで組み立て、推論は使っていない。

1. **構造化薬歴と報告**（#439・#794）: 訪問の記録（下書き→薬剤師の確定→理由つき訂正版）と、
   確定した記録の写しを医師・ケアマネジャーへ報告する書面。提供の事実（方法・日・確認）だけを記録し、送信は人が行う。
2. **薬学的管理指導計画書**（#795）: 台帳から計画書を下書きし、確定した版だけを書面として出す。
   発行は出力記録（`record_output`）を伴う。
3. **連携薬局の文書**（#794 系列）: 連携の登録・代行案件・事故の記録から、
   実績報告の下書きと事故報告の写しを規則で組み立てる。会議資料に相当する共有文（計画の共有・代行のお願い等11種）も同じ枠組み。
4. **共有レンダラ**（`pharmacy_document.py`）: 表組みのHTMLと「下書き」の透かし。画面内の印刷とHTMLへ同じ行を渡す。

## 2. テーブル対応表

| テーブル | migration | 用途 | 下書きの永続性 | 正本性 |
|---|---|---|---|---|
| `pharmacy_visit_records` | 0012 | 構造化薬歴。`UNIQUE(visit_id)` で1訪問1件 | **DB永続**（status: draft/confirmed） | 正本 |
| `pharmacy_visit_record_revisions` | 0012 | 確定後の訂正版（append-onlyトリガあり） | 永続（訂正の証跡） | 正本 |
| `pharmacy_reports` | 0012 | 医師・ケアマネジャーへの報告。`snapshot_json` に確定時の写しを凍結 | **DB永続**（status: draft/confirmed） | 正本 |
| `pharmacy_care_plans` / `pharmacy_care_plan_revisions` | 0011 | 計画書の元データ（#434） | **DB永続**（status: draft/confirmed） | 正本（A01対象外だが計画書の材料） |
| `pharmacy_cooperation_enrollments` | 0014 | 連携の登録（契約・説明・終了） | 永続（下書きの概念なし） | 正本 |
| `pharmacy_cooperation_cases` | 0014 | 代行案件（依頼・応需・報告・精算） | 永続 | 正本 |
| `pharmacy_cooperation_events` | 0014。0015で作り直し（`_v2` は CHECK 変更のための移行用中間表で、RENAME 後は残らない）、0017・0018で列追加 | 連携の出来事（取込み台帳）。append-only トリガあり | 永続 | 正本 |
| `pharmacy_cooperation_patient_profiles` | 0015 | 共有プロフィール（管理番号・保険区分） | 永続 | 正本 |
| `pharmacy_cooperation_direct_contacts` | 0015 | 直接連絡の記録 | 永続 | 正本 |
| `pharmacy_cooperation_incidents` | 0015 | 事故・ヒヤリハット・苦情の記録 | 永続 | 正本 |
| `pharmacy_cooperation_pending_messages` / `import_state` | 0016・0014 | 取込みの保留・状態 | 永続（取込み基盤） | 正本 |

**文書そのものを保存する表はない**。書面（計画書・報告書のHTML・実績/事故報告の写し）は要求のたびに
保存済みの記録から組み立てる生成物で、計画書の発行だけが `record_output`（種類 `care-plan-document`、媒体 `print`）に件数を記録する。
**報告書と連携の写しは出力記録を持たない**（`record_output` を呼ばない）——#1098 の「確定・出力・提供を区別」
に照らすと、出力の記録は文書の種類でそろっていない。報告書は「提供の記録」（`record_provided_tx`）だけがあり、
印刷・表示の事実は残らない。共通契約で出力記録の要否を文書種別ごとに決める必要がある（A02 の入力）。

## 3. API 対応表（`pharmacy_api.py`、#933 の1op1エントリ）

### 読取り（GET）

| op | ハンドラの読み先 | 用途 |
|---|---|---|
| `visit-records` | `records_reports.of_patient` | 患者の薬歴の一覧（訪問の時系列順） |
| `visit-record-revisions` | `records_reports.revisions` | 訂正版の一覧（メタのみ） |
| `reports` | `records_reports.reports_of_patient` | 報告の一覧（summary では本文を読まない） |
| `report-document` | `records_reports.render_report_html` | 報告書のHTML。凍結写しと元記録の差分（`source_changed`）つき |
| `care-plan-document` | `plan_document.render_html` | 計画書のHTML。digestつき |
| `care-plan-materials` | `plan_document.draft_materials` | 計画書の材料の表示用 |
| `care-plans` / `care-plan-revisions` / `care-plan-review` | care_plans 系 | 計画の一覧・版・見直し材料（規則比較） |
| `cooperation/enrollment(s)` | cooperation.enrollment_of / list_enrollments | 連携登録の1件・一覧 |
| `cooperation/profile` | cooperation.profile_of 等 | 共有プロフィールと不足項目・台帳への反映候補 |
| `cooperation/cases` / `cooperation/case` | cooperation.list_cases / case+events | 代行案件の一覧・1件 |
| `cooperation/events` / `cooperation/events/unlinked` | events 系 | 出来事の一覧・未紐付け |
| `cooperation/contacts` / `cooperation/incidents` | list_contacts / list_incidents | 直接連絡・事故の一覧 |
| `cooperation/amount-suggestion` / `cooperation/settlement` | suggested_base_amount / settlement_rows | 精算の目安・月次の精算行 |
| `cooperation/performance` | performance_report | 実績報告の集計（管理番号のみ・個人名を出さない） |
| `cooperation/template` | templates.render | 共有文11種の写し（下記4） |

### 書込み（POST）

| op | 本体 | 権限・保護 |
|---|---|---|
| `visit-record.create` / `.update` | records_reports.create_tx / update_tx | ログイン actor。訪問と版の確認 |
| `visit-record.confirm` | records_reports.confirm_tx | **薬剤師のみ**。`patient_specific` 必須（定型文だけの確定を防ぐ） |
| `visit-record.correct` | records_reports.correct_tx | 確定済みのみ。理由1-200字必須。訂正版を残してから変更 |
| `report.draft` | records_reports.draft_report_tx | 確定済みの記録からだけ作れる。写しを凍結 |
| `report.confirm` | records_reports.confirm_report_tx | **薬剤師のみ** |
| `report.provided` | records_reports.record_provided_tx | 確定済み・未提供のみ。方法は5種の列挙。未来日は拒否 |
| `care-plan-document.issue` | plan_document.issue | 版と digest の一致を取引内で再確認。`record_output` に記録 |
| `care-plan.create/update/confirm/revise` | care_plans 系（A01対象外） | 計画の本体 |
| `cooperation/enrollment.save` | cooperation.save_enrollment_tx | 版の確認 |
| `cooperation/profile.save` / `.apply-patient` | save_profile_tx / apply_profile_to_patient | 台帳への反映は別操作で版つき |
| `cooperation/case.create` / `.update` | create_case_tx / update_case_tx | 版の確認 |
| `cooperation/contact.create` / `.update`、`incident.create` / `.update` | 各 save_tx | 版の確認 |

## 4. 文書種別の分類

#1099 の指定どおり、DB下書きと非永続AI候補を区別し、事故・実績報告と会議資料を分類する。

| 文書 | 生成の経路 | 下書きの置き場所 | 分類 |
|---|---|---|---|
| 構造化薬歴 | 人の入力（訪問中） | **DB永続**（pharmacy_visit_records） | 記録（文書の材料） |
| 医師・ケアマネジャーへの報告書 | 確定した薬歴の写しを規則で凍結 | **DB永続**（pharmacy_reports） | 報告書 |
| 薬学的管理指導計画書 | 台帳の現値から規則で組立て | 下書きは**持たない**（要求ごとに生成。計画本体の draft 状態が事実上の下書き） | 計画書（確定記録限定の出力） |
| 実績報告（連携） | 集計を規則で組立て（`performance_text`） | 下書きは**持たない**（生成物。記述欄は手入力のまま） | 実績報告 |
| 事故・ヒヤリハット・苦情報告 | 記録から規則で写し（`incident_report_text`。患者名・住所・生年月日を管理番号へ置換） | 下書きは**持たない** | 事故報告 |
| 連携の共有文11種（計画共有・代行依頼・可否返信・訪問報告・変更共有・急変連絡・精算照合・直接連絡受付・終了通知。templates.KINDS） | 台帳から規則で穴埋め | 下書きは**持たない** | 会議資料・連携文書 |
| AI候補（#664 の残件: ケアマネ向け自由記述の短文化） | **未実装** | — | 非永続AI候補（導入時の契約は#664・#1098） |

**既存DB下書きと非永続AI候補の区別**: 現在の系に AI が生成する候補は存在しない。人が入力する下書き
（薬歴・報告・計画）は DB に永続化され、訪問をまたいで作業できることが業務上の前提になっている。
#1098 が維持を求める「#664 の確定記録限定・下書き非永続化」は、**AI が提案する文**に適用される原則で、
確定した記録だけを材料にし、AI の候補文は保存せず採用時に人の記録へ転記する、という読みで両立する。
人の入力途中の下書き（DB永続）と AI の候補（非永続）を、共通契約では別の概念として扱う必要がある。

## 5. 呼出元対応表

| モジュール | 呼出元 |
|---|---|
| pharmacy_records_reports | `pharmacy_api.py`（read/write ops）、`pharmacy_previsit.py:8,33`（訪問前の1枚に薬歴の要約を載せる） |
| pharmacy_plan_document | `pharmacy_api.py` のみ |
| pharmacy_document | `pharmacy_plan_document.py`、`pharmacy_records_reports.py`（render_report_html） |
| pharmacy_cooperation | `pharmacy_api.py`、`pharmacy_cooperation_templates.py`、`pharmacy_cooperation_import.py`（取込み）、`pharmacy_statistics.py:248-260`（応需率の集計に audit を読む） |
| pharmacy_cooperation_templates | `pharmacy_api.py`（`cooperation/template`） |
| pharmacy_reports.js | `pharmacy.js`（患者画面への組込み） |
| pharmacy_documents.js | `pharmacy_plans.js`（計画書の発行操作）、`pharmacy_reports.js` 経由の報告書表示 |

## 6. 所有Issue対応表

| 機能 | 起票 | 状態（2026-12-20） |
|---|---|---|
| 構造化薬歴 | #439 | 実装済み |
| 医師・ケアマネへの報告 | #794 | 実装済み |
| ケアマネ向けドラフトの内容設計（AI補助） | #664 | **open**（残件は内容設計のみ） |
| 計画書の出力 | #795 | 実装済み |
| 計画の本体 | #434 | 実装済み |
| 連携の基盤 | #794 系列 | 実装済み |
| 連携の職種横断への一般化設計 | #1019（F4） | **open**（A01の入力） |
| homecare 基盤リファクタの版別索引 | #932 | open（親の索引） |
| 文書の共通基盤 | #1098（親）・#1100-#1103 以降 | open |

## 7. 正本と互換経路の決定

1. **正本は DB の記録**（`pharmacy_visit_records`・`pharmacy_reports`・`pharmacy_care_plans`・連携6表）。
   書面はすべて生成物で、正本をコピーした永続表を新たに作らない。
2. **確定と訂正の契約は現行を正とする**: 確定は薬剤師のみ・`patient_specific` 必須、訂正は上書きせず
   append-only の訂正版、報告は確定時の写しを凍結し元記録との差分を `source_changed` で示す。
   共通基盤へ移すときもこの契約を職種横断の既定にする。
3. **`pharmacy_document.py` は事実上の共有レンダラ**で、薬局固有の概念を持たない（title/fields/draft のみ）。
   A04（既存文書レンダリングの共通化）では、このモジュールを core 側へ移す対象とし、
   薬局側は import を張り替えるだけの互換経路にする。
4. **連携の出来事は `pharmacy_cooperation_events` が正本**。0015 で表を作り直し（SQLite は CHECK を
   変更できないため `_v2` を経て RENAME。`_v2` は残らない）、0017 でメッセージ同一性・親・取得カーソル、
   0018 で出所カルテの列を足している。本文は append-only で、取込みの証跡を改変しない。
   新しい共用はこの表と `pharmacy_cooperation_pending_messages`（未確定の取込み保留）の経路に足す。
5. **事故報告の匿名化は生成時の置換**（患者名・住所・生年月日→管理番号）で、元記録は匿名化しない。
   共通基盤でも「記録は正確に、匿名化は出力時」とする。
6. **互換経路を残さなければならないもの**: `cooperation/template` の11種は外部連携の写しで、
   相手（基幹薬局の事務局）が紙・本文の形を決める。共通基盤へ移行しても文体は維持し、
   テンプレートの所有は職種側（薬局）に残る。

## 8. 責務境界（A02・A03 への入力）

- **core 側に置くもの**: 版の確認・append-only の訂正版・出力記録・権限の骨格（確定は資格を持つ actor）・
  透かしつき文書レンダラ（現 pharmacy_document）・凍結写しと差分検出の仕組み。
- **職種（薬局）側に残るもの**: フィールドの集合と文字数制限（TEXT_LIMITS と migration の CHECK が二重の正本。
  共通契約では型付き文書定義として1か所に寄せる）・確定の必須条件（patient_specific）・宛先の列挙
  （RECIPIENTS/METHODS）・footer の設定・連携の文体テンプレート・精算のルール。
- **core から職種固有コードへの依存禁止**（#1098）に対し、現状で逆方向の依存はないことを確認した
  （core 側の homecare_records/outputs/store は薬局を import していない）。
- **重複する仕組み**: `pharmacy_document.document` と局部印刷の行の形が `pharmacy_documents.js` と二系統ある
  （HTML 文字列の生成と DOM 組立て）。A04 で単一の契約に寄せる候補。

## 9. 移行表（確定事項と未決事項）

| 現行 | 移行の方向 | 互換経路 |
|---|---|---|
| pharmacy_document.py（薬局の共有レンダラ） | core の文書レンダリングへ移す（A04） | 薬局側は薄い re-export を残せる |
| TEXT_LIMITS（Python）と CHECK（SQL）の二重定義 | 型付き文書定義（A02）に寄せ、CHECK は生成する | 移行期は両方を維持・照合テストで固定 |
| 報告の `snapshot_json` 凍結 | 共通の「確定時の写し」契約へ | 既存行は読めるまま維持 |
| 計画書の digest 照合 | 共通の出力前照合へ | 既存の発行記録は種類 `care-plan-document` のまま |
| 出力記録が計画書にだけある | 文書種別ごとの出力記録の要否を共通契約で決める（A02） | 報告書の提供記録は現行どおり維持 |
| DB 永続の人の下書き | 共通契約でも「人の入力途中」は永続で正。非永続は AI 候補に限る | 変更なし（原則の明文化のみ） |

## 10. 回帰確認（固定SHAで実施）

- `scripts/run_tests.sh tests/homecare/test_pharmacy_records_reports.py tests/homecare/test_pharmacy_plan_document.py tests/homecare/test_pharmacy_cooperation.py tests/homecare/test_pharmacy_care_plans.py`: **89 passed**（合成・一時DBのみ）
- `make lint` 相当（ruff）と `ci/gates.py` は PR の CI で確認する（挙動変更がないため差分起因の失敗はないはず）

## 11. 未検証・残る依存

- 連携の取込み（`pharmacy_cooperation_import`）は MCS 連携の経路で、A01 の指定ファイル外。B 系列の棚卸し対象。
- `pharmacy_statistics.py` は audit を直接読む（集計のため）。共通基盤で監査の読取り口を決めるときに影響する。
- `pharmacy_previsit.py` が薬歴を読む経路は訪問前の1枚の責務で、文書基盤の管轄外。境界は訪問前側に残る。
- 処方の保存形式は rx 系列（#1084 R①〜）で移行中。文書は処方を材料に読むだけなので、
  文書基盤の契約は処方の読取り口（`prescriptions.effective_for_patient` 等）に依存し、表構造には依存しない。
- AI 候補の非永続化・根拠トレーサビリティの実装契約は #664 の残件と B 系列で詳細化する。
