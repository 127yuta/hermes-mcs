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
- `unresolved` は由来や範囲が不明、原本未読、転医や別科、同名別規格、処方や回答の版の不一致などの保留理由を返す。未解決の調整が一つでもあれば、別の調整を確認済みでも元行ごとに保留理由を1件返す。

入力やDBを変更せず、閲覧だけで確認済みにしない。候補を今回の薬数や必須項目の不備に含めず、0日分の行も作らない。途中で指示が変わった場合や手持ちの量が不明な場合も、包装の参照から用量や開始日を転記しない。自動で追加・再開・同包したり、中止と判定したりしない。

## 登録済みの処方を照合する（#1856）

`GET pharmacy/zero-dispense-followups` に患者ID `patient`、今回の処方ID `prescription`、版 `version` を指定する。事務も閲覧できる。未要求の間は呼出元で `not_requested` とする。対象版が変わった場合は `expired`、取得に失敗した場合は `failed` を返す。`ok` のときだけ、候補と保留の両方が空なら確認を求める薬がないと判断できる。

[読取り](../../mcs/homecare/pharmacy/pharmacy_zero_dispense_review.py)は同じ患者の[非交付の明示記録](pharmacy-zero-dispense-adjustments.md)から元処方と調整先をたどり、同日別紙と途中の処方を一括で照合する。元行を特定できないとき、手帳だけで原本を確認できないとき、交付記録と矛盾するときは判断を保留する。途中の定期処方に同じ薬が一意に再登場した場合や、後の調整で継続しないと明記した場合は、古い調整を再び候補にしない。未保存案には `inputs` で比較材料だけを渡し、保存後に実際の版で読み直す。

`candidates` には元薬の情報 `source_info`、調整の根拠 `evidence`、照会 `inquiry`、直近の操作 `review` と照合値 `revision` を含める。状態 `state` は未確認 `pending`、照会中 `inquiring`、回答あり `answered` のいずれか。根拠が今も有効な確認は `confirmed` に分ける。同じ処方群の別紙から開いても同じ確認を参照する。

## 薬剤師の確認、照会と撤回（#2011）

`POST pharmacy/zero-dispense.review` には `actor`、日付付きの `request_key` と `values` を渡す。`values` に患者ID `patient_id`、今回の `prescription_id` と `prescription_version`、読取りで受け取った元行の3項目と `revision`、操作 `action` を指定する。

- `inquire` は既存の送信済み残薬照会を `inquiry_id` と `inquiry_version` で指定する。提案は対象外で、`kind=inquiry` に限る。送信時の処方版と対象薬を確かめ、対象が一意でなければ結び付けない。新たな照会は送信しない。
- `confirm` は未確認か回答のある薬に対して、`withdraw` は確認や照会の関連付けを撤回するときに使う。どちらも200文字以内の理由 `reason` が必要。照会そのものの回答・取消は既存の照会操作で行う。

今回の照会先の処方や回答の範囲が変わると、照会中のまま `inquiry.issue` に理由を返す。古い回答では確認できない。関連付けを撤回して照会を選び直す。

保存時に同じ取引で根拠を再取得する。同じ元行への調整の追加・取消、別紙の追加・取消・発行日訂正、対象薬の実測・活用・交付や照会の変更、他の薬剤師による先行確認があれば、古い照合値で保存できない。`version_conflict` のときは同じ処方を再読し、直近の操作と根拠を確認する。応答が届かなかった場合は同じ受付番号で再送する。応答の `record` は保存した操作を示し、`replayed` は再送時だけ真になる。

照合保留でも元行を特定できる場合は調整と処方の番号、版、照合値を返す。実測時に製品コードがなくても、使用記録で製品を指定した場合はその製品の根拠に含める。保存直前に根拠が変わった場合は `version_conflict` の `fields` で変更箇所を示す。先行する操作があれば `prior_decision` に操作の番号・種類、職員番号、記録時刻を返し、理由の本文は含めない。

次回の期間を前回から引き継ぐときは、前回の処方に行があっても、非交付の記録が残る製品の期間を再確認する。元の薬を照合できない場合は期間の自動採用を保留する。

薬局の移行0090で `pharmacy_zero_dispense_reviews` を追加する。操作ごとに対象の版と根拠、記録者、時刻を追記する。過去の判断は上書きせず、確認や撤回によって処方、残薬、調剤、文書の提供状態を変更しない。
