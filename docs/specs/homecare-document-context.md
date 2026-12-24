# 在宅文書の用途別コンテキストと根拠参照の契約（documents B01）

この文書は、在宅台帳の文書を生成するときの**用途の検証**と**根拠の固定**、**生成セッションの束縛**の正本である。実装の正本は `mcs/homecare/core/homecare_document_context.py` と、MCS の部屋の投稿を根拠として読む `mcs/homecare/core/homecare_document_rooms.py` で、ここに書く規則はコードが機械的に強制する。A02（種別・項目の契約、`homecare-document-contract.md`）の上に乗るが、この契約自体は保存先のDB・API・画面を持たない。セッションの永続化と生成への配線は B02（共通文書生成パイプライン）が行う。

## 用語

- **用途（context request）**: 生成しようとする文書1件の指定。患者・文書種別（`kind`）・版（`version`）に、任意で訪問（`visit_id`）・期間（`period`、ISO 日付の inclusive な両端）・提供先（`recipient`）を添える。
- **提供先（recipient）**: 文書の届け先。関係事業所（`organization_id`）と任意でその担当者（`contact_id`）。`relation` を挙げたときは、患者と事業所の結びつきがその関係でなければ拒む。
- **根拠の記述子（evidence source）**: 根拠の表の形の宣言。符号（`<module>.<name>`）・表・主キー・患者列・版列・確認状態の列・日付列を持つ。記述子はモジュールのコードが宣言するもので、要求の入力は混ぜない。core は core の表（この事業所の訪問 `core.visit`）だけを持ち、職種モジュールの表はそのモジュールのパイプラインが記述子を渡す。
- **根拠ピン（evidence pin）**: 根拠1行の固定。原本ID（`row_id`）・版・確認状態・観測時点（`observed_at`）・台帳の版（`ledger_version`、監査履歴の世代）を保持する。
- **生成セッション（generation session）**: 用途の検証を通した生成の単位。actor・対象（患者）・目的（種別・版）・入力 digest・期限に束縛し、生成の終了のときに出力 digest を加えて閉じる。
- **結びつきの世代（link generation）**: 患者の結びつき履歴の先頭（`homecare_links.history_heads`、初期の自動登録を含む行動履歴の最大 `link_id`）。結びつきの確認が古さの検出に使うものと同じ正本で、履歴は追記だけなので、先頭が変われば結びつきの追加・解除があったと分かる。

## 検証規則

用途の検証（`validate_request`）は、生成に入る前にすべて確かめる。拒否は入力値をエラーに含めない。

- 種別・版は文書契約（A02）で解決する。未知の種別（`unknown_document_kind`）・版（`unknown_version`）は契約の符号のまま拒む。
- 訪問はスキーマの `subjects` が `encounter` を許す種別に限り、期間は `period` を許す種別に限る（`unsupported_context`）。
- 患者は台帳に存在すること（`unknown_patient`）。起動の範囲（`allowed` は MCS 部屋の集合、`None` は事業所全体）に届くこと（`project_not_allowed`）。`homecare_scope.scope_patients` はフィルタであって認可ではないため、この契約が actor・範囲・結びつきを自ら検証する。
- actor は active な職員に限る（`unknown_actor`）。
- 期間は実在する日付の対で、終了は開始以降に限る（`invalid_period`）。
- 訪問は患者本人のものに限り（`unknown_visit`・`visit_other_patient`）、期間と併用するときは期間の内側に限る（`visit_outside_period`）。
- 提供先は存在し active な関係事業所に限り（`unknown_recipient`・`inactive_recipient`）、担当者はその事業所のものに限る。患者との現在の結びつき（`started_on` に達し `ended_on` を過ぎていないもの）が無ければ拒む（`unlinked_recipient`）。提供先に担当者があるときは、その結びつきの担当者が同じ人か未登録（NULL）でなければ、同じ事業所の中の担当交代とみなして同じく拒む。

