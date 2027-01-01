# 変更箇所の根拠別対比（#1879）

処方の変更箇所で、原指示、今回の入力、前回の根拠、交付案、調剤実績を読み比べるためのデータを組み立てる。今回の紙に行がない薬も別の一覧で確認できる。読むだけで、保存や採用はしない。

職員本人が閲覧できる患者について、`prescriptions` に `part=source-comparison`、`patient`、`id`、`version` を指定する（#1880）。`positions` は表示順に並べた保存位置で、欠番を詰めない。再読時に前回の `revision` を渡すと、根拠が変わった場合に `version_conflict` を返す。登録版の根拠と[前回の非交付記録](pharmacy-zero-dispense-followups.md)を同じ時点で読む。同日別紙、調整、照会や今回の確認が変わった場合も `revision` を照合する。

## 呼び出し方

[`build(context, expected, rows, *, followups=None)`](../../mcs/homecare/pharmacy/pharmacy_source_comparison_view.py)

- `context` は現在の画面の値。`patient_id`、`prescription_id`、`version`（いずれも正の整数）と `allowed`（`True` のときだけ表示）を持つ。必要に応じて `issued_on`、`source_key`（処方元）、`original_revision`、`answer_revision`、`inquiry_status`、`disabled` を加える。`issued_on` は `YYYY-MM-DD`、`source_key` は正の整数にする。`allowed` と `disabled` は真偽値か省略（`None`）にする。
- `expected` は根拠を読んだ時点の同じ値。
- `rows` は今回の行。`line_no`、`drug_name`、手入力値の `manual`、根拠の `entries` を持つ。
- 根拠は `patient_id`、`line_no`、`role`、`field`、`value`、`unit` を持つ。`issued_on`、`prescription_id`、`prescription_version`、`source_key`、`fetched`、`confirmed`、`cancelled` は必要に応じて指定する。
- 型は次のとおり。`value` は文字列か有限の数（`nan`、無限大、空白だけの文字列は不可。空文字列は空欄）。`unit` と行の `drug_name` は文字列。`issued_on` は実在する `YYYY-MM-DD`。`prescription_id`、`prescription_version`、`source_key` は正の整数。`fetched`、`confirmed`、`cancelled` は真偽値。`value` 以外は省略か `None` も可。
- `followups` は [`pharmacy_zero_dispense_followups.evaluate`](pharmacy-zero-dispense-followups.md) の結果をそのまま渡す。

`role` は、前回の定期 `previous_regular`、前回の臨時 `previous_temporary`、実際に選んだ Do 元 `do_source`、処方せんQR `paper_qr`、今回原本 `original`、照会後の有効指示 `effective`、編集中 `draft`、保存版 `saved`、交付案 `proposal`、調剤実績 `actual`、電子お薬手帳QRの調剤記録 `notebook_actual`、残薬充当 `residual_applied`、交付減 `supply_reduction` を区別する。

## 返り値

