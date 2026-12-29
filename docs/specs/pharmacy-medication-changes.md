# 処方の版と服用時点に結び付ける薬ごとの変更

[処方入力](pharmacy-prescription-entry.md)で、処方全体の区分、薬ごとの扱い、旧指示との関係を別々に記録する。
定期処方に臨時薬を含めてもよい。服用日数、薬名、同じ成分、診療科、メモ、包装の指定から関係を決めない。
薬の量や服用時点は原指示に残す。照合結果から合計量や再開の指示を作らない。

## 行と根拠の指定

`prescription.preview`、`prescription.create`、`prescription.update` は、処方の `values.medication_changes` に最大240件の配列を受け取る。
指定がなければ、継続の記録を補わない。例えば旧処方の2行目を今回の1行目で水曜夕から金曜朝まで置き換える場合は、次の1件を送る。数値は合成例。

```json
{
  "position": 1, "role": "temporary", "relation": "replace",
  "previous": {"prescription_id": 31, "version": 2, "position": 2},
  "timings": ["morning", "evening"],
  "starts_on": "2027-01-06", "first_timing": "evening",
  "ends_on": "2027-01-08", "last_timing": "morning",
  "evidence": "prescription", "confirmation": "confirmed"
}
```

`position` は各版の先頭を1とする表示順で、Rp番号やDB内の欠番とは区別する。今回の行は並べ替え後の順に振り直す。
旧行も同じ入力に残す場合は `previous: {position: 2}` のようにその入力内で指定する。
別の処方を選ぶときは同じ患者の有効な処方の最新版を使う。訂正では自処方の旧版も指定できる。
過去の判断を読み直すときは、指定した版と行だけを参照する。

| 項目 | 指定と意味 |
|---|---|
| `role` | 継続 `continue`、新規 `new`、臨時 `temporary`、つなぎ `bridge`、不明 `unknown` |
| `relation` | 指定なし `none`、併用追加 `add`、変更後総量 `total`、期間限定置換 `replace`、切替 `switch`、中止 `stop`、休止 `hold`、明示再開 `resume`、不明 `unknown` |
| `timings` | 対象を絞るときは該当する行に共通の時点を送る。省略または空配列なら各行の元の時点を使う。起床時 `waking`、朝 `morning`、昼 `noon`、夕 `evening`、眠前 `bedtime` の順で照合する |
| `starts_on`、`ends_on` | 適用の両端を含む。確定時は開始日が必要。期間限定置換には終了日も必要。中止・切替には終了日を指定しない。初回・最終の時点が分かれば `first_timing`、`last_timing` を添える |
| `evidence` | 今回の処方 `prescription`、既存の変更理由 `change_reason`、不明 `unknown` |
| `confirmation` | 確認済み `confirmed`、未確定 `pending`、矛盾 `conflict`。不明な項目があれば確認済みにできない |
| `pending_reason` | 未確定・矛盾のときだけ必須。関係 `relation`、根拠 `evidence`、期間 `period`、時点 `timing`、対象 `target`、矛盾 `conflict` |

中止・休止では `previous` だけで対象を示し、今回の `position` と `role` を省く。代わりの薬品行を作る必要はない。
併用追加・変更後総量・明示再開と、旧行を指定した継続では、両行のコード体系と薬品コードの一致を検査する。
`none` で旧行を指定できるのは継続だけとする。`unknown` は旧行が未確定でも保存できる。

既存の変更理由を根拠にするときは `reason_id` と `reason_version` を指定する。
中止・休止は旧行に対する中止の理由を参照する。今回の行を含む理由は登録済みの処方を訂正するときに指定する。訂正前の版と行の組が一致すれば結び付けられる。
理由の本文、発言者、引用は複製しない。確認済みの再開を理由で裏付けるには、明示された根拠が必要になる。
照会回答や訪問記録の変更、根拠の撤回後は `reason_unavailable` として確認を求める。

## 保存、訂正、撤回

