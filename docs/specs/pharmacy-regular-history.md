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

HTTPの引数は5個まで。上の例に `on` と `through` を加えると6個になるため、両方を指定するときは開始日の範囲を `regular_window` にまとめる。初日と最終日をこの順にカンマで区切る。

```js
const data = await api("hc/pharmacy/prescriptions", {
  patient, part: "previous-regular", issued_on, used, regular_window: "2026-12-26,2026-12-29"
});
```

`regular_window` は今回の処方日を入力した候補照会と、登録済みの処方を `current` と `current_version` で指定する照会だけで使える。`on` や `through` を別に送った場合、日付が片方しかない場合や最終日が初日より前の場合は受け付けない。
保存時は候補の応答にある `on` と `through`、照会時の `used` を `regular_copy` に渡す。

`items` の各候補には処方ID、版、処方元、診療科、発行日、剤数と薬数がある。`rows` は選んだ版の全行、`positions` はそのうち複製できる元行番号。
処方内の臨時薬やつなぎ、使用済みの行も除外理由とともに残す。`excluded_count` は除外数、`review_count` は要確認の行数。`skipped` は間にある臨時処方などの行で、定期に混ぜない。

処方ごとの `issues` と、候補を返せなかったときの `unresolved` には理由と、特定できた場合は処方ID・版・発行日が入る。読めない直近の定期を飛ばして古い薬を戻さない。

| 理由 | 確認すること |
| --- | --- |
| `issued_on_required`, `source_after_start` | 今回の処方日が未入力、または前回の発行日が開始案より後 |
| `source_unknown`, `department_changed` | 処方元の対応が不明、または統合前後で診療科が異なる |
| `multiple_papers`, `same_day`, `fill_review` | 定期と同日または今回と同日の別紙、開始日の候補範囲内で同日に発行された複数の定期、分割調剤やリフィルなど、今回分の根拠 |
| `kind_unknown`, `newer_regular`, `unreadable` | 区分不明の処方、開始案までの新しい定期、読み取れない処方内容 |

開始日の候補範囲の途中で、同じ処方元から同日に定期が複数発行された場合は、その処方元の複製を保留する。登録順や薬の一致だけで1枚を選ばない。該当する全件の処方IDと版を `issues` に含め、どの1枚を訂正しても `revision` が変わる。
1枚だけでも、分割調剤やリフィルの指定がある場合や、紙の原指示を訂正した場合は、その処方IDと版を `fill_review` とともに示し、複製を保留する。それ以外は薬ごとに継続できるか照合する。

薬ごとの `checks` と `references` は従来の時点別照合に従う。途中で元行を指定した変更や休止があれば、期間が過ぎても該当行に `intervening_change` を返す。無関係な臨時薬ではほかの行を保留しない。
保存済みの変更指示は、自処方でも別の処方でも指定した版の行番号で照合する。指示の形式が不正な場合や対象行が見つからない場合は、どの薬に影響するか判断できないため、候補を返さず `unresolved` に `unreadable` を示す。以前の確認では複製できない。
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

登録済みの今回分は同じ照会に `patient`、`part=previous-regular`、`current`（処方ID）、`current_version` を送る。開始日の範囲は5個目の引数 `regular_window` で指定できる。今回の処方日と処方元は当該版から読み、同日分の検査ではその処方自身を除く。この照会に `issued_on` や `used` は指定できない。
`matches` は今回の各行の `position`、前回の参照 `source`、引き継げない理由 `reasons` を返す。`source` は処方ID `prescription_id`、処方版 `version`、表示順 `position` と保存行番号 `stored_position` を持つ。[入退院などの照合](pharmacy-care-transitions.md)には保存行番号を渡す。

製品コードと体系、薬名・規格、剤形、用法、時点、用量、単位、各回の内訳、投与経路などが前後で一意に一致する行だけを対応させる。日数、開始日、終了日、Rp番号や表示順は対応の根拠にしない。
対応が一意でなければ `source` は `null` になる。指定した複製元が最新定期と異なる場合は `other_copy_origin`、作成時に写した行と対応しない場合は `unlinked_copy_row` を返す。訂正後も手入力行に過去の元行を自動で割り当てない。
時点コードのある処方を写した場合、作成記録に残した元行を確認する。定期複製では `regular_copy.positions`、履歴複製や前回Doでは `copy_row_ids` が元行を示す。訂正時の `copy_row_ids` は訂正直前の行番号を指す。プレビューと保存後の照会では作成時から訂正ごとに行の対応をたどる。
例えば、2行目を削除した後で同じ薬を手入力し、`[1, null]` と指定すると、2行目は引き継がない。元と同じ明細でも `null` と指定した行や、旧版との対応を確認できない行には `unlinked_copy_row` を返す。
複製した処方に時点コードがある場合、見出しだけの訂正でも行の対応を記録する。旧版での訂正時に行の対応が記録されていなければ、手入力した行を区別できないため全行の引継ぎを保留する。日数だけが変わった場合も、薬の一致だけで元行を補わない。

