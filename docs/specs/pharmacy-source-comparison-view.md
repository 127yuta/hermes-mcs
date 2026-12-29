# 変更箇所の根拠別対比（#1879）

処方の変更箇所で、原指示、今回の入力、前回の根拠、交付案、調剤実績を読み比べるためのデータを組み立てる。今回の紙に行がない薬も別の一覧で確認できる。読むだけで、保存や採用はしない。画面への組み込みは後続の作業で扱う。

## 呼び出し方

[`build(context, expected, rows, *, followups=None)`](../../mcs/homecare/pharmacy/pharmacy_source_comparison_view.py)

- `context` は現在の画面の値。`patient_id`、`prescription_id`、`version`（いずれも正の整数）と `allowed`（`True` のときだけ表示）を持つ。必要に応じて `issued_on`、`source_key`（処方元）、`original_revision`、`answer_revision`、`inquiry_status`、`disabled` を加える。
- `expected` は根拠を読んだ時点の同じ値。
- `rows` は今回の行。`line_no`、`drug_name`、手入力値の `manual`、根拠の `entries` を持つ。
- 根拠は `patient_id`、`line_no`、`role`、`field`、`value`、`unit` を持つ。`issued_on`、`prescription_id`、`prescription_version`、`source_key`、`fetched`、`confirmed`、`cancelled` は必要に応じて指定する。
- `followups` は [`pharmacy_zero_dispense_followups.evaluate`](pharmacy-zero-dispense-followups.md) の結果をそのまま渡す。

`role` は、前回の定期 `previous_regular`、前回の臨時 `previous_temporary`、実際に選んだ Do 元 `do_source`、紙の QR `paper_qr`、今回原本 `original`、照会後の有効指示 `effective`、編集中 `draft`、保存版 `saved`、交付案 `proposal`、調剤実績 `actual`、手帳の実績 `notebook_actual`、残薬充当 `residual_applied`、交付減 `supply_reduction` を区別する。

## 返り値

- 各行の `evidence` は上の順に並び、値と単位を種別ごとに残す。`state` は空欄 `blank`、未取得 `unfetched`（`fetched=False`）、未確認 `unconfirmed`（`confirmed=False`）、明示ゼロ `explicit_zero`、記録あり `recorded` の区別を示す。照会後指示は `inquiry_status=reflected` のときだけ確定値とし、状態がない場合やほかの値では未確認とする。
- `flags` は取消 `cancelled`、今回と同じ日の取消 `same_day_cancelled`、別の処方元 `other_source`、Do 元より新しい別の臨時がある `latest_is_other_temporary` を示す。
- `summary` は、原指示（照会後指示があればそれ）と入力（なければ保存版）が違う項目だけを1行にする。例は `日数 原指示28日→入力21日（実績記録なし）`。交付案は実績に数えず、手帳の実績は「手帳実績」と表示して原指示へ書き戻さない。
- `return_ref`（`prescription_id`、`version`、`old_line`）は、`summary` がある行だけに付ける。[剤の分離案（#1864）](pharmacy-rp-split-plan.md)の元の行へ戻るために使う。
- `input_path` は手帳の実績だけ `notebook_only`、紙や履歴の根拠がない `manual_only`、それ以外の `sources` を区別する。
- 行の `line_no` と違う根拠は表示せず、件数を `excluded_entries` に残す。

## 今回行のない薬

`unlisted` には `followups.candidates` の薬だけを、前回の定期、非交付の根拠、今回の記載なしの順で返す。薬の行がある元の処方は `source`（処方ID、版、行番号）で示す。行は追加せず、`row_count` にも数えない。中止や再開は判断しない。`unlisted_status` は、結果がないか照合に失敗したときは `unfetched`、今回の処方IDや版が合わないときや下の失効時は `stale` とし、0件（`ok`）と区別する。`ok` のときの `unlisted_held` は照合を保留した件数で、0でなければ一覧が全件とは限らない。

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

型や種別が不正な入力は `InvalidFields` にする。入力は変更しない。[合成試験](../../tests/homecare/test_pharmacy_source_comparison_view.py)で確かめる。
