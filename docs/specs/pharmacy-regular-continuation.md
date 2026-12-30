# 定期内服の前回確定終了日の翌日と剤単位集約（#1806・#1807 / #1749-1）

`mcs/homecare/pharmacy/pharmacy_regular_continuation.py` は、対応する前回行・今回行の定期内服継続判定と剤単位集約を DB・現在時刻・タイムゾーンに依存しない純粋計算で返し（`#1806`）、`read` で一時点の DB を読んで `#1748`・`#1764` の結果につなぐ（`#1807`）。[前回Doの開始日案](pharmacy-regular-start-plan.md)には、同じ照合結果を `planner=plan_regular_starts` に渡す。

## 公開関数と判定区分

- `evaluate_line(current, entry)`: 1 行分の継続区分（`auto_initial`／`reference_only`／`excluded`）、自動初期値（`auto_started_on`/`auto_ended_on`）、参考候補（`reference_started_on`/`reference_ended_on`）、根拠（`basis`）、理由（`reasons`）を返す。
- `plan_continuation(current, entries)`: 処方内の全行を `position` 順に評価し、同一 `rp_no`（正の整数）内の全行が同一の `auto_initial` 期間で一致する場合だけ `aggregated=True` の剤候補にまとめる（`rp_no=None` は単独評価で `aggregated=False`）。

## 適格条件と暦日計算

1. **通常内服の明示一致**: 前回・今回とも `prescription_kind == "regular"`、行区分 `line_kind == "regular"`、剤形 `form == "1"`、読取可能かつ補足形式が妥当な `direction`、連日（`interval_days` は未指定または `1`、漸減・隔日・用法の続き［補足種別 `5`］・`special_schedule`・`schedule_flags`・`schedule_instructions` なし）、継続可能 `role`（今回行は未指定または `"continue"`。前回行は `"new"`・`"added"` も可。前回行の削除と `"temporary"`・`"bridge"` は `excluded`、それ以外の値や不正型は前回・今回とも `reference_only`）、一意対応（`match_status == "unique"`）、今回日数 `1..999` の整数を要求する。区分未入力や薬名から定期と推定せず、不正型入力は自動初期値にしない。
2. **確定期間と暦日加算**: 前回処方に正の整数 `version`・有効な `period_confirmed_by`/`period_confirmed_at` があり、現在版と整合し、実際に記録された `started_on <= ended_on` を持つ場合だけ、暦日（`datetime.date` と `timedelta`）で `今回開始 = 前回終了 + 1日`、`今回終了 = 今回開始 + 今回日数 - 1日` を算出する。
3. **明示終了と交付内訳**: 前回の明示終了日が `started_on + days - 1` と異なる場合は書き直さず `explicit_end_mismatch` で `reference_only` とする。交付内訳（`dispensed_days`/`on_hand_days`）がある場合は `coverage_confirmed is True` かつ `dispensed_days + on_hand_days == days` のときだけ前回確定終了日の翌日を返し、残数を二重加減算しない。照会後に有効処方日数が更新済みならその有効日数と確定期間を使う。内訳・適用期間が未確認・曖昧なら `ambiguous_dispense_breakdown` で `reference_only` とする。
4. **代用禁止**: 薬剤交付日・調剤日・受取日・訪問日・薬切れ見込み・セット済み最終日・`pharmacy_expected.py` の予測終端・`pharmacy_supply.py` の `next`/`runout`・残薬観察を代用しない。代用由来（`date_source`/`start_source`/`end_source` が `recorded` 以外）または期間欠損時は自動日付も参考日付も生成しない。

## 処方日・既入力・混在剤・独立性

