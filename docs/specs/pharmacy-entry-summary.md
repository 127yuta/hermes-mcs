# 処方画面の調剤・服用2行要約の純粋算出（#1875 / 36-1）

`mcs/homecare/pharmacy/pharmacy_entry_summary.py` は、処方入力画面の調剤行（薬数）と服用行（剤数）の 2 行要約を DB・現在時刻・タイムゾーンに依存せず、入力無変更・副作用 0 で純粋算出する。

## 公開関数と復旧フラグ
- `summarize_entry(current, *, comparison=None, continuation=None, carryover=None, missing_inputs=None, disabled=False)`: 調剤行（`dispensing`）・服用行（`administration`）・前回のみの薬（`previous_only`）・入力不備と要再確認（`attention`）・逆引き参照（`references`）を返す。
- `disabled=True` 時は入力無変更のまま `status="disabled"` の空要約を返す。不正型入力には `InvalidFields` を使い、未登録エラーコード文字列を `ValueError` で送出しない。

## 調剤行（薬数）・前回のみの薬・注意件数の分離
1. **今回対象薬の排他集計**: 削除行・空行を除いた今回対象薬（`total_drugs`）を分母に `same_count`・`changed_count`・`uncomparable_count` へ排他分類する（`status=="ready"` 時に合計が `total_drugs` と一致）。同一薬の朝別包と粉砕など複数変更が重なっても 1 薬として重複計上しない。
2. **残薬調整・日数差のみの分離**: 残薬調整（`residual_adjustment_count`）は排他包装集計へ加算せず独立した補足件数に分離する。調剤方法が同じで日数差のみ（`days`/`times`）の薬は時点変更・包装変更と混同しない。
3. **前回のみの薬の重複排除と非断定**: `omitted_candidates` と `marks.missing` に同一の前回行（元処方 ID・版・行番号、`stored_position` が両方あれば一致）がある場合は 1 件に重複排除し、別の元行は 2 件保持する。重複時は `uncertain` を優先する。今回分母・必須エラーへ混算せず、「中止」と断定しない（`asserted_discontinued=False`）。
4. **入力不備と要再確認の分離**: 必須エラー（`missing_inputs`）と要再確認（`_needsReconfirm`）は相互に混算せず、今回薬数分母にも含めない。

## 服用行（剤数）・状態明示・逆引き参照・性能
- `#1806`（`pharmacy_regular_continuation.plan_continuation`）と `#1764`（`pharmacy_carryover.read`）の適格判定に基づき、全剤（`total_rps`）を継続できる剤・個別確認/個別指定の剤（剤内で役割が割れた混在 RP は個別確認 1 剤）・臨時剤・未決の剤・継続対象外（頓服・注射・外用）へ排他分類する。
- 継続できる剤は開始日別グループ（`start_date_groups`）にまとめ、開始日が複数年に跨る場合または処方日・基準年と異なる年を含む場合に年跨ぎ表示フラグ（`crosses_year`・各グループの `show_year`）を真にする。
- 未取得（`not_fetched`）・読込中（`loading`）・取得失敗（`failed`）は変更 0 件へ丸めず状態を明示（`same_count`/`changed_count`/`uncomparable_count` は `None`）。新患（`new_patient`）・臨時のみ（`temporary_only`）は `show_comparison=False` で空の比較要約を出さない区分とする。
- `references` は各件数バケットから元行・剤・薬・時点・根拠種別へ逆引きできる参照一覧を保持し、60 薬 30 剤 240 指示規模でも線形に算出する。
