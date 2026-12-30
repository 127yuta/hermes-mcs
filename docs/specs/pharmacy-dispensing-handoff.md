# 登録後の指図解決・確認先リンク・表示の世代ガード（#1881）

親 `#1792` の第 1 段。`mcs/homecare/pharmacy/pharmacy_dispensing_handoff.py` は、画面と DB に触れない読取専用の関数を提供する。画面への接続は `#1882`。

## 指図の解決（`resolve_instruction`）

入力は調剤ボードの応答（`items`・`more`）。患者と処方が一致する指図だけを数え、`focus_order_id` は読まない。渡すのは患者と処方だけで絞った先頭ページの応答。`status`・`step`・`due_on`・`active` で絞った応答は渡せない。応答に絞り込み条件が載らないため、隠れた指図があっても関数は気付けず、1 件に特定してしまう。登録結果が指図 ID を持つ場合だけ `order_id` で照合する。

`state` は次のいずれか。`resolved`（1 件に特定、`target` を返す）、`voided`（特定したが処方は取消済み、履歴確認用の `target`）、`choose`（候補が複数、`candidates` を返し自動で選ばない）、`incomplete`（続きのページがあり決められない）、`cancelled`（指図が取消済み）、`not_found`（見つからない。指図がないとは断定しない）、`read_failed`（一覧を読めなかった）。

どの状態でも `create_new` は `False`。受取が未結付の処方には、任意の `receipt_guidance`（`link_receipt`）を添える。

`receipts` には患者だけで絞った受取一覧の先頭ページを渡す。処方や訪問で絞った一覧と、未処理の受取一覧は渡せない。この処方に結んだ未取消の受取があれば案内しない。続きのページ（`more`）があるときは判定できないため、案内しない。結付の判定に処方の `received_at` は使わない。

## 指図詳細（`instruction_detail`）

権限の判定と薬剤師向け差分は `#1818` の `project_order_response` に任せる。薬剤師以外には指図の有無と状態だけを返し、根拠の内容で出力は変わらない。権限外は `None`。

確認先は `evidence["references"]` に渡す。各行は `kind`・`patient_id`・`prescription_id`・`prescription_version`・`instruction_version`・`target_key`・`dated_on` を持つ。照会は `inquiry_id`、別の処方は `source_prescription_id` と `source_prescription_version` を足す。

`kind` ごとの、行へ移れないときの `destination` は次のとおり。`on_hand`（A 手持ちと交付）は `residual`、`change_first`（B 変更初回）は `change_history`、`same_pack`（E 同包）は `pack_review`、`not_dispensed`（F 前回非交付）は `followup`、`period_unknown`（D 期間未確定）は `period_confirmation`、`inquiry`（照会の既存回答・反映先）は `inquiry`。

行へ移る（`destination` が `line`）のは、処方版・指示版・明細キーがすべて現行と一致する場合だけ。参照行の `prescription_id` が指図の処方と一致することも条件とする。一致しない参照行や `prescription_id` がない参照行は、版も使わない（`target` は `None`）。指図が `current_version`・`current_digest` を持つときは、渡した処方の版と内容がそれに一致することも必要になる。行リンクは移動先を示すだけなので、麻薬 PCA が未確認でも版が一致すれば行へ移る。確認状態は `review_required` のまま変わらない。行番号は `evidence["targets"]` の同じキーの行が 1 つだけで現行版のときに、そこから取る。指示版は処方の応答に含まれないため、呼出側が `instruction_version` で渡す（追加指示がなければ `None`、読めていなければ省略）。確かめられない参照があれば `reference_state` は `partial_unavailable`。

## 世代ガード（`display_stamp`・`check_display`）

`display_stamp` は指図詳細の応答から印を作り、指図と処方の版や内容が食い違う応答には `None` を返す。`check_display` は、後着応答、指図の切替、版・取消・根拠の更新、職員・ログイン・資格・閲覧範囲の変化、読取失敗のいずれでも `discard` を返す。

`session_key`（ログインを区別する値）、`evidence_version`（根拠を読み直すたびに変わり得る正の整数）、`generation`（表示世代）は呼出側が管理する。どの関数も入力と状態を変えず、確認・監査・タスクは完了しない。
