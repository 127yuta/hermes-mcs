# 読取り・手入力の前回調剤案採用の登録照合（#1874）

`mcs/homecare/pharmacy/pharmacy_read_carryover_registration.py` は、紙 QR・手帳 QR・手入力で新規の定期処方を登録するとき、前回調剤構成案の採用だけを同じ取引で再照合する。処方・調剤作業・追加指示・前回 Do 写しは作らず、監査に残す根拠以外を書かない。

## 要求

`prescription.preview` と `prescription.create` の `values` と同じ階層に `read_carryover` を置く。`entry_route` は `manual`・`paper_qr`・`techo_qr`、`previous` は前回処方の `prescription_id` と `version` とする。手入力では検証済み `read` がなく、紙・手帳ではそれぞれ `rx`・`techo` の検証済み `read` が必要である。前回 Do への転換、訂正、定期以外、別の写し元を持つ登録では受け付けない。

preview では候補・比較・衝突・保留・未解決検査と `candidate_digest` を返す。実採用では `adopted.prep_groups`・`adopted.pack_exclusions`・`adopted.processing_candidates` に、preview で返った候補の対象をそのまま入れ、同じ `candidate_digest` を返す。`line_matches` と `protected` は preview と実採用で同じ値にする。

## 再照合

サーバーは同じ取引で前回処方を読み直し、患者・処方元系列・版・行対応・包装と追加指示の署名相当・服用時点・原本の条件を含む候補照合値を作る。候補の算出には検証済みの `read` を `pharmacy_read_carryover_plan.plan_read_carryover` へ渡す。採用内容は最新候補に含まれること、今回の下書きに同じ包装・包外・加工が書かれていることを確かめる。`pharmacy_read_session.verify_carryover` には採用した群と包外だけを渡し、未採用の候補は検査しない。保護対象を含む採用、候補にない値、下書きへ反映していない採用、照合値の不一致は `InvalidFields(["read_carryover"])` で拒否する。

登録が通った場合だけ、作成監査の `read_carryover` に前回処方 ID・版・入口・候補照合値・採用内容・読取条件を残す。既存の期間引継ぎ、手入力、未採用の登録へは影響しない。`#1856` の残薬非交付確認には接続しない。
