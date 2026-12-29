# 前回期間未確定時の適格定期剤抽出・除外理由分離・手動一括開始日適用案（#1868）

[純粋計算モジュール](../../mcs/homecare/pharmacy/pharmacy_unconfirmed_regular_starts.py)は、前回処方の服用期間が未確定のときに、手動で一括開始日を指定できる適格定期剤の抽出、剤別除外理由の分離、一括適用案および反映後操作の遷移を DB・現在時刻・タイムゾーンに依存せず副作用なしで返す。画面・API・保存処理への接続は後続で扱う。

## 公開関数
- `plan_candidates(current, entries, *, reference_ended_on=None, disabled=False)`: 適格定期剤候補（`eligible_rps`）、剤別除外理由（`excluded_rps`）、未確定理由と頓服等の混在有無（`unconfirmed_reason`）を返す。初期入力 0（`initial_filled_count=0`）、事前選択 0（`preselected_rp_nos=[]`）、期間確定フラグは初期オフ（`confirm_periods=False`）。
- `apply_batch_start(plan, selected_rp_nos, started_on, *, disabled=False)`: 明示選択された適格定期剤だけに開始日を一括適用し、暦日加算（`started_on + days - 1`）で終了日と元に戻す用の変更前スナップショット（`undo_snapshot`）を返す。適用時に各行の現在状態（`origin`・`manual_edited`・`explicitly_cleared`・既存日付）を再確認し、保護対象行を含む剤は理由付きで拒否して変更しない。再適用時の集計（`applied_rp_nos`・`origin`・`applied_started_on`）は常に結果行と整合させる。
- `edit_rp_start(state, rp_no, started_on=None, *, ended_on=None, clear=False)`: 反映後に 1 剤だけ手修正（`origin="manual"`）または明示の意図消去（`clear=True`、`origin="cleared"`）を行い、他剤と未確定状態を保持する。`clear=True` と日付の同時指定および `clear=False` での開始日省略は `InvalidFields` とする。
- `undo_batch_start(state)`: `manual_batch_start` 適用分のみ空欄へ戻し、手修正・意図した消去・原本指定・既存日付を保持しつつ旧自動分（`auto`）を復活させない。すでに `invalidated=True` の案は失効状態を維持する。
- `reconcile_previous_version(state, current_previous_version, *, previous_prescription_id=None, previous_period_confirmed=False, disabled=False)`: 前回処方の版・処方 ID・確定状態・復旧無効化フラグ（`disabled`）を照合し、不一致や無効化時は旧案のみ無効化して手修正・意図した消去・原本指定を保持する。一度 `invalidated=True` になった案は旧版での再照合でも復活させず、`plan_candidates` 再実行でのみ解消する。

## 対象外・除外理由・安全不変条件
- 前回処方が確定済み（`previous_period_confirmed`）または復旧無効化（`disabled`）時は本経路の対象外として空候補（`unconfirmed_reason=None`）を返す。
- `match_status` は `"unique"` のみ適格とし、`interrupted`・`resumed`・`unresolved_change`・未知値・`None` は除外理由（`match_*` / `match_unconfirmed`）を付けて対象外とする。非定期（`prn_not_eligible` 等）、終了日相違（`different_previous_end`）、残薬不明/競合（`residual_unknown` / `residual_conflict`）、夕からの途中変更（`mid_course_change`）、混在RP（`mixed_rp`・`new_or_added_line`）、原本指定・既入力日付（`original_start_specified` / `existing_period_preserved`）、手修正済み（`manual_edited`）、意図した消去（`explicitly_cleared`）、日程不明（`schedule_unknown`）、重複（`duplicate`）、期間可否障害（`period_eligibility_error`）を 1 剤ごとに分離し、旧 `auto` のみを安全にクリアして入力済み日付を消さない。
- `reference_ended_on` 未指定時は候補剤の一意最頻終了日を基準とし、同数で割れた場合は全剤を `different_previous_end` として自動選択しない。Issue の「終了記録日ごとに束ね」に対し、一度に返す束を1つに限るのは、開始日を1回だけ入力するため、根拠の終了日が違う剤を同じ開始日にそろえないようにするためである。別の束は `reference_ended_on` で指定する。\n- 未確定理由の `non_regular_mixed` は、前回側の開始日がない頓服等（または前回処方の混在フラグ）だけで判定する。今回だけの頓服は前回が未確定になった原因にしない。\n- `plan_candidates` に一括適用済み（`manual_batch_start`）の日付が入った行を渡した場合は、`existing_period_preserved` で対象外にし、値を保つ。
- 入力への副作用は 0 とし、不正型（`origin`・`match_status`・`prescription_id`・`stored_position`・日付・非 `bool` の `period_confirmed`・壊れた `lines`/`eligible_rps`・`bool` を `int` 扱いしない検査）は `InvalidFields` で通知して未登録エラーコード文字列の `ValueError("...")` を送出しない。いずれの操作でも `confirm_periods=False`・`period_confirmed_history=False`・`next_continuation_basis=None` を維持する。
