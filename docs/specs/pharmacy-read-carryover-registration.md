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

## 登録時の照合

`pharmacy_read_carryover_registration.py` は登録と同じ取引で、患者、処方元、前回の版、薬と時点、指示、原本、保護範囲を再照合する。前回だけの包装や包外、今回の未解決の原指示は自動で引き継がない。包外は、反映された理由と備考の一致を確認してから、計算用の複製で反映前の候補を求め直す。

不一致なら `InvalidFields` で登録を止める。採用内容の不一致は `read_carryover`、読取の未解決範囲は `carryover`、形式の不備は該当欄を返す。作成監査には比較元の処方と版、入口、照合値、採用内容、薬ごとの行対応を残す。読取の一時番号と原文は残さない。残薬による非交付確認（#1856）には接続しない。
