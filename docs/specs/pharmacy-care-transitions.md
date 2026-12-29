# 入退院・外泊・転院・施設移動と服用期間の照合（#1763）

前回の定期処方から今回の終了案までに、確認が必要な薬と服用時点を調べる。照合は読み取り専用。服用期間、残数、入退院記録、訪問予定を変更しない。画面操作と期間案への反映はこの読取りの対象外とする。

## 確認の手順

1. 入院中に持参薬を使ったか、退院指示で何が変わったかを「退院時照合」で確かめる。持参量から使用量を推測しない。入院日数を前回の終了日に足さない。
2. 自宅や施設の旧包は「訪問先の現物記録」で、対象の薬、日付、服用時点、確認者を照らし合わせる。空の包や訪問の空白から服用や休薬を断定しない。
3. 転院前後の処方元と版を確かめる。同じ薬のコードや規格でも、退院指示との対応を人が確認するまで前回の定期薬を再開しない。外泊・短期入所・訪問の休止・入退居だけでは服用を止めない。

たとえば前回の終了日が1月14日、入院が8日、退院予定が12日、実際の退院が15日なら、15日を旧処方の再開日にしない。退院時に変更した薬、中止した薬、内容が同じ薬はそれぞれの指示を確認する。新しい処方に16日朝からと明記されていても、前回の薬や旧包にその日付を写さない。

## 呼び出し方

既存の `GET /api/hc/pharmacy/discharge` に `part=care-transitions` を指定する。通常の退院時照合や履歴照会とは分けて呼ぶ。

| 引数 | 意味 |
| --- | --- |
| `patient`, `prescription`, `version` | 閲覧できる患者のID、前回の処方ID、その版。いずれも必須 |
| `through` | 今回の終了案（`YYYY-MM-DD`）。空欄・省略なら終了案が不明として保留 |
| `position` | 前回処方に保存された薬の行番号。省略時は全行を照合。表示順から振り直さない |
| `current`, `current_version` | 今回の処方が登録済みなら、そのIDと版を対で指定 |
| `revision` | 前の照合結果を再確認するときに、同じ引数に加えて返す値 |

サーバー内からは `homecare_api.read(db, "pharmacy/discharge", params, registry=registry, allowed=allowed, care_events=care_events)` を使う。起動時の閲覧範囲と投稿の読取り権限を引き継ぐ。結果には病院名、自由記述、投稿、訪問先の名称を含めない。

## 結果の読み方

上位の `prescription_id` と `version` が前回処方を示す。`items` の各項目は次のように扱う。

- `hold=true` は該当範囲の期間案を保留する指示。`false` は参考情報。どちらも服薬の中断や再開を指示しない。項目がないことも、服用の確認や自動適用の許可を意味しない。
- `positions` は前回処方の行番号。`scope=linked` なら保存された参照で対象を特定できた。`unknown` の場合は影響を否定できない候補の範囲を示す。全薬に変更があったと解釈しない。
- `starts_on` と `ends_on` は記録上の両端を含む。終了未定は `open_end`、同日なら `same_day` で区別する。`timing` が空なら特定の服用時点には絞れない。処方日、訪問日、資料の受領日で不明な日付を補わない。
- `destination` と `reference` は元の確認先とそのID・版。`discharge` は退院時照合、`home-observations` は現物記録、`prescriptions` は処方。入院や施設移動は不在記録や入退居記録のID・版を添える。

| 主な `reasons` | 確認すること |
| --- | --- |
| `hospital`, `readmitted`, `check_inpatient_use`, `use_unknown` | 入院中・再入院後の持参薬の使用とその根拠 |
| `planned_only`, `plan_replaced`, `plan_cancelled`, `discharge_date_unknown` | 退院予定、変更前の予定、取消し、日付不明を区別。旧予定と取消しは参考情報 |
| `discharged`, `check_restart`, `instruction_difference`, `check_remaining` | 実際の退院日、退院時の指示、以前の薬との違い、残数 |
| `reconciliation_pending`, `evidence_changed`, `target_unknown`, `timing_mismatch` | 照合の未完了、根拠の変更、未特定の対象、処方と現物の服用時点の食い違い |
| `pack_set`, `pack_empty`, `pack_unclear`, `not_witnessed`, `pack_time_unknown` | 包の状態、現認の有無、対象日・服用時点。前回期間の中に置いた包がその後も残ったとは限らない |
| `previous_period_unknown`, `previous_start_unknown`, `previous_end_unknown`, `proposed_end_unknown`, `schedule_unconfirmed` | 前回の確認状況、開始・終了の不明、今回の終了案、時点別の未確認指示 |
| `other_source`, `source_unknown` | 処方元が異なる、または照合できない |

## 対象と版の扱い

不在記録には薬の行や退院時照合への直接の参照がない。入院の最終日と実退院日が一致し、該当する退院記録が1件で、対象をすべて特定できる場合だけ、入院中の確認範囲をその対象に絞る。予定日や近い日付から入院の終了を決めない。再入院には前回の対象外の判断を引き継がない。

退院時の指示は自由記述を含む。文面から中止・再開や用量を判定しない。確認済みの明細が今回の処方の版と行を参照し、退院翌日以降の開始日を今回の確認済みの期間から取得できる場合だけ、その日付と服用時点を `reference.current_starts` に添える。これは今回の処方の根拠で、前回処方との対応は未確定のまま残す。

処方の版が変わった場合、または `revision` を付けた再照合で対象や根拠が変わった場合は `version_conflict` になる。呼出側は入力値を保持したまま古い候補を退け、患者と権限を確認して読み直す。閲覧範囲を外れた場合は以前の結果も使わない。