## 根拠ピンの規則

生成が読んだ行は `pin_evidence` で1行ずつ固定する。読んだものを明示しなければ束縛できない形にすることで、必要最小限の取得を強制する。

- 別患者の行はピンに入らない（`evidence_other_patient`）。行が無ければ `evidence_missing`。
- 期間の文書では、日付列のある根拠は期間の内側の行に限る（`evidence_outside_period`）。
- 範囲外の患者の行は入らない（`project_not_allowed`）。
- 記述子の形が不正なもの（名前空間の無い符号・識別子でない表や列の名）は拒む（`invalid_evidence_source`）。
- 同じ行の重複は1つに丸め、観測は新しいものに更新する。
- 日付列を持つ根拠で日付が分からない行は、期間の内側とみなさない（`evidence_outside_period`）。
- 入力 digest（`input_digest`）は患者・目的・訪問/期間・提供先と、ピンの原本ID・版・確認状態の正準な写し。ピンの順序は結果に影響しない（集合として束縛する）。

## MCS の部屋の投稿

患者の部屋の投稿は `read_posts` で読み、使ったものだけを `pin_post` で固定する。原本DBは読むだけで、本文は台帳にもセッションにも保存しない。

- 期間の文書はその期間の内側だけを読む。ほかの文書は期間（`period`）を渡さなければ読めない（`invalid_period`）。日の区切りは日本時間で数える。
- 1回に返すのは新しい順に200件（`POST_LIMIT`）までで、並びは古い順。残りがあるときは `truncated` で示す。
- 同じ文の別の報告はまとめず、投稿IDごとに返す。
- 投稿者の所属（`origin`）は、自事業所の名簿にある投稿者を `own`、名簿にない投稿者を `other` とする。名簿か投稿者のIDがなければ `unknown` とし、事業所名の文字列からは推測しない。
- 部屋の状態（`rooms`）は次の4つ。投稿を返すのは `read` だけで、ほかは理由だけを返す。
  - `read`: 今この患者1人に結びつく部屋。取得の欠けが記録に残っていれば `gap` が真になる。過去の投稿や返信の取得が終わっていないとき、確かめた範囲（`verified_until`）より後ろに投稿があるとき、既読化や停止の後に届いた投稿の追いかけ取得が終わっていないとき、最新側の取得が失敗で止まったときが当たる。最新側の定期の確認が順番を待っているだけなら、欠けとしない。失敗の記録は、後の収集で範囲を確かめ直しても残ることがある。そのため、欠けが解消した後も `gap` が真のままになり得る。
  - `patient_unconfirmed`: 施設の共有の部屋。投稿だけでは誰の話か決まらない。
  - `unavailable`: 結びつきの確認待ち・保管済み・閲覧できない部屋と、同じカルテの部屋のうちほかの患者に結びついているもの。
  - `unlinked_pair`: 同じカルテのもう一方の部屋で、まだどの患者にも結びついていないもの。保管済み・閲覧できない部屋は `unavailable` になる。
- 閲覧範囲の外の部屋は、数（`hidden_rooms`）だけを返す。
- 本文が未取得の投稿は `acquired` が偽で、本文は空。投稿日時の分からない投稿は一覧に入れず、数（`undated`）で返す。
- 添付は中身を読まず、件数（`attachments`）と、手元に無いものの件数（`attachments_missing`）を返す。
- 上のどれかで読めていないものがあれば、全体の `has_gaps` が真になる。偽でも、全部読めた証明にはならない。投稿の無い期間を確かめ終えた記録が原本DBに無いためである。どちらの場合も、投稿に無いことを「無かった」と書いてはならない。
- 改訂番号や取得の記録を持たない古い写しは読まない（`source_snapshot_unsupported`）。

固定した投稿の符号は `core.room_post`、版は投稿の改訂番号である。固定と再検証のたびに、部屋の結びつきと閲覧範囲も確かめる。