通常の処方入力と同じ患者の範囲で扱う。確認済みの記録、変更理由との関連付け、撤回には薬剤師本人のセッションと確定権限が必要になる。
プレビューで返った `digest` を保存時の `expected_digest` に使い、同日処方を別に登録する場合は既存の選択手順を通す。
変更を伴う新規登録と後述の定期複製には、既存の日付入り `request_key` が必要になる。再送時にも権限、処方版、参照先と根拠の有効性を検査する。

訂正では `id`、`expected_version` を指定し、残す判断と新しい判断をまとめて送る。
例えば旧版の判断のうち1件目だけを取り消す場合は、`values.medication_withdrawals` に `[{"number":1,"reason":"withdrawn"}]` を入れる。
理由は撤回 `withdrawn`、訂正 `correction`、対象違い `wrong_target` から選ぶ。全件を撤回する場合も `medication_changes: []` は必要になる。
並べ替え後の行が元の明細と一意に対応していれば、撤回せずに参照を移せる。用量変更などで同じ明細と確認できなければ、対象の判断を撤回して入力し直す。

処方の保存、変更内容、監査、受領記録は同じトランザクションで確定する。判断を変更した場合は期間の確認を解除し、調剤内容との再照合に含める。
従来の処方は追加列が空で、応答の形は変わらない。メモだけの更新では判断を残す。
判断のある処方でこの欄を送らずに薬品行、追加指示、紙の根拠を再送したときや、発行日・処方区分を変えたときは `stale_client` で止める。

## 指定した版と時点の照合

```js
const detail = await api("hc/pharmacy/prescriptions", {
  patient, part: "medication-changes", id, version, on: "2027-01-06", timing: "evening"
});
```

`timing` を省くと5時点を返す。選択前は `lines` と今回のプレビューの `lines` から、量・単位・時点を並べられる。
`events` は適用順に並び、各件に記録元の `prescription_id`、`version`、配列内の `number`、判断 `item`、元行 `before`、今回の行 `after`、参照上の問題 `issues` がある。
各行は版と表示順に加え、`line` に元の用量、単位、用法などを持つ。該当行がなければ `null` を返す。

`timings.evening` などの `state` は適用前 `future`、対象外 `unaffected`、適用中 `active`、終了 `ended`、再開待ち `awaiting_resume`、後続の指示で置き換え済み `superseded`、未確定 `pending`、矛盾 `conflict`、参照不能 `unavailable` のいずれかになる。
`applies` は旧行 `before`、今回の行 `after`、両方 `both`、該当なし `none`、要確認 `review` を返す。これらは判断ごとの参照先で、実際に服用したかどうかは示さない。
同時点の矛盾を保存順で解決しない。初回時点を省くと、対象の最初の服用時点から適用する。
朝だけの薬で同日の中止と再開が重なれば、片方だけに朝を明記しても両方を `conflict` とする。
後から発効する中止は、処方ID・版・行が一致する側にだけ適用する。併用中の旧行を中止すれば追加分だけが残る。切替先を中止しても切替前の薬には戻さない。
休止・置換の期限が過ぎても明示再開を待つ。

期限付きの変更後総量を指定した場合、同じ版に旧行が残っていれば終了後にその行を参照できる。
別の処方や訂正前の版を参照する場合は、旧行の開始日と終了日がともに分かり、照会日がその間にあることを確かめる。
継続を確認できなければ `applies` は `review` となり、定期候補の照合では `continuation_unknown` を返す。

最新版を選ぶと、その処方を旧行として参照する判断も返す。旧版を選ぶと `historical` が真になり、その版に保存した判断を返す。
`withdrawals` は指定版までの撤回で、`version` と `number` は撤回対象を指す。別の処方の版が変われば `previous_changed` を返し、同じ番号の新しい行に読み替えない。
患者違いの取消や旧版が一意に復元できない場合は元行を返さない。

## 前回の定期を選ぶ

```js
const {items, omitted} = await api("hc/pharmacy/prescriptions", {
  patient, part: "previous-regular", on: "2027-01-04", through: "2027-01-05"
});
```