- 今回 `issued_on` 未入力時は `provisional=True` の `reference_only`（仮表示）とする。前回終了翌日より `issued_on` が遅い場合は `issued_on_after_next_day` と空白日数（`○日空く`）を返し、自動で過去に遡らない。
- 既入力の `started_on`・`ended_on`・個別変更・削除は保持する。既入力 `started_on` と候補の差は `○日重なる`／`○日空く`／`一致` で返し、服用や休薬と断定しない。今回日数を変えても開始候補は変えない。
- 開始時点が部分日で特定不能（`partial_start_uncertain`）、分割・リフィルで今回分不明（`split_refill_unknown`、前回行を含む）、読取不能（`unreadable_direction`、`direction` 欠損・壊れた補足を含む）、`#1764` 由来の途中変更・残薬競合・退院後旧包残存（`assessment`）は該当剤だけ `reference_only` に保留し、独立した通常剤は進める。
- 同一剤内で開始日が割れる（`rp_start_split`）または対象外・参考行が混在する（`rp_mixed_eligibility`）場合は、剤を無断分割せず、その剤内の自動初期値をすべて `reference_only` へ落として行別に理由を返す。入力の順序・タイムゾーンによらず結果は決定的で、入力オブジェクトは変更しない。

紙の原文に隔日、休薬、漸減、交互などの指示があり、対象の薬に転記されていない場合は、その薬だけを参考にとどめる（`paper_schedule_untranscribed`）。原文から日程を作らない。未転記の行と日付を共有する剤は一括で自動入力しない。

## 実DBの照合（`read`）

`read(db, current, ctx, *, revision=None, disabled=False, planner=plan_continuation)` は、今回の入力（未登録の下書き）または登録済みの版を受け取り、同じ読取りの中で次を行う。何も保存しないため、原処方・見込み・残薬・手元の薬・予定・調剤作業は変わらない。

1. 閲覧範囲を確かめ、`#1748` の元行照合（`regular_references`）と `#1764` の引継ぎ判定（`pharmacy_carryover.read`）を読む。
2. `#1764` の期間の保留理由を、行ごとの `assessment` として純粋計算へ渡す。用量変更、日程の変化、当日途中の置換、臨時つなぎ、退院後の旧包、残薬の使用と調整、未反映の照会は、関係する行だけを保留する。
3. 前回行に開始日・終了日の記載がなければ、確定した服用期間が時点をまたいで一組のときだけその日付を使う。
4. 追加指示が曜日・隔日・漸減などの連日でない指定として確定していれば、対象の行を `excluded` にする（`#1736`）。
5. 同じ処方元・診療科の前回の定期に同じ薬があるのに一意に対応しない行は `reference_only`（`match_unresolved_change`）、同じ薬が見つからない行は `excluded`（`no_previous_match`）とする。履歴を読めないときは「ない」とせず `reference_only` にする。

残薬の補正で保留するのは、取り消されていない薬切れ日（`runout`）の補正が、前回の処方元・期間の継続案と食い違う行だけである。取り消した補正、別の処方元の補正、次回予定日（`next`）だけの補正は、日付を保留しない。

### 戻り値と `#1782` からの再検査

- 行ごとの `packing` は `#1764` の結果のまま返す。開始日の保留は包装の可否を変えない。
- 行ごとの `extension` は、今回の期間（`starts_on`・`ends_on`）、今回行に記載された固定終了日（`fixed_end`）、その期間に重なる中止・保留などの根拠（`findings`）を持つ。`findings` の `timing` は部分日の時点を示し、当日の全時点には広げない。
- `extension` の期間には、今回行に記載された開始日と終了日を使う。未入力の日付は参考候補を使う。開始日だけを変えた場合は、終了日を開始日と日数から求める。これは `#1764` の照合と同じ区間である。
- `#1782` は、日数や開始日を変えた下書きで `read` を呼び直すと、延びた期間を同じ規則で再検査できる。候補日を返しても確定にはせず、戻り値の `approval`・`actual` は常に `false` である。
- `revision` は入力と根拠から作る。以前の値を渡して内容が変わっていれば `version_conflict` になる。

### 復旧

`disabled=True` を渡すと DB を読まず、行も剤も持たない結果（`disabled: true`）を返す。画面側は継続案を出さず、既存の日付入力と、日数からの終了日計算をそのまま使う。処方全体の最も遅い終了日を自動で反映する経路は持たない。
