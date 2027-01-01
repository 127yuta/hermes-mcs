# 前回期間未確定時の適格定期剤抽出・除外理由分離・手動一括開始日適用案（#1868）

[純粋計算モジュール](../../mcs/homecare/pharmacy/pharmacy_unconfirmed_regular_starts.py)は、前回処方の服用期間が未確定のときに、手動で一括開始日を指定できる適格定期剤の抽出、剤別除外理由の分離、一括適用案および反映後操作の遷移を DB・現在時刻・タイムゾーンに依存せず副作用なしで返す。#1869 では `prescription.preview` の `regular_starts` へ候補と除外理由の表示用データだけを接続する。[処方画面での選択と登録](pharmacy-prescription-entry.md)では、この候補のうち職員が選んだ剤だけに、手入力した開始日を使う。

## 公開関数
- `plan_candidates(current, entries, *, reference_ended_on=None, disabled=False)`: 適格定期剤候補（`eligible_rps`）、剤別除外理由（`excluded_rps`）、未確定理由と頓服等の混在有無（`unconfirmed_reason`）を返す。初期入力 0（`initial_filled_count=0`）、事前選択 0（`preselected_rp_nos=[]`）、期間確定フラグは初期オフ（`confirm_periods=False`）。
- `apply_batch_start(plan, selected_rp_nos, started_on, *, disabled=False)`: 明示選択された適格定期剤だけに開始日を一括適用し、暦日加算（`started_on + days - 1`）で終了日と変更前スナップショット（`undo_snapshot`）を返す。適用時に各行の現在状態（`origin`・`manual_edited`・`explicitly_cleared`・既存日付・定期剤かどうか）を再確認し、保護対象行や定期でない行を含む剤は理由付きで拒否して変更しない。行の `position` の構成か `days` が適格判定時（`eligible_rps`）と一致しない剤も拒否する（`eligible_rp_mismatch`）。このモジュールは、開始日と前回終了日の前後を判定しない。再適用時の集計（`applied_rp_nos`・`origin`・`applied_started_on`）は常に結果行と整合させる。
- `edit_rp_start(state, rp_no, started_on=None, *, ended_on=None, clear=False)`: 反映後に 1 剤だけ手修正（`origin="manual"`）または明示の意図消去（`clear=True`、`origin="cleared"`）を行い、他剤と未確定状態を保持する。`line_kind` と `non_regular_reason` から定期と分からない行（頓服など）は変更せず、定期の行がない剤は `InvalidFields` とする。`clear=True` と日付の同時指定および `clear=False` での開始日省略は `InvalidFields` とする。
- `undo_batch_start(state)`: `manual_batch_start` で適用した分だけを、何回目の適用かを問わずすべて空欄へ戻す（`undo_snapshot` はモジュール内では使わない）。手修正・意図した消去・原本指定・既存日付を保持しつつ旧自動分（`auto`）を復活させない。すでに `invalidated=True` の案は失効状態を維持する。
- `reconcile_previous_version(state, current_previous_version, *, previous_prescription_id=None, previous_period_confirmed=False, disabled=False)`: 前回処方の版・処方 ID（必須）・確定状態・復旧無効化フラグ（`disabled`）を照合し、不一致や無効化時は旧案のみ無効化して手修正・意図した消去・原本指定を保持する。一度 `invalidated=True` になった案は旧版での再照合でも復活させず、`plan_candidates` 再実行でのみ解消する。

## 前回Doで参考日を選ぶ（#1768・#1869）

同じ剤の薬はまとめて判定する。薬が複数あっても、前回の終了日と今回の日数が剤内でそろい、全薬が条件を満たせば1剤として数える。前回の開始日がなくても、記録された終了日は手動指定の参考にできる。この場合も `regular_starts.lines[].previous_ended_on` は `null` のままで、開始日を推定しない。

1. 候補の終了日が複数あれば、`regular_starts.unconfirmed.reference_end_groups` に終了日（`ended_on`）ごとの剤番号（`rp_nos`）と今回の行番号（`positions`、1始まり）を返す。日付と各番号は昇順。対象の剤はまだ選択しない。
2. 別の日を確認するときは、前回Doの新規処方の `prescription.preview` に `regular_starts: true` と `reference_ended_on` を付ける。指定した日と一致する剤だけを `eligible_rps` に返す。候補にない日や不正な日付は受け付けない。
3. 登録・訂正には `reference_ended_on` を送らない。一括指定した日付の由来は計算時に `manual_batch_start`、登録時に手入力（`manual`）とする。参考日だけを選び直しても、登録内容の照合値は変わらない。

日付を試算するときは、同じ版・同じ薬の未確定の期間だけが問題なら、記録と日程が一致する範囲で重なりを調べる。記録した終了日を過ぎた予定に、この期間だけを理由とする重なりは出さない。入院や中止など、ほかの記録は引き続き照合する。

## `prescription.preview` で返す項目

前回Doの複製で `regular_starts: true` を指定し、写し元の服用期間が未確定のとき、サーバーは `regular_starts.unconfirmed` を返す。確定済みの写し元、紙の原指示または処方せんQRに由来する処方、写し元と同じ処方版へ結ばない行だけの場合は付けない。既存の `regular_starts.lines` の参考日と `regular_starts.carryover` は変えない。