### 入力中の処方の照合

薬ごとの引継ぎ元が必要なときだけ、`POST /api/hc/pharmacy/prescription.preview` の本文に `regular_references` を加える。`values` と同じ階層に置き、保存時には送らない。

```js
const previewBody = {...body, regular_references: {}};
```

QR・手入力では `regular_references` に `on`、`through`、`used` を指定できる。空のオブジェクトなら今回の処方日だけを開始日の候補とし、使用済みの行はないものとして照合する。
`values.regular_copy` があるときは空のオブジェクトでも複製時の開始日の範囲と使用済みの行を引き継ぐ。異なる条件を重ねて指定することはできない。複製元の処方版を確認できないときは、その処方と同じ薬でも自動で対応させない。

新規入力・定期複製・訂正のいずれでも、今回の入力で検査を通った変更指示を照合に含める。例えば前回の定期薬AとBのうちAに中止を指定すると、適用日を含む照合ではAだけに `intervening_change` と `stop` を返す。
今回の1行目を `previous: {position: 1}` で指定して中止した場合も、適用日を含む照合ではその行の `source` を `null` とし、`reasons` に `stop` を返す。プレビューと保存後の照会で同じ服用時点の判定を使う。訂正では撤回した指示を除き、見出しだけの訂正では保存済みの指示を維持する。

今回と前回の行が一意に対応し、今回の終了日が照合範囲内にある場合は、両方の行についてその日までの変更を調べる。終了日当日の中止は含め、翌日以降に発効する中止でその行の引継ぎを保留しない。今回の行を指定せずに複製元を選ぶときは、開始日の候補範囲全体を照合する。

今回の処方でも、同じ製品で服用時点が重なる行を照合する。照合範囲内で両方の行が有効な時点に併用を確認できなければ、`relation_missing` を返す。一方を「継続」と指定しただけでは併用を確認したことにならない。服用時点ごとの期間と中止の効力は[包装と開始日の引継ぎ](pharmacy-carryover.md)でも同じように扱う。

今回の行を新規（`role: "new"`、`relation: "none"`）と確認した場合、その指示が有効な服用時点を含む照合では `source` を `null` とし、`reasons` に `new` を返す。手入力でも定期複製でも、同じ薬の別の行にはこの指定を適用しない。

別の処方の指示が今回分の旧版を参照している場合は、その指示の発効時点から、旧版と薬品コードの体系・コード・服用時点が重なる行を `previous_changed` で保留する。メモだけを訂正した場合も、中止した薬を自動で継続しない。
同じ処方の旧版を指定した中止や休止も、日数や服用期間の訂正をまたいで照合する。指示の対象となる時点では、訂正後の該当行を `previous_changed` で保留する。旧版で行の対応を一意に確認できないときは、薬品コードと時点が重なる範囲を保留し、薬名や行番号で対象を決めない。訂正プレビューと保存後の照会、次回の定期複製に同じ判定を使う。
今回の行に旧行を明示した場合は、照合した引継ぎ元と処方ID・版・行番号のどれかが違えば `conflict` で保留する。別の診療科の処方を指定したときに、同じ科の同じ薬へ読み替えることはない。

紙の原指示は保存後の区分で照合する。例えば、紙QRから読み取った有効期限を訂正すると、プレビューから `fill_review` を返す。同じ内容を再送した場合は、直前の原指示の区分を維持する。

応答の `regular_references` には `patient_id`、`current`、`current_version`、`matches`、`unresolved` が入る。新規入力では `current` と `current_version` はともに `null`、訂正では訂正元の処方IDと版になる。処方日を後ろに移しても、訂正前の処方自身を引継ぎ元にしない。
同じ処方元が12月1日に定期処方を2枚発行し、片方の処方日を12月25日に訂正したとする。もう片方が直近の定期なら、プレビューでも保存後の照会でも `unresolved` にその処方と `multiple_papers` を示し、引継ぎを保留する。訂正前の処方日を確認できないときは `unreadable` を返す。
サーバーは通常のプレビューと同じ読取り内で、患者、閲覧範囲、権限、読取資料や複製元を検査した後に `pharmacy_medication_review.regular_references` を呼び出す。この照合で前回比較、重複の確認、保存用の `digest` は変わらない。
