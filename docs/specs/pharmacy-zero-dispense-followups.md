# 残薬のため前回交付しなかった薬の確認候補（#1855）

前々回にAとBを処方し、前回はBだけを交付した。今回もBだけなら、前回の記録にAの継続予定と残薬による非交付が明記されている場合に限り、Aを確認候補として1件返す。臨時処方を挟んでも調整の記録から元の処方版と行をたどり、記載がないだけで理由を推定しない。

## 呼び出しと入力

[evaluate](../../mcs/homecare/pharmacy/pharmacy_zero_dispense_followups.py) に患者ID `patient_id` と今回選んだ処方のID `current_id` を渡す。以下の一覧は同じ時点で取得し、キーワード引数で指定する。0件なら空の配列、一部でも取得できなければ `None` を渡す。
呼び出し元で閲覧権限を確認し、患者IDが一致して `authorized` が `True` の記録だけを使う。調整・判断・確認の元行は `source_prescription_id`、`source_prescription_version`、`source_position` で指定する。[処方変更の指定](pharmacy-medication-changes.md)と同じく、保存行番号の欠番にかかわらず版ごとの表示順で先頭を1とする。

- `prescriptions` に元の処方、調整した回の処方、今回の処方と同日別紙を渡す。各処方に統合後の処方元ID `source_key` と原本を読めたかを示す `original_read` を添える。
  `prescription_id` ごとに最新の `version` を使う。最新版に取消日時 `voided_at` があっても旧版に戻らない。患者取り違え（`void_kind=wrong_patient`）の処方と、それに基づく記録は元行の位置が不明でも照合前に除外する。
  元の処方、調整した回、今回の順に発行日 `issued_on` が進み、処方元と診療科が一致することを確かめる。処方元IDがなければ保留する。
- `adjustments` に薬ごとの調整のID `adjustment_id`、版 `version`、取消日時 `cancelled_at`、調整した回の `prescription_id` と `prescription_version` を渡す。[残薬の使用量や処方元全体の見込み](pharmacy-prescription-entry.md#残薬と見込みの照合)や照会の自由記載からは補わない。
  残薬調整（`category=residual`）で対象行（`scope=linked`）、継続予定（`role=continue`）、非交付（`outcome=not_dispensed`）か処方からの削除（`removed`）が明確な記録だけを候補に使う。`role=not_continue` は継続しない明示として同じ元行の候補を閉じる。
  元の処方が臨時（`prescription_kind=temporary`）の場合や薬の扱いが臨時・つなぎ（`role=temporary`、`bridge`）の場合は、有効な元行の終了日 `ended_on` を確かめる。今回の発行日より前に終了していれば除外し、それ以外は継続予定の判断を保留する。
- 照会に基づく調整には `inquiry_id` と `inquiry_version` を付け、`inquiries` に現在の照会を渡す。照会がなければ省略できる。残薬の回答を反映済みか一部反映し、対象行が明確な場合に限り、照会の `version` と反映先の `reflected_prescription_id`、`reflected_version` を照合する。
- `decisions` に照合時点で有効な判断を渡す。判断のある処方の `prescription_id` と `prescription_version`、対象行の範囲 `scope=linked`、`confirmation=confirmed` を確かめる。
  中止 `stop`、切替 `switch`、置換 `replace`、振替 `transfer` は `relation` で区別する。今回の行との対応は明示再開 `resume` または継続（`none` と `role=continue`）と今回の `position` で示す。
- `confirmations` に元行と確認時の `revision` を渡す。調整や照会の訂正、今回選んだ処方の変更、同日別紙の追加・更新・取消で以前の確認は失効する。別紙を取り消した場合は取消版を、発行日を別日に訂正した場合は同日だった版と最新版を `prescriptions` に含める。

## 照合結果

一覧を取得できない場合や今回の処方を参照できない場合は `status=failed` とし、全一覧を空にする。処方・調整・照会の同じID・版で記録が食い違う場合も同様とする。旧版も経路 `via` を除いて比較し、真偽値と数値など型の違いも区別する。
[登録時と共通の製品判定](../../mcs/homecare/pharmacy/pharmacy_rx_products.py)で除外対象のコードは薬名が同じでも保留し、除外一覧を読めない場合は取得失敗とする。`status=ok` では `current_id` と、現在も同日で有効な処方のID・版の組 `issue_versions` を返す。別紙が届いたら処方群を読み直す。

- `candidates` は今回の記載を確認する元行、調整の根拠 `evidence`、確認対象を識別する `revision` を返す。前回差・原本差・次回見通しの経路（`via`）が違っても元行ごとに1件にまとめる。
- `references` は再登場した行と元行が一対一で明示され、製品コードの体系・コード・薬名・処方元・診療科が合う場合だけ、双方の処方ID・版・位置と元の包装群番号 `group_numbers` を返す。行単独の包装指定では番号は空になる。
- `excluded` は今回や同日別紙に記載済み、明示中止、切替・置換・振替済み、継続しない明示、同じ根拠で確認済みなどの理由を返す。元行の位置が不明でも取消・撤回の理由を返す。取消・撤回・期間終了が確定した調整は、その回の処方を訂正した場合や原本が未読の場合も、同じ元行の別の候補や包装の参照に影響しない。
- `unresolved` は由来や範囲が不明、原本未読、転医や別科、同名別規格、処方や回答の版の不一致などの保留理由を返す。未解決の調整が一つでもあれば、別の調整を確認済みでも元行ごとに保留理由を1件返す。調整が参照する元の処方・調整した回の処方・照会が入力一覧に全く含まれない場合も、「該当する調整がない」ではなく `previous_changed`・`source_changed`・`answer_changed` の保留とする。一覧に行はあるが患者や閲覧権限が合わない場合は、これまでどおり根拠に使わない。

入力やDBを変更せず、閲覧だけで確認済みにしない。候補を今回の薬数や必須項目の不備に含めず、0日分の行も作らない。途中で指示が変わった場合や手持ちの量が不明な場合も、包装の参照から用量や開始日を転記しない。自動で追加・再開・同包したり、中止と判定したりしない。DBからの取得、画面表示と確認の保存は #1856 で扱う。
