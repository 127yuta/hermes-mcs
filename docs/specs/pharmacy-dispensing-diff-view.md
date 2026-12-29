# 登録済み調剤指図の3版状態・薬剤師向け確認差分・一般応答非漏洩投影（#1818）

## 目的

親 Issue `#1791` の第 1 段（`1791/1`）として、`pharmacy_dispensing.py`・`pharmacy_change_impact.py`・`pharmacy_prescriptions.py` の既存契約を使い、調剤指図の 3 版状態判定、薬剤師向け確認差分の純粋組立て、および一般応答への非漏洩投影を副作用のない読取専用モジュール `mcs/homecare/pharmacy/pharmacy_dispensing_diff_view.py` として提供する。

## 契約

1. **3 版状態と遷移判定（`evaluate_version_state`）**
   - 登録時（`registered`）・現在処方（`current`）・作業開始時固定版（`work_started`）を明示的に分離する。
   - 登録直後で `content_version`・`content_digest` が共に `None`（未固定）の場合は空欄だけで失効させず、`unfixed_at_registration` かつ `pre_start_follow_current`（着手前訂正は現行へ追随）と判定する。
   - 作業開始後に固定済み `content_digest` が変化した場合は `post_start_substantive_change`（`changed=True`・`rework_required=True`・`remand_or_restart`）、`content_digest` 同一のまま版のみ増加した場合は `content_unchanged_version_bump`（作業やり直し 0）とする。
   - 指図取消・処方取消・処方差替え・旧版・取得不能では `synthesize_old_instructions=False` を維持し、旧指示を現在版へ合成しない。
2. **薬剤師向け確認差分（`build_pharmacist_diff_view`）**
   - 照会は `unanswered`（未回答）・`answered_pending_decision`（回答あり未判定）・`partially_reflected`（一部反映）・`withdrawn`（取下げ）の 4 区分に分類し、有効な残薬使用先と同一 `inquiry_id` は二重提示しない。
   - 事務の下書き・QR 本文・メモ・旧承認を除外し、確定できない経緯は `basis_unrecorded`（根拠未記録）とする。
   - 取得失敗・対象不能時は `partial_unavailable`（部分取得不能）とし、`no_review_needed`（要確認なし）や解決済みと混同しない。既存の `blocked_reasons`・`required_detail_sections` を保持し、入力や作業状態を変更しない。
3. **権限境界と非漏洩投影（`project_general_order` / `project_order_response`）**
   - 常駐薬剤師セッション（`auth_method == "session"`・有効・`pharmacy.pharmacist` 保有・権限変更なし）かつ患者・指図・処方・処方元範囲内でのみ `pharmacist_diff` を返す。
   - 事務・権限変更・紐付かない処方・処方元範囲外では通常指図の許可項目のみを返し（差分の有無に依らず同一応答）、未認証・患者違い・別指図では `None` を返して存在フラグ・件数・理由を漏らさない。

## 対象外（後続 `1791/2` / `#1819`・`#1792`）

- `pharmacy_dispensing_api.py`・`pharmacy_api.py` への DB/HTTP 接続、先行各機能からの DB 読出し統合、画面遷移 UI。
