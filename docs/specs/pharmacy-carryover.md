# 前回の定期処方を今回の入力と照合する

## 薬局で確認すること

包装、服用期間、今回量を別々に確認する。例えば28日分のうち、手元にある7日分を使って21日分を交付しても、今回の28日分からさらに7日分を引かない。内訳を照合できるまで開始日は保留する。通常の包装を変える指示がなければ、包装の候補は残る。

夕の包のうち一薬だけを1月4日から中止する場合、1月3日までと4日以降を分ける。4日以降はその夕の包と、同じ時点で混合する薬を一緒に確認する。独立した朝の包や別の薬はそのまま扱える。12月31日までと指定した別包を、翌月まで延長しない。

今回の原本、手入力、明示的に解除した項目を優先する。前回と内容が食い違った場合は、両方の内容と適用期間を照合する。前回Doで明示して写した量も今回の入力として扱う。処方量、承認、加工の確認、服用や交付の実績は自動で引き継がない。「履歴未確認」の場合は原本と指示を確認し、手入力と既存の日付計算を使う。確認できなかった履歴を「変更なし」とは扱わない。

## 呼び出し側の契約

[pharmacy_carryover.read](../../mcs/homecare/pharmacy/pharmacy_carryover.py) はサーバー内の読取専用関数。入力の保存、仮登録、残薬の充当、期間確定は行わない。既存の `pharmacy_prescriptions._same_periods` が維持する期間確定は、別の処方への転記許可には使わない。

```python
with read_snapshot(db):
    draft = pharmacy_prescriptions.draft(db, values, **checked)
    references = pharmacy_medication_review.preview_references(db, draft, {})
    result = pharmacy_carryover.read(db, draft, references, ctx, row_keys=keys,
                                     protected=protected, revision=revision)
```

- 呼び出し側が患者の閲覧権限を確認し、同じ読取範囲で検証済みの今回処方と #1748 の照合結果を作る。保存済みの場合は現行版の `prescription` と `regular_references` を使う。指示の状態を含めて読み、画面から受け取った照合結果や過去の結果を渡さない。`ctx.allowed` と `ctx.care_events` は移行履歴の読取と同じ権限を保つ。
- `row_keys` は今回の正規化済み行順に並べた一意の文字列または正の整数。並べ替えてもキーを保つ。前回の表示順 `source.position`、保存時の行番号 `source.stored_position`、紙の原行 `quantity.original.origin_position` は別々に扱う。残薬の `candidate_lines` は前回の表示順、移行履歴は保存時の行番号から引く。対応を確定できない行の `source` は空にし、同名や今回の行順では補わない。
- `protected` は今回の行キーごとに `packing`、`period`、`quantity` の入力元を渡す。値は `original`、`manual`、`cleared`、`previous_do`、`history` のいずれか。包装は `{"evening": "cleared"}` のように時点別にも指定できる。明示的な解除と未入力は正規化後に区別できないため、解除の記録を省かない。
- 初回は `revision` を省き、候補を使う直前に再照合する。期間、明示入力、元版、照合対象の残薬・照会・移行・途中指示などが変わると、以前の `revision` では `Conflict("version_conflict")` になる。変更前の候補を破棄して読み直す。関係のない訪問を含む残薬一覧全体の更新番号は判定に使わない。

## 判定結果の扱い

`rows` の各行は `row_key` と今回の `position` を持つ。前回の処方ID、版、行は `source`、途中の根拠と対象は `evidence`、照合できなかった参照は `unresolved` に残す。

| 項目 | 使える範囲 |
| --- | --- |
| `packing[]` | `timing` ごとの開始日から終了日まで。両端を含む。`eligible` が真の区間だけ `previous` を候補にできる。`current`、前回と今回の指示番号、同じ包や混合の `members`、保留理由 `reasons` を併記する。 |
| `period` | 前回の確定期間と今回の入力日を分けて返す。連日の定期処方で日付を共有する剤の全行が適格な場合だけ、確定終了翌日を `next_start` に返す。保留時は空にする。 |
| `quantity` | 今回の入力値と、紙で対応を確認できた原行の量を分ける。`eligible` は常に偽。前回の量や残数から今回量を作らない。 |
| `history` | 読み取った根拠ごとに `present` は対象あり、`none` は該当なし、`unknown` は情報不足、`failed` は取得失敗を表す。後二者は `history_unchecked` として自動入力を保留する。 |

[根拠の照合](../../mcs/homecare/pharmacy/pharmacy_carryover_evidence.py) は発効時点と記録時点を分ける。前回より前から有効な指示、空白期間、今回の終端までの予約変更を対象にする。訂正と撤回を反映し、同じ時点の競合を記録順だけで決めない。残薬の使用と交付を照合済みでも、その使用を別の行に割り当てない。

[合成試験](../../tests/homecare/test_pharmacy_carryover.py) は L01 の固定8通りと、残薬・途中変更・臨時の有無を組み合わせた別の8通りを区別する。利用を取りやめる場合は呼び出し側で自動候補の反映だけを外す。手入力、原本、既存の日付計算、変更理由、保存データは維持する。