- 各行の `evidence` は上の順に並び、値と単位を種別ごとに残す。`state` は空欄 `blank`、未取得 `unfetched`（`fetched=False`）、未確認 `unconfirmed`（`confirmed=False`）、明示ゼロ `explicit_zero`、記録あり `recorded` の区別を示す。照会後指示は `inquiry_status=reflected` のときだけ確定値とし、状態がない場合やほかの値では未確認とする。
- `flags` は取消 `cancelled`、今回と同じ日の取消 `same_day_cancelled`、別の処方元 `other_source`、今回と違う処方IDか版 `other_prescription`、Do 元より新しい別の臨時がある `latest_is_other_temporary` を示す。同じ日の取消は、両方に発行日があって一致するときだけとする。Do 元か臨時の発行日がなく、新しい臨時があるとも言えないときは `temporary_order_unknown` とする。
- `other_prescription` は、処方せんQR、今回原本、照会後指示、編集中、保存版、交付案、調剤実績、電子お薬手帳QRの調剤記録に付ける。同じ種別で処方IDか版を省いた根拠と、根拠に `source_key` があるのに `context.source_key` がない根拠には、今回分と確かめられない `unidentified` を付ける。`other_prescription`、`other_source`、`unidentified` のいずれかが付いた根拠は一覧に残すが、要約には使わない。
- 残薬の照会後に処方日数が減り、残薬の明細と照合できないときは、該当する薬の交付案を `unconfirmed` とする。保存版の日数や残薬を使った記録は残す。
- `summary` は、原指示（照会後指示があればそれ）と入力（なければ保存版）が違う項目だけを1行にする。例は `日数 原指示28日→入力21日（実績記録なし）`。交付案は実績に数えない。取消済みの根拠は使わない。
- 電子お薬手帳QRに調剤日と日数の記録があっても、交付したかどうかは分からない。要約には「電子お薬手帳の調剤記録20日分・交付実績は未確認」のように表示する。調剤記録を原指示に書き戻さない。
- `summary_status` は、違う項目がある `changed`、比較した項目がすべて一致する `unchanged`、違いは見つからないが比較できない項目があるか比較する項目がない `not_compared`。`summary` がないだけでは「変更なし」と扱わない。
- `not_compared` は比較できなかった項目と理由を示す。`value_conflict`（同じ種別の値か単位が食い違う。並び順では選ばない）、`no_base`（使える原指示がない。`inquiry_status=reflected` で、取消・別の処方や版・別の処方元でない照会後指示があるのに使える値がない場合も、原指示で代用せず `no_base` にする）、`type_mismatch`（基準と入力の一方が文字列で他方が数）、`no_input`（使える入力がない。編集中の根拠が未取得や未確認なら、保存版で代用しない）。`changed` の行にも入ることがある。
- `return_ref`（`prescription_id`、`version`、`old_line`）は、`summary` がある行だけに付ける。[剤の分離案（#1864）](pharmacy-rp-split-plan.md)の元の行へ戻るために使う。
- `input_path` は電子お薬手帳QRの調剤記録だけ `notebook_only`、紙や履歴の根拠がない `manual_only`、それ以外の `sources` を区別する。
- 行の `line_no` と違う根拠は表示せず、件数を `excluded_entries` に残す。

## 今回行のない薬

`unlisted` には `followups.candidates` の薬だけを、非交付を記録した処方、非交付の根拠、今回の記載なしの順で返す。`non_dispensed_prescription` は非交付を記録した処方（元の処方より後で、今回より前）の処方IDと版を指す。この処方が定期かどうかは、上流でも本モデルでも検査しない。`non_dispensed_basis` は調整・処方・照会のIDと版、`outcome`、根拠の照合値を返す。表示用の結果には調整先の処方日と理由も含める。元の処方は `source` に処方ID、版、行番号で示し、表示用には薬名・規格・処方日・処方元・診療科・用法を添える。行は追加せず、`row_count` にも数えない。中止や再開は判断しない。`unlisted_status` は、結果がないか照合に失敗したときは `unfetched`、今回の処方IDや版が合わないときや下の失効時は `stale` とし、0件（`ok`）と区別する。登録版のAPIは、取得失敗を `failed`、版失効を `expired` として区別する。`ok` のとき、保留の件数は `unlisted_held`、その根拠は `unlisted_holds`、確認済みの件数は `unlisted_confirmed` に返す。

## 失効と復旧

次のどれかに当たると `disabled=True` とし、`reasons` に理由を返す。根拠、要約、復帰先、行のない薬は空にし、`manual` は変えずに返す。画面側は補助表示を閉じ、いつもの入力手順に戻る。

| 理由 | 条件 |
| --- | --- |
| `turned_off` | `context.disabled` が `True` |
| `permission_lost` | `allowed` が `True` でない |
| `patient_mismatch` | 患者が `expected` か根拠と違う |
| `version_conflict` | 処方IDか版が違う |
| `source_replaced` | `original_revision` が違う |
| `answer_corrected` | `answer_revision` が違う |

`original_revision` と `answer_revision` が `context` と `expected` の両方にない場合は、改訂を比べられないため失効にしない。原本や照会回答がある画面は両方を渡す。片方だけにある場合は失効する。

型や種別が不正な入力は `InvalidFields` にする。入力は変更しない。[合成試験](../../tests/homecare/test_pharmacy_source_comparison_view.py)で確かめる。
