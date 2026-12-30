# 開始日を引き継いだ処方の登録確認（#1862）

[判定モジュール](../../mcs/homecare/pharmacy/pharmacy_period_confirmation_guard.py)は通常の登録確認1回で服用期間も確定できるかを判定する。データベースを読み書きせず、入力も変えない。API と保存処理への接続は[サーバーの接続](#サーバーの接続1863)に示す。画面はまだ接続していない。

## 確認を開くときの `review(request, origins, context, source=...)`
- `request` は既存の検査を通した新規登録の内容。患者ID、処方区分、明細、調剤グループ、混合、追加指示を含む `values` と `expected_patient_version`、照合条件などを含める。受付キーと期間確定の選択はまだ加えない。複製時だけ、照合した写し元の版を `source` に渡す。
- `origins` は明細順に1行1件。開始日の由来を `origin`、前回末を `previous_end`、根拠を `basis` に入れる。根拠には同じ日付でも照会回答や残薬の版の違いが分かる識別値を使う。日付は年月日、空欄は空のままとする。
- `context` は呼出元がその時点で確かめた操作者、権限、操作、編集状態。前回の期間確定や調製の結果は登録内容、権限、今回の選択に含めない。粉砕可否や麻薬の確認、適用日時は追加指示の複製規則で別に照合し、期間確定で代行しない。

| 判定 | 条件 |
| --- | --- |
| 通常登録 `can_register` | 新規（`operation=create`）で `state=ready`。有効な職員（`actor`、`active`）に `nonclinical_write` 以上の権限があり、閲覧専用（`read_only`）ではない。常駐時は本人がサインイン中。通常起動では職員を選択する。薬剤師の判断を含む場合は同時確定と同じ資格、権限、サインインが必要 |
| 同時確定 `can_confirm` | 通常登録の条件に加え、常駐（`resident`）で `staff_id` と操作者が一致し、`write_level=clinical_confirm` と薬剤師資格（`pharmacist`）がある。1行以上あり、全行に開始日がある |
| 初期選択 `initial_checked` | 同時確定でき、全行が手入力（`manual`）で、自動案を一度も使っていない（`auto_used=False`）と確認できる |

- 自動案（`auto`）、同日の打ち直し（`manual_retype_auto`）、前回の未確定期間を参考にした一括指定（`batch_reference`）、由来不明の下書き（`unknown_draft`）、消去（`cleared`）が1行でもあれば初期選択を外す。由来が欠けた行も不明として扱う。打ち直しや消去は `protected` で上書きから守る。自動案を使った後は全行を直しても `auto_used` を戻さない。
- 頓服・注射・外用を含め、開始日が空欄なら期間を未確定のまま登録できる。開始日や終了日を推定せず、一部の行だけを確定しない。[薬ごとの変更](pharmacy-medication-changes.md)の確認、変更理由との関連付け、撤回を含む場合は、期間を確定しなくても登録と再送に薬剤師の権限が必要になる。訂正と閲覧では新規登録も同時確定もしない。保存済みの処方に対する確定は従来の別操作で行う。
- `periods` は明細ごとに剤番号、開始と終了、前回末と根拠を示す。`previous_rps` は自動案と参考一括指定、`individual_rps` は手入力と打ち直しを剤ごとに数える。同じ剤に混在したら前回由来に1回だけ数える。空欄と由来不明はどちらにも数えない。

## 選択と失効
- 結果は確認中だけ保持し、下書きや別の処方に保存しない。`verb(checked)` は通常登録なら `register`、同時確定なら `register_and_confirm` を返す。確認を開いた時点では実行しない。承認時に同じ方法で最新の状態を取り、`decide(確認時, 実行時, checked=現在の選択, request_key=受付キー)` で照合する。選択は真偽値に限る。
- 日付の計算中、期限切れ、未解決の指示、一部だけの照会回答、編集への戻り、登録結果不明の間は `state` を `ready` にしない。編集への戻り、再読、回答の更新、残薬使用の取消、新たな中止、処方・患者・操作者・権限の変更ごとに、呼出元が正の整数 `generation` を進める。元の値に戻っても以前の選択は使えない。内容や条件の不一致、権限不足、不正な選択では `invalidated=True`、実行動詞なし、`confirm_periods=False` となる。未確定での登録に切り替えず、確認し直す。
- 明細と[追加指示](../../mcs/homecare/pharmacy/pharmacy_instructions.py)はプレビューと同じ規則で照合する。定期複製では指示がなくても明細を照合する。用量・用法の空欄の省略、明細や追加指示の分量の表記（`1` と `1.00`）、曜日や服用時点の並び順だけでは、複製を拒否せず、指示の再確認も求めない。調剤グループの `timings` の省略は空配列、混合の `ratio_text` の省略は空文字として扱う。指示の対象（薬、剤、調剤グループ、混合、処方全体）の構成や対象行の日数、開始、終了、由来、根拠が変わると `recheck_instructions=True` になる。対象外の薬の期間変更や調剤グループがあるだけでは再確認を求めない。

## 登録結果が分からないとき
新規登録を止め、`operation=resend` で `can_resend(承認結果, 元の本文, origins, context, elapsed_ms=経過ミリ秒, source=...)` を使う。再送時だけ、承認時の `ready` から `outcome_unknown` への遷移を認める。`ready` のままでも照合できる。受付キーがあり、0〜20時間以内で、本人・権限・世代・患者・処方・根拠・写し元・承認した原文が一致するときだけ再送できる。プレビューで同じ内容になる場合も、承認後に分量の表記や曜日の順序を変えて再送できない。未確定なら `confirm_periods` を省略し、確定を選んだ場合だけ `true` を含める。選択の変更や `false` の追加は認めない。受付番号の照合、権限の再検査、保存時の版確認やトランザクションは引き続き必要になる。

## サーバーの接続（#1863）
[接続モジュール](../../mcs/homecare/pharmacy/pharmacy_period_origins.py)は `prescription.preview` と `prescription.create` の取引内で、由来と権限を確かめて上の判定を呼ぶ。`period_origins` を送らない要求の扱いは変わらない。ただし [`carryover`](pharmacy-carryover-validation.md#登録と期間確定への接続) を送る要求には `period_origins` が必要になる。`period_context` か `expected_period_digest` だけを送る要求も拒否する。

### 画面が送る値
いずれも本文の直下に置く。`values` に入れると登録できない。

| 欄 | 内容 |
| --- | --- |
| `period_origins` | 明細順の `[{"origin": …}]`。欠けた行と未知の値は `unknown_draft` として扱う。明細より多い件数は拒否する |
| `period_context` | `{"generation": 正の整数, "auto_used": 真偽値}`。`auto_used` は `false` 以外を使用済みとする |
| `expected_patient_version` | 確認と登録の両方で送る。ないと通常登録もできない判定になる |
| `actor` | 通常起動では確認でも送る。サインイン中の確認で省くと本人とする |
| `expected_period_digest` | 登録で、確認が返した `period_review.digest` を送る |

`auto` を認めるのは、`carryover` で開始日を採用した行のうち、継続判定が同じ日付を自動の初期値にする行だけである。開始日を採用した行を `manual` と申告した要求は拒否する。引継ぎの対象でも、開始日を手で直した行は `manual` と申告できる。自動の行か `carryover` があれば、サーバーは `auto_used` を `true` にする。前回末と根拠は継続判定から入れ、画面の値は使わない。操作者、権限、資格はサーバーが確かめ、`operation` と `state` は `create` と `ready` に固定する。

### 画面が受け取る値
確認の応答に `period_review` が加わる。欄は `digest`、`can_register`、`can_confirm`、`initial_checked`、`previous_rps`、`individual_rps`、`periods` である。`periods` は明細順で、各行に `rp_no`、`started_on`、`ended_on`、`origin`、`previous_end`、`basis` が入る。

手帳との同時登録で、行の対応か別に登録する理由が決まらない間は、確認の `digest` が空になり、`period_review` も返さない。

応答の `digest` は期間の確認値を含む。登録は `expected_digest` が一致し、判定が選択した操作を認める場合だけ進む。世代、権限、根拠、内容のどれかが変われば登録全体を拒否し、未確定の登録には切り替えない。画面は確認の照会に `expected_digest` を含めない。サーバーはこの欄の有無で登録の要求を見分ける。再送は受付番号の控えで判定する。

### 保存と未対応
新規登録の作成監査 `period_origins` に `periods` を残す。処方の取得結果には含めない。移行はなく、この記録がない処方を読むときは由来を `unknown_draft` として扱う。保存済みの処方の期間確定は従来のままで、この記録を使わない。訂正の確認に `period_origins` を付けると拒否する。`prescription.update` はこの欄を読まずに無視する。

未対応の事項は次のとおり。

- 結果不明の再送を20時間以内に限る判定（`can_resend`）はサーバーに接続していない。再送は受付番号の控えの期限に従う。