- 読んだ後に編集された投稿と、添付が増減・差し替えになった投稿は固定できない（`evidence_corrected`）。固定した後の編集も、再検証で同じ符号になる。削除された投稿は `evidence_missing`。
- 本文が未取得のもの、照合値の無い旧い投稿は固定できない（`evidence_not_acquired`）。
- 共有の部屋の投稿は `evidence_patient_unconfirmed`、結びつきの無い部屋と保留中の部屋の投稿は `evidence_room_unavailable`、閲覧範囲の外の部屋の投稿は `project_not_allowed` で拒む。

## 再検証の区別

`revalidate_pin` はピンの写しと現在の行を見比べ、3つを区別する。内容は保存せず、版と確認状態だけで確かめる（#664 の候補の非永続化と両立する）。

- **unchanged**: 観測時と同じ版・同じ確認状態。
- **corrected（訂正済み）**: 版か確認状態が変わっている。
- **missing**: 行が消えたか最初から無い。

部屋の投稿は、結びつきや範囲が変わって読めなくなると、3つのどれでもなく上の符号で拒む。

## 生成セッションの束縛

- セッションは `open_session` が用途の検証をすべて通してから開く。期限は生成の開始から終了までの幅で、8時間（`SESSION_TTL`）を超える束縛は作らない（`invalid_context`）。生成の流れ（B02）はこの幅を15分に取り、終了した束縛を下書きに写したあとは期限を見ない（`homecare-document-pipeline.md`）。
- 束縛の点検（`inspect_session`）は問題の符号の並びを返し、空なら束縛は保たれている。生成の終了と下書きの読取り（B02）が使い、確定（B04、`homecare-document-lifecycle.md`）も確定の前に使う。`verify_session` は問題があれば最初の符号で拒否し、`close_session` は検証を通ったセッションだけを出力 digest で閉じる。
- 点検で区別するもの: 閉じ済み（`session_closed`）・期限切れ（`session_expired`）・結びつきの変更（`link_changed`）・対象の訪問の変更（`visit_changed`。中止や日付の変更を含む。根拠の読み手が `covers_visit` を持ち、その読み手で文書の訪問を固定してある束縛では、訪問の版が進んだだけでは出さない。書面に関わる変化は、その読み手の内容の違い（`evidence_corrected`）として出る）・範囲外（`project_not_allowed`）・actor の失効（`unknown_actor`）・提供先の結びつきの変化（`unlinked_recipient` 等、開くときと同じ検証の符号）・根拠の訂正（`evidence_corrected`）と消失（`evidence_missing`）・根拠の持ち主の変化（`evidence_other_patient`）。部屋の投稿では、共有の部屋（`evidence_patient_unconfirmed`）・使えない部屋（`evidence_room_unavailable`）・未取得（`evidence_not_acquired`）・古い写し（`source_snapshot_unsupported`）も区別する。
- ピンに現れた符号の記述子が点検に渡されなければ `unknown_evidence_source` として明示する（黙って通さない）。
- 出力の digest（`digest_output`）は、確定（B04）が同じ計算をできるよう、文字列は utf-8 のまま、辞書・リストは正準な JSON にしてから求める。計算できない値は拒む（`invalid_output`）。

## 非目標

- セッションの永続化・生成の実行・確定（B02・B04）、共通エディタ（C 系列）、修正フィードバック（D 系列）はこの契約の範囲外。
- 施設の共有の部屋の投稿を、入居者1人の話として根拠にすること。
- 他の事業所の訪問（`external_visits`）など患者を直接持たない行の患者への解決は後の課題。初期の記述子は患者列を直接持つ表に限る。
- この契約だけでは実行時の挙動は変わらない。使うのは生成の流れ（B02）と確定（B04）で、それを呼ぶ経路は `homecare-document-lifecycle.md` の「API の経路」に挙げる。
