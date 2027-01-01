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
| 薬ごとの変更 `medication_changes[].position` | 今回の行の配列順。剤番号は該当する今回行から取る。中止・休止で前回行しか分からない場合は、今回の薬に結び付けない。 |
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
4. **前回のみの薬の重複排除と非断定**: `omitted_candidates` と `marks.missing` の同一前回行（元処方 ID・版・行番号が一致）は 1 件に重複排除し、重複時は `uncertain` を優先する。今回分母・必須エラーへ混算せず、「中止」と断定しない（`asserted_discontinued=False`）。薬名がないときは、元の処方と版が一致する前回の明細から、比較時の行順で薬名を取る。元の行が分からない場合は、従来どおり比較の説明文を使う。
5. **入力不備と要再確認の分離**: 必須エラー（`missing_inputs`）と要再確認（`_needsReconfirm`）は相互に混算しない。指示は `positions`/`position`/`rp_no` に加え `targets: [{scope, number}]`（`line`/`rp`/`prescription`/`group`/`mix`）から対象行・剤・薬名を逆引きし、`marks.groups` の `fields` 内の時点情報も参照 `timings` に反映する。

## 服用行（剤数）・状態明示・逆引き参照・性能
- `#1806`（`pharmacy_regular_continuation.plan_continuation`）と `#1764`（`pharmacy_carryover.read`）の適格判定に基づき、全剤（`total_rps`）を継続できる剤・個別確認/個別指定の剤（混在 RP は個別確認 1 剤）・臨時剤・未決の剤・継続対象外へ排他分類する。`continuation` 単独入力時（`comparison` 未指定）も計画の判定結果をそのまま使う。比較が待機・読込中と明示された場合や、判定対象の行が 1 件もない未取得の場合は継続扱いにせず、`administration.status` に状態を返す。計画の剤の `positions` が今回の剤の薬の行と一致しない場合（空行は数えない）は未決とする。`decision` のない剤は `InvalidFields` で拒否する。
- 継続できる剤は開始日別グループ（`start_date_groups`）にまとめ、開始日が複数年に跨る場合または処方日と異なる年を含む場合に年跨ぎ表示フラグ（`crosses_year`・各グループの `show_year`）を真にする。
- 未取得（`not_fetched`）・読込中（`loading`）・取得失敗（`failed`）は変更 0 件へ丸めず状態を明示し、新患（`new_patient`）・比較なし（`no_comparison`）・臨時のみ（`temporary_only`）は `show_comparison=False` で空の比較要約を出さない。60 薬 30 剤 240 指示規模でも線形に算出する。


## 単独の調製印と、調製情報を読み取れない場合（#1875の回帰）

`pharmacy_copy.course_details(..., include_line_pairs=True)` の読取結果は、同じ患者の、比較元と今回の版の対応づけに基づいて
必要な場合だけ `standalone_preparation_comparison` を追加する。既存の `marks` と `differences` は変えず、
処方登録の確認digest、既存の表示・保存・API応答も変えない。

- `items` は `kind=one_pack/mixing`、`status=different/uncomparable`、元版と今回版の配列順
  `previous_positions/current_positions` を持つ。変更が確認できた場合だけ `before/after` に印の有無を返す。
  旧来の独立した印は調製群・混合の新設とみなさない。調製群・混合由来の印を二重に数えない。
  行の対応を証明できない場合は、画面用の薬名・行の仮対応で元行リンクを補わず比較不能とする。
- `unavailable_collections` は読み取りができない、取得されていない、または欠けている `prep_groups/mixes` を示す。
  取得済み空配列とは区別する。明示的な null も未取得であり、解除の印を作らない。片側の群が未取得なら、その群の解除を推定せず既知の別の調製差分を保持する。
- `summarize_entry` は該当行を比較不能・方法変更の既存の排他区分に数える。比較不能と別の既知の差が同居するときは
  比較不能を優先しつつ、逆引きの根拠を残す。単独印のあり・なしを実際の調剤・服薬実施と解釈しない。

## 処方の確認で要約を取得する（#1876）

`prescription.preview` で `values` と同じ階層に `entry_summary: true` を付けると、応答の `entry_summary` に上記の集計が入る。指定しなければ従来の応答を返す。指定する場合は真偽値の `true` だけを受け付ける。要約の取得で台帳に書き込むことはなく、登録の確認値も変わらない。

同じ要約を求めたときは、応答の次の項目で「混合」などの印と追加指示を区別する。同じ薬に両方の変更があっても、調剤方法を変更した薬は1件と数える。

| 確認する内容 | 見る項目 |
| --- | --- |
| 行ごとの一包化・混合の印 | `standalone_preparation_comparison.items` の `before` と `after`。比較できない行では印の有無を補わない。差も未取得もなければこの項目を省く |
| 追加指示 | `instruction_comparison.items` の `previous_number` と `current_number`。各処方の追加指示の先頭を1とし、片側にしかないときは反対側を `null` とする |
| 包外の解除 | `marks.lines[].fields` で `key` が `pack_exclusion` の変更前後の値。`line_pairs` で対応を確認できる前回と今回の行を使う |

| 確認すること | 根拠 |
| --- | --- |
| 調剤方法が変わった薬 | 同じ下書きで比較した薬・調製群・単独の印・追加指示。移動先は `references.dispensing_changed` の今回の行番号と `basis_kinds` |
| 開始日を引き継げる剤 | 日付が空の行では、同じ前回処方と版に結び付いた `regular_starts.carryover` の案。日付が入った行では、`period_review` と同じ照合を通った自動採用日 |
| 個別に指定した剤 | 手で入れた日付、明示して消した日付など。前回の終了日の翌日と一致しても自動採用には数えない |

