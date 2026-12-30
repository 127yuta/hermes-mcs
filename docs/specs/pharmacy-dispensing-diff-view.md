# 登録済み調剤指図の3版状態・薬剤師向け確認差分・一般応答非漏洩投影（#1818）

親 Issue `#1791` の第 1 段（`1791/1`）として、`pharmacy_dispensing.py`・`pharmacy_change_impact.py`・`pharmacy_prescriptions.py` の既存契約を使い、調剤指図の 3 版状態判定、薬剤師向け確認差分の純粋組立て、および一般応答への非漏洩投影を副作用 0 の読取専用モジュール `mcs/homecare/pharmacy/pharmacy_dispensing_diff_view.py` として提供する。

## 契約

1. **3 版状態と遷移判定（`evaluate_version_state`）**: 登録時・現在・作業開始時を分離し、登録直後の未固定（`content_version`/`content_digest` が `None`）は空欄だけで失効させず `pre_start_follow_current`（現行追随）とする。固定後の実質変更は `post_start_substantive_change`（`changed=True`・差戻し/再開対象）、調剤内容不変の版増加は `content_unchanged_version_bump`（やり直し 0）。指図取消・処方取消・処方差替え・旧版・取得不能では旧指示を合成しない。
2. **薬剤師向け確認差分（`build_pharmacist_diff_view`）**: 照会は `unanswered`・`answered_pending_decision`・`partially_reflected`・`withdrawn` の 4 区分へ分類し、有効な残薬使用先と同一 `inquiry_id` の二重提示を抑止する（未解決照会は残薬側へ `status_kind`・`unresolved` を引き継ぎ再確認対象に含め、参照先照会が欠落・範囲外・下書きで確認不能な場合は `partial_unavailable` かつ再確認対象とする）。事務下書き・QR 本文・メモ・旧承認を除外し、未確定経緯・版未記録の根拠行は `basis_unrecorded`、`evidence=None`（省略）や取得不能は `partial_unavailable` とし、`evidence={}`（各根拠取得済み・該当 0 件）の `no_review_needed` と分離する。`blocked_reasons`・`required_detail_sections` を保持し、入力・状態を変更しない。
3. **権限境界と非漏洩投影（`project_general_order` / `project_order_response`）**: 常駐薬剤師セッションかつ患者・指図・処方・処方元範囲内でのみ `pharmacist_diff` を付与し、事務・権限変更・紐付かない版・範囲外は通常指図の許可項目のみ、未認証・患者違い・別指図は `None` を返して存在フラグ・件数・理由を漏らさない。
4. **入力変換の責務**: `pharmacy_residual_uses`・`pharmacy_inquiries` 等の DB 行から `evidence` 辞書（`patient_id` 必須）への変換は呼出側（`#1819`）の責務とし、本モジュールは変換済み辞書のみを純粋に読む。

## 調剤ボードでの確認（#1819・#1882）

常駐モードの薬剤師が指図を開くと、指図版と処方版がそろう場合は `part=handoff`、それ以外は `part=pharmacist-diff` で詳細を読む。一覧に照会を追加せず、事務には従来の指図を表示する。開くだけで作業の開始や監査を記録することはない。

| 確認点 | 表示 |
| --- | --- |
| 処方 | 交付日、登録時・現在・作業開始時の版。作業内容を固定する前は「未固定」 |
| 照会 | 照会番号と未回答、回答あり・反映未判定、一部反映、取下げの区分 |
| 原指示 | 照合した薬と時点、原指示の版、異なる項目名。対応行が不明なら変更項目は表示しない |
| 指図作成後 | 照会や残薬の更新、根拠の訂正。表示だけで採用や確認済みにはしない |
| 残薬使用 | 追加、取消や再確認が必要な使用記録。対象が一致した場合だけ薬名と服用時点を表示 |
| 未取得 | 取得できない根拠の種類。該当なしとは区別する |

処方の確認先は版を指定して開く。指示版を照合できない場合は行番号で移動しない。患者・担当・指図を切り替えたら古い差分を破棄する。監査の入力を保って指図だけ更新した場合も、前の版の差分を残さない。

### 純粋な判定モジュールの対象外

- `pharmacy_dispensing_api.py`・`pharmacy_api.py` への DB/HTTP 接続、先行各機能からの DB 読出し統合、画面遷移 UI。
