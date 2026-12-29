# 残薬のため前回交付しなかった薬の確認候補（#1855）

前々回にAとBを処方し、前回は残薬で服用を続けるためAを交付せず、今回もBだけを処方したとする。
前回の記録にAの継続予定と非交付の理由が明記されていれば、今回の記載を確認する候補を1件返す。
間に臨時処方が入っても、調整の記録から元の処方版と行をたどる。処方から消えたことだけで理由を推定しない。

## 呼び出しと入力

[pharmacy_zero_dispense_followups.evaluate](../../mcs/homecare/pharmacy/pharmacy_zero_dispense_followups.py) に
患者ID `patient_id` と今回選んだ処方のID `current_id` を渡す。以下の一覧はキーワード引数で指定する。
呼び出し元で閲覧権限を確認し、同じ時点の記録を渡す。各一覧では患者IDが一致し、`authorized` が `True` の記録だけを使う。
調整・判断・確認の元行は `source_prescription_id`、`source_prescription_version`、`source_position` で指定する。
行位置は[処方変更の指定](pharmacy-medication-changes.md)と同じく、処方の版ごとに表示順で先頭を1とする。保存行番号に欠番があっても数え方は変わらない。

- `prescriptions` に元の処方、調整した回の処方、今回の処方と同日別紙を含める。各処方に統合後の処方元ID `source_key` と原本を読めたかを示す `original_read` を添える。
  `prescription_id` ごとに最新の `version` を使う。最新版が無効（`voided_at` に日時がある）でも旧版に戻らない。患者の取り違え（`void_kind=wrong_patient`）で取り消した処方と、それに基づく記録は照合結果に含めない。
  元の処方、調整した回、今回の順に発行日 `issued_on` が進み、処方元と診療科が一致することを確かめる。処方元IDがなければ照合を保留する。
- `adjustments` には薬ごとに調整のID `adjustment_id`、版 `version`、取消日時 `cancelled_at`、調整した回の `prescription_id` と `prescription_version` を渡す。
  残薬による調整（`category=residual`）で対象行が明確（`scope=linked`）かつ継続予定（`role=continue`）で、非交付（`outcome=not_dispensed`）か処方からの削除（`removed`）が明示された記録だけを使う。
  これらは呼び出し元が明示する照合用の項目で、[残薬の使用量や処方元全体の見込み](pharmacy-prescription-entry.md#残薬と見込みの照合)、照会の自由記載からは補わない。
  元の処方が臨時（`prescription_kind=temporary`）の場合や薬の扱いが臨時・つなぎ（`role=temporary`、`bridge`）の場合は、終了日 `ended_on` を確かめる。今回の発行日より前に終了していれば除外し、それ以外は継続予定の判断を保留する。
- 照会に基づく調整には `inquiry_id` と `inquiry_version` を付け、`inquiries` に照会の現在の記録を渡す。照会を使わない場合は省略できる。
  残薬の照会で、回答を反映済みか一部反映した場合に限り、照会の `version` と反映先の `reflected_prescription_id`、`reflected_version` を調整の記録と照合する。一部反映でも対象行の明示が必要になる。
- `decisions` に今回の照合時点で有効な判断を渡す。判断のある処方の `prescription_id` と `prescription_version`、対象行の範囲 `scope=linked`、`confirmation=confirmed` を確かめる。
  中止 `stop`、切替 `switch`、置換 `replace`、振替 `transfer` は `relation` で区別する。今回の行との対応は明示再開 `resume` または継続（`none` と `role=continue`）と今回の `position` で示す。
- `confirmations` に元行と確認時の `revision` を渡す。調整や照会の訂正、今回選んだ処方の変更、同日別紙の追加・更新・取消があれば以前の確認を引き継がない。別紙を取り消した後も `prescriptions` に取消版を含める。

## 照合結果

取得結果が0件なら空の配列を渡す。一部でも取得に失敗した一覧には `None` を渡す。
取得に失敗した場合や今回の処方を参照できない場合は `status=failed` を返す。処方・調整・照会のいずれも、同じID・版の記録が食い違えば旧版でも `failed` とする。
`status=ok` のときは `current_id` と今回の有効な処方のID・版の組 `issue_versions` を返す。別紙が後から届いたら処方群を読み直し、照合結果を更新する。
製品の識別には[登録時と共通の判定](../../mcs/homecare/pharmacy/pharmacy_rx_products.py)を使う。除外対象のコード同士は、薬名が同じでも照合を保留する。

| 一覧 | 返す内容 |
| --- | --- |
| `candidates` | 今回の記載を確認する元行、調整の根拠 `evidence`、確認対象を識別する `revision`。前回差・原本差・次回見通しの経路（`via`）が違っても元行ごとに1件にまとめる。 |
| `references` | 再登場した行と元行が一対一で明示され、製品コードの体系・コード・薬名・処方元・診療科が合う場合に限り、双方の処方ID・版・位置と元の包装群番号 `group_numbers` を返す。行単独の包装指定では番号は空になる。 |
| `excluded` | 今回や同日別紙に記載済み、明示中止、置換・振替済み、短期・臨時薬の期間終了、取消、撤回、同じ根拠で確認済みなどの理由。 |
| `unresolved` | 由来や対象範囲が不明、原本未読、転医や別科、同名別規格、元行や回答の版の不一致など、判断を保留した理由。 |

照合で入力やDBを変更せず、閲覧だけで確認済みにしない。候補は今回の薬数や必須項目の不備に含めず、0日分の行も作らない。
途中で指示が変わった場合や手持ちの量が不明な場合も、包装の参照から用量や開始日を転記しない。自動で追加・再開・同包したり、中止と判定したりしない。
DBからの取得、画面への表示と確認の保存は #1856 で扱う。