- サーバーは `pharmacy_regular_continuation.read` で前回の行を照合する。製品・用法・日時から写し元の処方 ID・版・行を特定できない場合は、その剤を候補から外して理由を返す。
- 前回の終了日が記録されている場合、期間が未確定で次の期間を自動で求められないことだけを理由に、手動指定の候補から外さない。日付と日数が合わない場合や、残薬や服用日程の確認が必要な場合は、その剤を除く。頓服などが混在していたかは写し元の記録で確かめる。
- `unconfirmed` の最上位は `reference_prescription_id`・`reference_previous_version`・`reference_previous_ended_on`・`unconfirmed_reason`・`eligible_rps`・`excluded_rps`・`initial_filled_count`・`preselected_rp_nos`・`confirm_periods`・`initial_confirm_periods`・`period_confirmed_history`・`next_continuation_basis` を持つ。`eligible_rps` の各要素は `rp_no`・`positions`・`days`・`previous_ended_on`・`previous_prescription_id`・`previous_version`・`selected` に絞り、開始日・終了日を入れない。`excluded_rps` は純粋計算モジュールの剤別理由と保持行を返す。
- 応答は候補の提示だけで、指定日の自動入力・事前選択・自動確定・`carryover` への転記を行わない。`initial_filled_count=0`、`preselected_rp_nos=[]`、`confirm_periods=False`、`initial_confirm_periods=False`、`period_confirmed_history=False`、`next_continuation_basis=None` を保つ。後から人が指定した日付と、確定済みの前回Doから引き継いだ自動値を区別する。
- `period_origins` の手入力（`manual`・`manual_retype_auto`・`batch_reference`）・明示消去（`cleared`）・原本由来・既入力日付を保護し、該当する剤は候補にせず理由を返す。消去の印と日付が混在する入力は未確定経路へ渡さず、上書きしない手入力として扱う。確定済みの自動案または開始日選択肢が使える剤には、未確定経路の候補と除外理由を重ねない。紙の読取保留がある行は候補にしない。

## 対象外・除外理由・安全不変条件
- 前回処方が確定済み（`previous_period_confirmed`）または復旧無効化（`disabled`）時は本経路の対象外として空候補（`unconfirmed_reason=None`）を返す。
- `match_status` は `"unique"` のみ適格とし、`interrupted`・`resumed`・`unresolved_change`・未知値・`None` は除外理由（`match_*` / `match_unconfirmed`）を付けて対象外とする。非定期（`prn_not_eligible` 等）、終了日相違（`different_previous_end`）、残薬不明/競合（`residual_unknown` / `residual_conflict`）、夕からの途中変更（`mid_course_change`）、混在RP（`mixed_rp`・`new_or_added_line`）、原本指定・既入力日付（`original_start_specified` / `existing_period_preserved`）、手修正済み（`manual_edited`）、意図した消去（`explicitly_cleared`）、日程不明（`schedule_unknown`）、重複（`duplicate`）、期間可否障害（`period_eligibility_error`）を 1 剤ごとに分離し、旧 `auto` のみを安全にクリアして入力済み日付を消さない。
- 参考日を指定しなければ、候補の剤数が最も多い終了日を使う。最多の日が複数あれば `reference_previous_ended_on` は `null`、`eligible_rps` は空にし、候補には `different_previous_end` を付ける。参考日が決まっても、職員が選ぶまで開始日は空欄のまま。
- 未確定理由の `non_regular_mixed` は、前回側の開始日がない頓服等（または前回処方の混在フラグ）だけで判定する。今回だけの頓服は前回が未確定になった原因にしない。
- `plan_candidates` に一括適用済み（`manual_batch_start`）の日付が入った行を渡した場合、行の参照先（処方 ID・版・終了日）が現在の前回処方と一致すれば `existing_period_preserved` で対象外にし、値を保つ。不一致・欠落・前回処方の取消や改版・期間の不整合（`period_consistent=False`）があるとき、または前回確定・復旧無効化などで対象外になるときは、旧案として空欄に戻す。日付を残す行の `reference_*` は書き換えない。
- 原本の日付（`original_started_on`・`original_ended_on`）は、空の開始日・終了日に写さない。消去の印と日付が同じ行にある入力は `InvalidFields` とする。
- `residual_status` は未指定（`None`）だけを通す。`conflict` は `residual_conflict`、ほかの値は `residual_unknown` とする。
- 入力への副作用は 0 とし、不正型（`origin`・`match_status`・`prescription_id`・`stored_position`・日付・非 `bool` の `period_confirmed`・壊れた `lines`/`eligible_rps`・文字列でない `role`・`bool` を `int` 扱いしない検査）は `InvalidFields` で通知して未登録エラーコード文字列の `ValueError("...")` を送出しない。どの操作も、返り値の最上位は `confirm_periods=False`・`period_confirmed_history=False`・`next_continuation_basis=None` とする。`apply_batch_start`・`edit_rp_start`・`undo_batch_start`・`reconcile_previous_version` は、操作の対象でない行の値を入力のまま返す。`plan_candidates` の行には、定期でない理由を `non_regular_reason` に入れる。返り値の `eligible_rps`・`excluded_rps` を複製するのは `apply_batch_start` だけで、`edit_rp_start`・`undo_batch_start`・`reconcile_previous_version` は入力と共有する。
