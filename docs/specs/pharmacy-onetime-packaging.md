# 「今回だけ」の包装と次回の引継ぎ（#1866・#1867）

朝夕に同包する薬AとBを、2回目の夕だけ別包にする。2回目の指図はそのまま残し、条件がそろえば3回目に夕を同包に戻す案を出す。朝の包、薬の継続、服用開始日や日数は変えない。可否は[判定処理](../../mcs/homecare/pharmacy/pharmacy_onetime_packaging.py)が決め、保存と前回Doへの接続は[保存処理](../../mcs/homecare/pharmacy/pharmacy_onetime_store.py)が行う。画面の操作は #1753 の後続作業で扱う。

## 指定と訂正
- 各版の検証済みの `lines`、`prep_groups`、`mixes`、`instructions` と、患者ID `patient_id`、統合後の処方元 `source_key`、処方日 `issued_on`、当日の患者既定の版 `defaults_revision`（既定なしを確認済みなら0）を渡す。行番号は表示順に1から数える。
- 原本指定、薬剤師確認、粉砕の制約、中止は `original_specified`、`pharmacist_confirmation`、`crush_restricted`、`stopped` で明示する。不明を偽で補わない。期間つき指示が使えるときは `period_applicable` を真にして優先する（`use_period`）。
- `mark(rx, group_nos, normal=...)` は処方ID `prescription_id` と版 `version` に、一包化・別包の群番号、種類、全行、時点を結び付けた印を返す。調剤結果とは別に `onetime` に保持する。`one_pack` の偽は未指定（`null`）として扱う。
- 保護対象、包外、重複する組、時点が曖昧な印、対象の薬と時点に重なる包装・加工・混合指示があれば指定を拒否し（`ValueError`）、復元もしない。混合番号のない指示も含む。朝だけの確定済み同包指示は、維持する朝の組と一致すれば夕の復元を妨げない。
- `classify(rx)` は印なし（省略・`null`）を `normal`、今回限りを `onetime`、取消（`voided_at`・`status=cancelled`）、内容失効（`content_changed`）、訂正・再採番などで照合できない印を `expired` とする。
- `correction(rx, supported=True, echoed=...)` は保存した印と再提示した印を照合し、非対応画面や印の欠落・不一致を `stale_client` として拒否する。`clear=True` は印だけを解除する。印なしなら調剤内容が失効しても新旧の画面で訂正できる。取消済みの処方は訂正できない。`recovery=True` は新規指定と印を使った再利用を止める。保存済みの印の読取りと旧画面への保護は維持する。

## 次回への案（`action`）
- `carry_over(previous, current, normal=..., supported=True)` には前回の処方、包装を入れる前の今回の明細、変更直前の通常版を渡す。呼出元が最新の有効な写し元を確認する。通常版の処方ID・版・行対応・内容を印と照合する。由来が不明な場合や連続指定では印の参照を空にし、メモや過去の履歴から推測しない。
- 通常版から前回、前回から今回の両方で、[前回Do](pharmacy-prescription-entry.md) の `copied_from`、`copy_origin.kind=previous_do`、`copy_origin.source_version`、`copy_row_ids` を検査する。`copy_row_ids` が作成記録に残るのは時点コードのある写し元だけなので、呼出元は写し元と薬剤コードが一対一に対応する行から導く。各薬の用法コード・補足・1日の服用回数・服用間隔と、服用時点に重なる追加指示（`schedule`）の対象・期間・内容を照合する。夕食後から夕食前への変更や隔日指示の追加は、同じ「夕」でも条件が異なる。
- 各版で同包する薬を服用時点ごとに比べ、[服用開始日と終了日](../../mcs/homecare/pharmacy/pharmacy_expected.py)、明細の日数、服用間隔がそろっているかを確かめる。対象は毎日または隔日の定期内服。次の処方で全薬の期間が一緒に移ってもよい。隔日で開始が1日ずれる場合や、処方日で開始を補う必要がある場合など、服用日の一致を確認できなければ戻さない。用法のコード・版・本文が[現行の用法マスタ](../../mcs/homecare/pharmacy/pharmacy_usage_master.py)と一致しない場合や、[用法補足](../../mcs/homecare/pharmacy/pharmacy_directions.py)に隔日（奇数日・偶数日など）、漸減、用法の続き（曜日指定など）がある場合は、終了日や確定した追加指示があっても、自由記載から服用日を推測せず未設定にする。
- `carry` は印なし、または解除済みの場合。夕の別包も通常変更として引き継ぐ。
- `restore` は患者・処方元・患者既定の版・服用条件が一致し、製品・規格を含む薬名・時点・組の全員が一意に対応する場合。今回限りの範囲を戻した `prep_groups` と行順の `one_pack` を案として返す。
- `unset` は用法マスタの読込み失敗、失効、参照不足、連続指定、中止・追加・規格変更、同一薬の複数行、条件の不一致や競合がある場合。「前回のみ別包。今回は未設定」と扱う。臨時薬や指示期間の終了、再分包、現物回収を復元の根拠にしない。

## 保存と画面の受け渡し（#1867）

印は `pharmacy_prescriptions.onetime`（移行0088、NULL は印なし）に保存し、作成と訂正の監査にも同じ値を残す。画面は群番号などを要求の本文直下の `onetime` で送る。

- 新規登録: `{group_nos: [...]}` で指定する。前回Doの写し元に印があるときは、写し元の `onetime.binding` を `source_binding` として必ず送る。指定と併せて送ってもよい。欠落や不一致は `stale_client` で、登録しない。`onetime` を含む登録は再送防止キーと確認ダイジェストが必要。
- 訂正: `{echo: 保存した印}` で維持し、`{echo, clear: true}` で解除する（列は NULL になり、今回の別包は通常の変更になる）。`{group_nos: [...]}` は作り直し。印のある処方への要求に `onetime` がなければ `stale_client`。
- 失効した印への `echo` と `clear` は、判定処理が `onetime.expired` として拒否する。群を指定し直す訂正だけが通る。
- 指定できないときは `onetime.protected`、`onetime.use_period`、`onetime.invalid_packaging` などを `invalid_fields` で返す。
- 前回Doの確認（`prescription.preview`）は `onetime_carry: {action, prep_groups, one_pack}` を返す。`restore` 以外は `action` だけを返す。何も保存しない。

判定処理へ渡す事実は、同じ取引の台帳から読む。

- 版は印を作ったときの値を渡す。期間の確定、受付日時の訂正、取消の戻しのように版だけが進む操作では失効しない。内容の変化は印のダイジェストで見つける。
- 患者既定の版は、処方日以前に適用を始めた最新の版（なければ0）。処方日より前の日付で既定を改訂すると失効する。
- 原本の指定は、用法補足の一包化・粉砕があれば「あり」。手入力と前回Doは、構造化された指定がなければ「なし」と読む。紙の処方QRに由来する処方（写し元を含む）とお薬手帳の読取りは指定できない。
- 中止は、同じ患者の有効な処方の `medication_changes` が対象行を `previous` で指す中止・休薬。確認待ちも含む。
- 通常版の参照は、前回Doの写し元と薬剤コードが一対一に対応する場合だけ残す。履歴からの複製は参照を残さず、次回は未設定になる。写し元が後から直されていて、写した時と同じ内容だと確かめられない場合も参照を残さない。