同じ電子お薬手帳QRから処方と調剤資料を登録するときは、[薬の対応や同日の処方の登録方法を選ぶ前](pharmacy-read-carryover-registration.md)にも台帳を参照し、自動採用日を照合する。前回処方の訂正などで根拠を確かめられない日付は未決とし、手入力の件数には含めない。利用者が消した日付は、選択の前後とも個別指定に数える。

参考日しかないときは、開始日を自動で引き継げるとは判断しない。新患や臨時処方で比較欄を出すかどうかは `dispensing.show_comparison` を使う。要約の `position` は入力行に指定された保存位置を使い、指定がなければ先頭を1とした入力順を使う。画面は各行の保存位置から入力順を調べる。欠番や重複があり行を特定できないときは、その番号だけで別の薬に移らない。

### 変更に関係する旧包のセット記録（#1774）

追加指示の変更では、比較で対応が確かめられた今回の指示番号（`current_number`）から、適用開始日と終了日を `grouped_changes.groups[].effective_period` に移す。同じ薬の同じ時点に指示が複数あっても、指示ごとに照合する。12月7日までの夕の包は、12月7日からの夕の変更には該当し、12月10日からの変更には該当しない。片方の処方にしか指示がないときは比較不能とし、その指示に旧包を結び付けない。

薬剤師が同じ比較で記録を見るときは、`entry_summary: true` と `packet_references: true` を一緒に指定する。本人の職員セッションと薬剤師の資格を確認できない場合、応答に `entry_summary.packet_references` は含めない。

前回の処方と版が調剤を始めた時点の内容と一致し、指図を取り消していないことを確認する。今回の薬との対応が一意なら、前回の表示順から保存した行番号を引き、指示の版と服用時点まで照合する。薬の選択だけでは同じ包に入っていたとは判断しない。現物を直接確認して記録した包の内訳に対象薬がある場合だけ、次の情報を返す。

| 項目 | 意味 |
| --- | --- |
| `reference_ids` | 同じ応答の `change_references` にある変更の識別子。前回の時点が分かるときはその時点を照合する |
| `timing`、`starts_on`、`ends_on` | 包の服用時点と記録上の対象期間。変更の適用期間と、初回と最終の時点を含めて重なりを確かめる |
| `observation_id`、`observation_version` | 取消や訂正で古くなっていない現物記録の番号と版 |

同じ記録に複数の変更が関係しても、記録は1件として返す。変更が12月3日の夕から翌朝までなら、同じ期間の記録でも昼の包は含めない。今回の処方に対応する薬がない場合や、該当する記録を確認できない場合は空の配列を返す。記録だけで残っている包の数や、回収・再セットの有無は判断しない。

薬剤師が職員セッションで変更理由から対象薬に移ると、広い画面では右の比較欄に「旧包のセット」を表示する。狭い画面では薬名の下の「変更の内訳」を開くと読める。「変更の期間」は指示が適用される期間、「旧包のセット」の日付は現物記録の対象期間を示す。

朝と夕にまたがる変更では、移動先の時点ごとに旧包を照合する。たとえば夕の記録しかないとき、朝の欄には夕の記録を載せない。服用時点が変わった場合、変更前と変更後が一対一で対応するときだけ、変更前の時点を使う。

| 照合結果 | 表示 |
| --- | --- |
| その薬と変更に対応する記録がある | 服用時点、記録の対象期間、現物記録の番号と版。同じ記録は一度だけ表示する |
| 記録を照会できたが、対応する記録を特定できない | 「未確認」 |
| 前回の薬への参照がない、記録の応答がない、または閲覧権限がない | 旧包の欄を出さない |

閲覧権限を失ったら、表示中の記録と読み上げ用の説明を取り消す。移動や表示の切り替えで追加の照会は行わない。確認の件数、登録条件、処方の内容は変えない。

### 処方内容での表示と移動

処方内容の先頭に、調剤方法の薬数と服用開始日の剤数を別の行で表示する。服用日は、継続できる全対象行に開始日が入っていれば「前回の続き」、まだ入っていなければ「継続候補」とする。手入力の開始日は日付が一致しても継続扱いにしない。

- 変更がある薬の件数から、今回の行番号、剤番号、薬名が一致する入力欄へ移る。根拠は広い画面では右の比較欄、狭い画面では薬名の下に出す。「元の位置へ」で、同じ版の入力欄と選択範囲、または元の表示と絞り込みを復元する。
- 再照合中で件数のボタンがなく、まだ入力欄を選んでいないときは「処方順」に戻る。再照合で比較元の処方や資料の版が変わった場合は、変更件数が同じでも「差分・確認」で知らせる。
- 要約の有無で必要な入力や確認手順を変えない。要約が無効なときや応答に含まれないときは、要約とその移動ボタンを外し、通常の比較と剤の見出しを残す。
- 開始日だけを戻すときは「開始日の自動分を外す」を使う。調剤方法と手入力の日付は変えない。
- 「前回分の確認」は前回の版と行番号を表示する。今回にない薬と対応が未確定の薬は今回の分母に加えず、中止とも断定しない。
- 前回Doで確定済みの包装指示を写したときは、再確認する欄に前回の対象と時点、指定があれば期間を表示する。前回の表示は参考に限り、今回の状態選択や対象の検査を省かない。
