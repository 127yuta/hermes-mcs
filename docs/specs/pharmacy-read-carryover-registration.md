# 読取り・手入力で前回の調剤案を採用するときの照合（#1874）

処方せんQR・電子お薬手帳QR・手入力で新しい定期処方を登録するとき、比較に使った前回処方と、今回の下書きの両方に採用内容が一致するかを確かめる。前回Doの写しや訂正には使えない。

## 要求

`prescription.preview` と `prescription.create` で、`values` と同じ階層に `read_carryover` を置く。

| 欄 | 内容 |
| --- | --- |
| `entry_route` | `manual`・`paper_qr`・`techo_qr`。紙・手帳にはそれぞれ `rx`・`techo` の検証済み `read` が必要。手入力に `paper_origin` があれば自動案は使わない |
| `previous` | 画面の比較元の `prescription_id` と `version`。別の処方は選べない |
| `protected` | 今回の行番号をキーにした原本・手入力・明示消去の範囲。例は `{"1":{"packing":{"morning":"cleared"}}}` |
| `line_matches` | 任意。前回と今回の通し番号 `previous_position` と `position` の組の配列。申告で曖昧な対応は解消できない |

1. まず候補だけを照会する。応答の `read_carryover` に候補、比較、衝突、保留、未解決項目と `candidate_digest` が入る。比較元がなければ照合値は空で、採用はできない。
2. 採用する候補を下書きに反映し、同じ照合値と `adopted` を付けて再度照会する。`proposals` の `prep_groups`・`pack_exclusions`・`processing_candidates` から、採用分だけを同名の配列にそのまま入れる。加工は前回の群全体と時点をそろえ、今回の適否判断と承認を省かない。
3. 採用時は期間の由来を `period_origins` と `period_context` に、患者の版を `expected_patient_version` に指定する。通常の確認値 `expected_digest` と受付キー `request_key` で登録する。採用しないときは `read_carryover` を外して通常の手順を使える。

### 自局の調剤資料も一緒に登録する場合

薬剤師が同じ電子お薬手帳QRから処方と調剤資料を登録する場合は、`read.id` と `dispensing_link.read_id` に同じ番号を指定する。薬の対応（`pairs`）を選ぶ前でも、`read_carryover.preview` を `true` にすると調剤案を確認できる。`regular_starts: true` も指定すると開始日案が加わる。

開始日案を選んだ後は `preview` を外し、`carryover`、`period_origins` と `read_carryover` の採用内容を送る。`entry_summary` を求めたときは、前回処方の版、対象薬、日付、調剤案の照合値を確認し、[服用開始日の要約](pharmacy-entry-summary.md)にだけ使う。薬の対応や、同日の別処方がある場合の登録方法を選ぶまでは `period_review` を返さない。

この時点では登録用の `digest` は空で、候補の照合値だけでは登録できない。薬の対応を選び、同日の別処方があれば登録方法も指定する。採用した内容を含めて再度照会する。登録にはその応答の `digest` を使う。別の電子お薬手帳QRの番号には差し替えられない。

## 開始日と調剤方法を別々に選ぶ

新しい定期処方で前回の続きから始める場合は、候補の照会に `regular_starts: true` を加える。応答の `regular_starts.lines` に剤ごとの理由、`regular_starts.carryover` に採用できる期間が入る。手帳の調剤日だけでは開始日を決めない。

| 採用する内容 | 登録前の確認と登録に渡す値 |
| --- | --- |
| 調剤方法だけ | `read_carryover` に照合値と採用分の `adopted` を指定する |
| 日付だけ | 同じ照合値に `adopted: {}` を組み合わせ、採用する `carryover` を添える |
| 両方 | 調剤方法の採用分と日付の `carryover` を一緒に渡す |

日付を採用するときは、対象行の開始日と終了日を下書きに入れ、`period_origins` の由来を `auto` にする。照合した自動の日付だけを調剤案の比較から外す。採用の確認では `preview` を外す。期間確定の初期値はオフで、採用しても前回Doには切り替わらない。

手直しや明示消去の後に自動案を残すときは、下書きを複製して候補を取り直す。複製では、自動採用を続ける行だけ開始日と終了日を空欄に戻し、由来を `unknown_draft` にする。手で直した日付と消去の印は残す。照会には `carryover`、採用分、古い照合値を付けない。残す日付と調剤方法が新しい候補に一致することを確かめ、採用分と新しい照合値を送る。

この表は `read_carryover` を使う場合の指定方法を示す。手入力と電子お薬手帳QRで、日付だけを従来の `carryover` で照合する経路も残る。その場合は前回の確定期間と対象行を照合し、調剤案の照合値は使わない。調剤資料を同時に登録する場合、この経路で採用した日付は登録方法と薬の対応が決まるまで未決とする。

## 登録時の照合

`pharmacy_read_carryover_registration.py` は登録と同じ取引で、患者、処方元、前回の版、薬と時点、指示、原本、保護範囲を再照合する。前回だけの包装や包外、今回の未解決の原指示は自動で引き継がない。包外は、反映された理由と備考の一致を確認してから、計算用の複製で反映前の候補を求め直す。

不一致なら `InvalidFields` で登録を止める。採用内容の不一致は `read_carryover`、読取の未解決範囲は `carryover`、形式の不備は該当欄を返す。作成監査には比較元の処方と版、入口、照合値、採用内容、薬ごとの行対応を残す。読取の一時番号と原文は残さない。残薬による非交付の確認（#1856）は比較画面に表示する。調整の確認結果は、包装や服用期間を引き継ぐ根拠には使わない。

## 復旧用の版で前回の提案を止めるとき

`pharmacy_read_carryover_registration.RECOVERY` は通常 `False` で、画面からは変更できない。復旧用の版で `True` にすると、薬局モジュールが有効なときだけ `hc/meta` の `module_recovery.pharmacy` に `read_carryover` が入る。「今回だけの包装」の停止は [別に指定する](pharmacy-onetime-packaging.md)。

- 新たに案を求めると、`read_carryover.disabled` が `true`、`candidate_digest` が `null` になり、調剤方法と開始日の候補は空になる。
- 切り替え前の照合値や採用内容、自動で引き継いだ期間があると、確認と登録のどちらも `InvalidFields` の `read_carryover.disabled` で止まる。画面では自動で採用した分だけを取り除く。原本と手で直した内容は残す。
- 手入力や前回Doは引き続き使える。登録済みの要求を同じ受付キーと内容で再送すると、保存済みの結果を返す。
