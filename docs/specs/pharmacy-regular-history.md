# 今回の処方日から前回の定期を探す（#1748）

薬局の処方入力で、直近の臨時処方と前回の定期を選び分けるための照会。照会だけでは入力や登録内容を変えず、服用期間も確定しない。
従来の前回Do（`previous=1`）、版を指定した履歴の複製、前回比較、患者の既定値はそれぞれ従来の参照先を使う。

## 候補の照会

`GET /api/hc/pharmacy/prescriptions` に `patient` と `part=previous-regular` を指定する。
次の例では12月25日の処方を入力する。12月15日の臨時処方を先に使い、12月1日の定期処方の2行目も使用済みとする。IDと日付は合成例。

```js
const issued_on = "2026-12-25", used = "32,31:1:2";
const data = await api("hc/pharmacy/prescriptions", {
  patient, part: "previous-regular", issued_on, used
});
```

- `issued_on` は今回の処方日。対象患者の有効な処方のうち、この日より前に発行され、定期と明記された直近の処方を統合後の処方元ごとに1件まで返す。履歴の表示件数に制限されない。今回の処方日が未入力なら `issued_on=""` を明示する。見出しだけを返し、複製できる行と保存用の `revision` は返さない。
- `on` と `through` は服用開始日の候補範囲で両端を含む。`on` の既定は今回の処方日、`through` の既定は `on`。`issued_on` を省いて `on` を指定すると、[従来の定期照合](pharmacy-medication-changes.md)として当日発行分も含む。
- `used` はカンマ区切りで、処方全体なら処方ID、元行なら `prescription_id:version:position` を指定する。行番号は処方ごとに先頭を1とする。臨時処方のIDだけで同じ処方元の定期を除かない。別患者のID、失効した処方版、存在しない行は使えない。

現在のHTTP経路では引数を5個まで指定できる。上の例で `on` と `through` が両方とも既定値と異なる場合、`used` も含めると6個になる。この組み合わせはHTTP経路の対応まで保留し、使用済みの行を省いて照会しない。

`items` の各候補には処方ID、版、処方元、診療科、発行日、剤数と薬数がある。`rows` は選んだ版の全行、`positions` はそのうち複製できる元行番号。
処方内の臨時薬やつなぎ、使用済みの行も除外理由とともに残す。`excluded_count` は除外数、`review_count` は要確認の行数。`skipped` は間にある臨時処方などの行で、定期に混ぜない。

処方ごとの `issues` と、候補を返せなかったときの `unresolved` には理由と、特定できた場合は処方ID・版・発行日が入る。読めない直近の定期を飛ばして古い薬を戻さない。

| 理由 | 確認すること |
| --- | --- |
| `issued_on_required`, `source_after_start` | 今回の処方日が未入力、または前回の発行日が開始案より後 |
| `source_unknown`, `department_changed` | 処方元の対応が不明、または統合前後で診療科が異なる |
| `multiple_papers`, `same_day`, `fill_review` | 定期と同日または今回と同日の別紙、分割調剤やリフィルなど、今回分の根拠 |
| `kind_unknown`, `newer_regular`, `unreadable` | 区分不明の処方、開始案までの新しい定期、読み取れない処方内容 |

薬ごとの `checks` と `references` は従来の時点別照合に従う。途中で元行を指定した変更や休止があれば、期間が過ぎても該当行に `intervening_change` を返す。無関係な臨時薬ではほかの行を保留しない。
使用済みは `already_used`、日数や開始・終了日を除くと同じ内容の行が複数ある場合は `ambiguous_line` とする。

## 選んだ定期からの複製

選んだ `source` と同じ処方ID・版を通常の履歴取得で読み直す。元の行番号を保ち、今回の並び順で `positions` を送る。新規の手入力行は `null` とする。
次の例で `draft` は今回の明細と調製群・混合・追加指示を含む。元行の時点コードがあるときは[従来の複製手順](pharmacy-medication-changes.md)で `copy_row_ids` も送る。

```js
const body = {
  values: {...draft, issued_on, prescription_kind: "regular", copied_from: source.prescription_id,
    regular_copy: {issued_on, on: data.on, through: data.through, used,
                   revision: source.revision, positions}},
  expected_previous_key: source.source_key,
  expected_source_version: source.version
};
```

`prescription.preview` と `prescription.create` の両方で今回の処方日、処方元と科、版、使用済みの行、候補と元行の対応を再検査する。
複製できる元行は全件を1回ずつ指定する。処方日・版・候補などを変更したら再照会する。保存時の `expected_digest`、`request_key`、患者と閲覧範囲、権限、重複時の確認手順は従来どおり。
登録結果の `copied_from` と `copy_origin.source_version` が選んだ版を示し、`copy_origin.kind` は既存の `previous_do` になる。版指定の履歴複製は `history` のまま残す。

## 薬ごとの引継ぎ元

登録済みの今回分は同じ照会に `patient`、`part=previous-regular`、`current`（処方ID）、`current_version` を送る。今回の処方日と処方元は当該版から読み、同日分の検査ではその処方自身を除く。
`matches` は今回の各行の `position`、前回の参照 `source`、引き継げない理由 `reasons` を返す。`source` は処方ID `prescription_id`、処方版 `version`、表示順 `position` と保存行番号 `stored_position` を持つ。[入退院などの照合](pharmacy-care-transitions.md)には保存行番号を渡す。

製品コードと体系、薬名・規格、剤形、用法、時点、用量、単位、各回の内訳、投与経路などが前後で一意に一致する行だけを対応させる。日数、開始日、終了日、Rp番号や表示順は対応の根拠にしない。
対応が一意でなければ `source` は `null` になる。指定した複製元が最新定期と異なる場合は `other_copy_origin`、作成時に写した行と対応しない場合は `unlinked_copy_row` を返す。訂正後も手入力行に過去の元行を自動で割り当てない。

編集中のQR・手入力を照合するサーバー内の呼び出し口は `pharmacy_medication_review.regular_references(db, patient, draft)`。閲覧範囲を検査した処方プレビューと同じ読取り内で、検証済みの `draft` を渡す。複製なら検査済みの `copied_from` も渡す。画面とプレビュー応答への接続は後続作業とする。
