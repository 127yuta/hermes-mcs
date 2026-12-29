# 登録済み調剤指図の3版状態・薬剤師向け確認差分・一般応答非漏洩投影（#1818）

親 Issue `#1791` の第 1 段（`1791/1`）として、`pharmacy_dispensing.py`・`pharmacy_change_impact.py`・`pharmacy_prescriptions.py` の既存契約を使い、調剤指図の 3 版状態判定、薬剤師向け確認差分の純粋組立て、および一般応答への非漏洩投影を副作用 0 の読取専用モジュール `mcs/homecare/pharmacy/pharmacy_dispensing_diff_view.py` として提供する。

## 契約

1. **3 版状態と遷移判定（`evaluate_version_state`）**: 登録時・現在・作業開始時を分離し、登録直後の未固定（`content_version`/`content_digest` が `None`）は空欄だけで失効させず `pre_start_follow_current`（現行追随）とする。固定後の実質変更は `post_start_substantive_change`（`changed=True`・差戻し/再開対象）、調剤内容不変の版増加は `content_unchanged_version_bump`（やり直し 0）。指図取消・処方取消・処方差替え・旧版・取得不能では旧指示を合成しない。
2. **薬剤師向け確認差分（`build_pharmacist_diff_view`）**: 照会は `unanswered`・`answered_pending_decision`・`partially_reflected`・`withdrawn` の 4 区分へ分類し、有効な残薬使用先と同一 `inquiry_id` の二重提示を抑止する。事務下書き・QR 本文・メモ・旧承認を除外し、未確定経緯は `basis_unrecorded`、取得不能は `partial_unavailable` として `no_review_needed` と分離する。`blocked_reasons`・`required_detail_sections` を保持し、入力・状態を変更しない。
3. **権限境界と非漏洩投影（`project_general_order` / `project_order_response`）**: 常駐薬剤師セッションかつ患者・指図・処方・処方元範囲内でのみ `pharmacist_diff` を付与し、事務・権限変更・紐付かない版・範囲外は通常指図の許可項目のみ、未認証・患者違い・別指図は `None` を返して存在フラグ・件数・理由を漏らさない。

## 対象外（後続 `1791/2` / `#1819`・`#1792`）

- `pharmacy_dispensing_api.py`・`pharmacy_api.py` への DB/HTTP 接続、先行各機能からの DB 読出し統合、画面遷移 UI。
