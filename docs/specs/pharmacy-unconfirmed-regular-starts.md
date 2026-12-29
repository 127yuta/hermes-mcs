# 前回期間未確定時の適格定期剤抽出・除外理由分離・手動一括開始日適用案（#1868）

[純粋計算モジュール](../../mcs/homecare/pharmacy/pharmacy_unconfirmed_regular_starts.py)は、前回処方の服用期間が未確定のときに、手動で一括開始日を指定できる適格定期剤の抽出、剤別除外理由の分離、一括適用案および反映後操作の遷移を DB・現在時刻・タイムゾーンに依存せず副作用なしで返す。画面・API・保存処理への接続は後続で扱う。

## 公開関数
- `plan_candidates(current, entries, *, reference_ended_on=None, disabled=False)`: 適格定期剤候補（`eligible_rps`）と剤別除外理由（`excluded_rps`）を返す。初期入力 0（`initial_filled_count=0`）、事前選択 0（`preselected_rp_nos=[]`）、期間確定フラグは初期オフ（`confirm_periods=False`）。
- `apply_batch_start(plan, selected_rp_nos, started_on, *, disabled=False)`: 明示選択された適格定期剤だけに開始日を一括適用し、暦日加算（`started_on + days - 1`）で終了日を算出する。出所は `manual_batch_start`（前回推定 `auto` と区別）、期間確定フラグは `False`、頓服・除外剤・未選択剤は変更しない。
- `edit_rp_start(state, rp_no, started_on=None, *, ended_on=None, clear=False)`: 反映後に 1 剤だけ手修正（`origin="manual"`）または意図した消去（`origin="cleared"`）を行い、他剤と未確定状態を保持する。
- `undo_batch_start(state)`: `manual_batch_start` 適用分のみ空欄へ戻す。手修正・意図した消去・原本指定は保持し、旧自動分（`auto`）は復活させない。
- `reconcile_previous_version(state, current_previous_version, *, previous_prescription_id=None, previous_period_confirmed=False, disabled=False)`: 前回処方の版・処方 ID・確定状態・復旧無効化フラグ（`disabled`）を照合し、不一致や無効化時は旧案のみ無効化して手修正・意図した消去・原本指定を保持する。

## 対象外・除外理由・安全不変条件
- 前回処方が確定済み（`previous_period_confirmed`）または復旧無効化（`disabled`）時は本経路の対象外として空候補を返す。
- 非定期（`prn_not_eligible` 等）、終了日相違（`different_previous_end`）、残薬不明（`residual_unknown`）、残薬競合（`residual_conflict`）、夕からの途中変更（`mid_course_change`）、混在RP（`mixed_rp`・`new_or_added_line`）、当回原本開始日指定（`original_start_specified`）、手修正済み（`manual_edited`）、意図した消去（`explicitly_cleared`）、日程不明（`schedule_unknown`）、重複（`duplicate`）、期間可否障害（`period_eligibility_error`）を 1 剤ごとに除外し、原本値と手修正を保持する。
- `reference_ended_on` 未指定時は候補剤の一意最頻終了日を基準とし、同数で割れた場合は全剤を `different_previous_end` として自動選択しない。
- 入力への副作用は 0 とし、不正入力は `InvalidFields` で通知して未登録エラーコード文字列の `ValueError("...")` を送出しない。いずれの操作でも `confirm_periods=False`・`period_confirmed_history=False`・`next_continuation_basis=None` を維持し、期間確定済み履歴や次回自動継続根拠を生じさせない。
