# 処方画面の調剤・服用2行要約の純粋算出（#1875 / 36-1）

`mcs/homecare/pharmacy/pharmacy_entry_summary.py` は、処方入力画面の調剤行（薬数）と服用行（剤数）の 2 行要約を DB・現在時刻・タイムゾーンに依存せず、入力無変更・副作用 0 で純粋算出する。

## 公開関数と復旧フラグ
- `summarize_entry(current, *, comparison=None, continuation=None, carryover=None, missing_inputs=None, disabled=False)`: 調剤行（`dispensing`）・服用行（`administration`）・前回のみの薬（`previous_only`）・入力不備と要再確認（`attention`）・逆引き参照（`references`）を返す。
- `disabled=True` 時は入力無変更のまま `status="disabled"` の空要約を返す。不正型入力（`role`/`line_kind`/指示 `kind`/`marks.lines[].position` がリスト、`instructions`/`marks.lines`/`omitted_candidates` が非配列等）はすべて `InvalidFields` で拒否し、未登録エラーコード文字列を `ValueError` で送出しない。

## 行の番号
入力ごとに行番号の意味が違う。要約は行を除かず、今回の全行 `current.lines`（空行を含む）を配列順に 1 から数える。

| 入力 | 番号の意味 |
|---|---|
| 比較の `marks.lines[].position`・`groups`/`mixes` の `positions`・`instruction_comparison` の `current_positions`・`line_pairs` の今回側 | 今回の行の配列順 |
| 比較の `previous_position`・`marks.missing`・`previous_positions`・`line_pairs` の前回側 | 前回の行の配列順（今回の行とは照合しない） |
| 引継ぎ `rows[].position` | 今回の行の配列順（`source.position` は前回の配列順、`stored_position` は保存位置） |
| 指示の `positions`・`targets`、`prep_groups`、`missing_inputs` の行番号 | 今回の行の配列順（`rp`/`group`/`mix` は各番号） |
| 継続計画 `lines[].position`・`rp_groups[].positions` | 今回の行の保存位置 `lines[].position`（欠番があり得る。無ければ配列順） |

- 参照の `position`・`positions` と `start_date_groups.positions` は保存位置を出す。
- 空行は番号を占めるが、`total_drugs`・剤の集計・参照からは外す。
- 比較または引継ぎが今回の行に無い番号を指す場合（今回側の印や引継ぎ行に `position` が無い場合を含む）は、全薬を比較不能、全剤を未決にする。
- 継続計画の番号の集合が今回の全行の保存位置と一致しない場合は、全剤を未決にする。呼び出し側は空行も計画へ渡す。薬と同じ剤番号の空行があると、計画はその剤を自動継続にしない。

## 調剤行（薬数）・前回のみの薬・注意件数の分離
1. **今回対象薬の4区分排他集計**: 空行を除いた今回対象薬（`total_drugs`）を分母に、優先順「比較不能（`uncomparable_count`）＞今回のみの新規（`new_only_count`）＞方法変更（`changed_count`）＞前回と同じ（`same_count`）」で排他分類する（`status=="ready"` 時に4区分の合計が `total_drugs` と一致）。`added` 行は比較不能へ合算せず `new_only`（`references["new_only"]`）へ分離し、同一薬の複数変更は 1 薬として重複計上しない。
2. **比較相手なし・引継ぎ単独の厳密判定**: `previous` がない処方や `select_comparison` の `first`（`new_patient`）・`unlinked`/`no_same_source`・未知状態（`no_comparison`）は `show_comparison=False`（件数 `None`）とし、絶対に `same` に数えない。`comparison=None` で引継ぎ（`#1764`）のみ渡された場合、`history.source` が `present` 以外・対象行、元行、時点別の包装根拠のいずれかがない・`packing_unspecified`/`current_packing` 以外の理由（`processing_review`/`mix_unknown`/`packing_conflict` など）がある薬は比較不能とする。比較結果がある場合も、照合できない理由（`processing_review`/`mix_unknown`/`packing_conflict` など）は比較不能にするが、`packing_unspecified` だけでは上書きしない。引継ぎ単独で `current_packing`（今回側の指定）がある薬は、今回の包装が空でも前回と比べ、違えば方法変更とする。行の印の `state` が未知の値の薬、同じ行に印が2つある薬と、`comparison_state` が `ok` でも `marks.lines` がない場合は比較不能とする。比較の状態を示す項目に `failed` があれば取得失敗を優先する。
3. **残薬調整・日数差のみの分離**: 残薬調整（`residual_adjustment_count`）は排他集計へ加算せず独立した補足件数に分離する。調剤方法が同じで日数・回数・総量差のみ（`days`/`times`/`total`）の薬は方法変更と混同しない。用量・用法・薬品名だけが変わった薬も、調剤方法としては「前回と同じ」に数える。指示比較の `schedule`・`injection`・`continuous_infusion`・`narcotic_pca` の差は調剤方法に含めない。
4. **前回のみの薬の重複排除と非断定**: `omitted_candidates` と `marks.missing` の同一前回行（元処方 ID・版・行番号が一致）は 1 件に重複排除し、重複時は `uncertain` を優先する。今回分母・必須エラーへ混算せず、「中止」と断定しない（`asserted_discontinued=False`）。
5. **入力不備と要再確認の分離**: 必須エラー（`missing_inputs`）と要再確認（`_needsReconfirm`）は相互に混算しない。指示は `positions`/`position`/`rp_no` に加え `targets: [{scope, number}]`（`line`/`rp`/`prescription`/`group`/`mix`）から対象行・剤・薬名を逆引きし、`marks.groups` の `fields` 内の時点情報も参照 `timings` に反映する。

## 服用行（剤数）・状態明示・逆引き参照・性能
- `#1806`（`pharmacy_regular_continuation.plan_continuation`）と `#1764`（`pharmacy_carryover.read`）の適格判定に基づき、全剤（`total_rps`）を継続できる剤・個別確認/個別指定の剤（混在 RP は個別確認 1 剤）・臨時剤・未決の剤・継続対象外へ排他分類する。`continuation` 単独入力時（`comparison` 未指定）も計画の判定結果をそのまま使う。比較が待機・読込中と明示された場合や、判定対象の行が 1 件もない未取得の場合は継続扱いにせず、`administration.status` に状態を返す。計画の剤の `positions` が今回の剤の薬の行と一致しない場合（空行は数えない）は未決とする。`decision` のない剤は `InvalidFields` で拒否する。
- 継続できる剤は開始日別グループ（`start_date_groups`）にまとめ、開始日が複数年に跨る場合または処方日と異なる年を含む場合に年跨ぎ表示フラグ（`crosses_year`・各グループの `show_year`）を真にする。
- 未取得（`not_fetched`）・読込中（`loading`）・取得失敗（`failed`）は変更 0 件へ丸めず状態を明示し、新患（`new_patient`）・比較なし（`no_comparison`）・臨時のみ（`temporary_only`）は `show_comparison=False` で空の比較要約を出さない。60 薬 30 剤 240 指示規模でも線形に算出する。