`on` は次の服用開始日、`through` は開始日の候補範囲の最終日で、省略時は同日とする。使用済みの処方IDを `used` にカンマ区切りで送れる。
処方元ごとに、`on` 以前で有効な明示定期の最新版を返す。臨時処方や区分不明を定期の起点にしない。
`omitted` は既存の前回Doと同じく参照できなかった処方元を示す。従来の `previous=1` と指定履歴の全行取得は変わらない。

- `rows` は元の定期処方の全行。各行の `checks` に時点、状態と理由、`references` に関係する判断の参照先を返す。
- `positions` は全時点が候補 `eligible` の行番号。明示臨時、つなぎ、終了した頓用などは除外 `excluded`、時点ごとに判断が分かれる行や同薬の関係が未確定の行は要確認 `review` とする。件数はそれぞれ `excluded_count`、`review_count` に入る。
- `skipped` と `skipped_count` は同じ処方元で定期の発行日から `through` までに別に発行した臨時・区分不明の元行と件数。つなぎと開始日が重なる場合は該当薬に `bridge_overlap` を返す。

定期候補にも照会と同じ時点ごとの判定を使う。開始日の候補に幅があるときは初日と最終日を照合する。
再開の期限が切れた行や後続の中止で失効した行は複製できない。
同薬の関係を指定すると、その2行の指定時点だけが重複の照合から外れる。
例えば旧行と今回の1行目の関係を指定しても、同じ朝に同薬の2行目が重なり、その関係が分からなければ今回の両行を `relation_missing` で保留する。

複製する場合は選んだ項目を `source` とし、通常の処方取得で同じ版の全行を読み直す。行を抽出する前の番号を保ち、調製群、混合、追加指示の対象を新しい並びに対応させる。
一部だけ残った群や時点を勝手に分割しない。前回だけの期間指定、調整メモ、過去の確認や実施記録を引き継がない。
次の例では元の1行目と3行目を複製し、手入力の行を間に挟む。

```js
const positions = [1, null, 3];
const body = {
  values: {...draft, copied_from: source.prescription_id,
    ...rxSavedRowLinks(null, original, positions),
    regular_copy: {on, through, revision: source.revision, positions}},
  expected_source_version: source.version,
  expected_previous_key: source.source_key
};
```

`regular_copy.positions` は候補全件を重複なく含み、今回の行順と一致する必要がある。複製対象が0件なら複製しない。
プレビューと保存で処方元、版、候補、薬品コード、時点、開始日の範囲を照合する。候補が変わった場合は `version_conflict` になるため、再取得して選び直す。
受領済みの再送では登録を増やさない。処方の監査記録に元行と照合時の `revision` を残す。

## 複製時の追加指示

定期候補から複製するときは、元の処方の追加指示と今回の対象を `regular_copy.positions` で照合する。
例えば `[1, 3]` の2行目に引き継げるのは、元の3行目に対する指示に限る。
除外した2行目の別包指示や、一部の薬が抜けた調製群への指示は `instructions.番号.targets` で止める。
手入力で追加した行には今回の指示を入力する。

履歴からの複製と前回Doでは、`expected_source_version` で指定した版の加工・注射の確認結果、適用日時、期間や日付・段階を指定した指示をそのまま転記できない。
由来を `manual` のままにしても、元の確認結果や期間指定を転記するとプレビューと保存の両方で `instructions.番号.reconfirm` を返す。
期間指定の内容は未確認に戻し、今回の期間や薬剤師が新たに確認した根拠は今回の入力として記録する。版を指定しない旧形式の複製では従来の検査を維持する。

## 合成データでの再現

[合成試験](../../tests/homecare/test_pharmacy_medication_changes.py)の `_timeline` に、[正解表](../../tests/fixtures/rx_timeline_cases_e_h.json)の E01〜E06 を1例ずつ渡す。
E01・E02 は1月4日の定期候補で元の定期薬だけを選ぶ。E03〜E05 は1月6日の朝に両行、今回の行、今回の行の順になり、1月9日には期間限定置換だけが再開待ちになる。
E06 は1月4日と5日に該当薬だけを保留し、6日に重なりが解消する。旧2単位・今回1単位の対比、夕からの変更、照会回答の訂正、撤回、再採番は同じ試験ファイルの独立した例で確かめる。
