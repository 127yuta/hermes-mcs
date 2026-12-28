# 在宅文書の確定・訂正・出力・提供の契約（documents B04）

この文書は在宅台帳の文書について、**確定・訂正・取り下げ**と**出力・提供の記録**の正本である。実装の正本は次の3つで、ここに書く規則はコードが機械的に強制する。

- `mcs/homecare/core/homecare_document_lifecycle.py`（確定・訂正・取り下げ）
- `mcs/homecare/core/homecare_document_delivery.py`（出力と提供の記録）
- `mcs/homecare/core/homecare_documents.py`（読取りと digest）

下書きの保存と生成（B02、`homecare-document-pipeline.md`）と、候補の検査（B03、`homecare-document-checks.md`）を前提にする。

ここに書く操作と読取りを呼ぶ経路は「API の経路」に挙げる。共通エディター（C02、`mcs/views/local_chat/document_editor.js`）と文書の紙面（`document_paper.js`）は、読取りの応答に基づいて保存済みの内容を表示する。入力中のプレビューは確定版や出力の記録と区別する。

患者の文書一覧（`patient_documents.js`）は、患者の「作成した文書」や訪問記録の「この訪問の文書」に、その患者や訪問の文書を並べる。訪問か期間（最初の日と最後の日）を指定すると、その対象の文書だけを表示する。選んだ1件は、職種が専用ページ（`documentKinds[種別].workspace`）を登録していればそのページで、それ以外は一覧の下の共通エディターで開く。

文書の種別と作成の経路は職種のモジュールが登録する。共通の一覧から新規作成できるのは、種別が有効で、`hc.meta.open_documents` に含まれ、`documentKinds[種別].open` が登録されているときに限る。指定した対象が種別の `document_subjects` に無ければ（訪問は `encounter`、期間は `period`）、作成の入口を出さない。画面は指定した期間をそのまま開く処理に渡し、期間の正否は `validate_request` が決める。

薬局の[訪問の報告書](pharmacy-visit-report.md)（`pharmacy.visit_report`）には、患者ごとに「報告書」のページが1つある。訪問中の画面、確定した訪問記録、患者の「書類」、検索結果からも同じページを開く。文書一覧には「報告書を開く」を出し、一覧の中に別の作成欄は設けない。専用ページでは従来の報告番号（`report_id`）と文書番号（`document_id`）を区別し、保存済みの報告を元の様式で開く。

事業所の設定 `pharmacy.report.document_form`（既定は無効）は、新規作成時の入力欄と保存する様式を決める。有効なときだけ `pharmacy/visit-report.prepare` で新しい様式の文書を作る。無効のときは従来の様式で作る。設定を切り替えても、既存の本文、宛先、確定版、提供の記録は変えない。

文書の一覧から1件を開くときは、患者・文書の番号、種別、様式の版、訪問、期間、宛先を一覧と照合する。報告状況から開くときは、先に訪問、宛先の事業所・担当者・関係が一覧と合うことも確かめる。表示範囲を切り替えようとして取り消した場合も、切り替え前の応答で文書を開かない。対象の宣言がない旧版では、患者や訪問からの作成は従来どおりで、期間を指定した作成は認めない。

入力中の内容は、職員・対象・版ごとにサーバーのメモリに最長2時間だけ一時保存する。復元しただけでは台帳の文書は変わらない。「変更を保存」を押すと台帳に反映する。「元の記録」で付けた「見比べ済み」の印は画面上の目印で、台帳への保存や文書の確定には使わない。その欄を編集すると印が外れる。文書を開き直したときも印は引き継がない。根拠に変更がある欄や根拠を確認できない欄には印を付けられない。候補は人が選んで保存するまで文書に反映しない。

## 保存するもの

| 保存先 | 持つもの | 分類 |
| --- | --- | --- |
| `document_versions` | 確定版。確定のたびに1行を足す | 追記のみ（UPDATE と DELETE は trigger が拒む） |
| `document_provisions` | 確定版を提供先へ渡した事実の記録と、その打ち消し | 追記のみ（同上） |
| `document_feedback` | 推論の候補を人がどう扱ったかの記録。文面は持たない（`homecare-document-feedback.md`） | 追記のみ（同上） |
| `documents.correction_reason` | 訂正の理由。訂正を始めてから次の版を確定するまで持つ | 文書の行の列 |

出力の記録は台帳のほかの出力と同じ `output_events` に残す。

持ち出し用の暗号化バックアップの確認・復元では、`document_versions` と `document_provisions` の行数も目録と照合する（`homecare_tables.py` の `BACKUP_TABLES`）。古い確定版や打ち消しの行が欠けても、最新の確定版の読取りでは気づけないためである。下書きを持つ `documents` の件数は照合しない。ローカルのバックアップの確認・復元では、どの表の件数も照合しない。

### 確定版が固定するもの

| 列 | 固定するもの |
| --- | --- |
| `values_json` | 項目の値。確定した下書きの値そのもの |
| `schema_version` | 様式の版。読むときはこの版のスキーマで読む |
| `header_json` | 見出しの表示名。患者の氏名・生年月日・性別・郵便番号・住所・電話番号、事業所の名前・住所・電話番号・FAX番号、提供先の事業所の名前・担当者の名前と役割。種別の作り手が見出しの関数を持てば、その値も入る |
| `binding_json` | 根拠の版。生成が固定した根拠の原本ID・版・確認状態（B01 の束縛）。生成していない文書では空 |
| `digest` | 上の4つと文書の用途（文書ID・種別・患者・訪問・期間・提供先）・確定版の番号・訂正の理由の digest |

- 確定版は直さない。訂正は同じ文書の次の版になり、前の版は残る。
- 紙面は確定版の行と様式の版だけから作る。台帳の今の値を混ぜない。
- 紙面の1ページ目の頭は題・宛先と確定した日・事業所・患者の順に、見出しの値だけで組む。確定した日は確定版の `confirmed_at`（日本時間の日付）で、下書き・訂正中・確定する内容の確認では日付を出さない。種別だけの見出しの行は、画面の種別の登録（`documentKinds[種別].paper`）が置き場所（事業所の下・患者の下・本文の後）ごとに返し、共通の紙面は `drafter` の中身を読まない。各ページで繰り返すのは患者の氏名・文書番号・版の1行だけである。
- 書面に出す名前と注記は、項目にせず見出しに入れ、確定のときに固定する。どの種別にも入るもの（患者の氏名・生年月日・性別・住所・電話番号、事業所の名前と連絡先、提供先の名前）は core が作る。性別は患者の台帳の値（男性・女性）で、未登録なら「未登録」と出し、どちらかに決め込まない。事業所の連絡先は設定（`core.office.name`・`core.office.address`・`core.office.phone`・`core.office.fax`）から読み、未登録なら空になる。種別だけのもの（薬局の報告書の薬剤師名・担当のケアマネジャー・事業所の注記など）は、作り手の見出しの関数（`homecare-document-pipeline.md` の `header`）が返し、見出しの `drafter` に入る。作り手が無い（モジュールが無効な）ときの下書きは、その分なしで読める。
- 見出しは digest に入る。確定の前に見出しが変われば（設定や、患者の生年月日・性別・住所・電話番号の変更を含む）、画面が見た digest と合わずに `version_conflict` で止まる。見出しは文書の行と台帳だけから決め、操作者や今日の日付に依らない。
- 項目の表示名と並びは、種別と様式の版で決まる。登録済みの版の表示名は変えない（A02 の版の約束）。
- 確定版が持たないものを、後から今の値で埋めない。見出しに持つものが増えても、前の確定版では無いものとして読む。
- digest は確定した人と時刻を含まない。同じ内容なら、確定の前に画面へ返す digest と、確定版に残る digest は同じ値になる。
- 確定版を読むときは digest を計算し直す。合わない行は読ませない（`version_altered`）。最新の確定版を読む操作（`get`、番号を省いた `version`、確定、訂正の開始）は、文書の行が指す確定版が無いときも同じ符号で拒む。

この契約が足す監査（`document.confirm`・`document.correct`・`document.correct_cancel`・`document.retarget`・`document.withdraw`・`document.provided`）には、文書のID・状態・版・確定版の番号・担当者の番号・digest と、提供の記録の番号・方法・日付・打ち消した記録の番号だけを残す。項目の値・表示名・訂正の理由・備考は残さない。

## 操作と状態

| 操作 | 関数 | 状態の変化 | 残す記録 |
| --- | --- | --- | --- |
| 確定 | `confirm_tx` | `draft`→`confirmed`、`correcting`→`confirmed` | 確定版1行、候補の扱い（項目ごと）、監査 `document.confirm` |
| 訂正を始める | `start_correction_tx` | `confirmed`→`correcting` | 監査 `document.correct` |
| 訂正をやめる | `cancel_correction_tx` | `correcting`→`confirmed` | 監査 `document.correct_cancel` |
| 担当者を替える | `retarget_draft_tx` | 変わらない（`draft` のまま） | 監査 `document.retarget` |
| 取り下げ | `discard_tx` | `draft`→`discarded` | 監査 `document.withdraw` |
| 出力 | `output_tx` | 変わらない | `output_events` に1件 |
| 提供の記録 | `provide_tx` | 変わらない | 提供の記録1行、監査 `document.provided` |
| 提供の記録の打ち消し | `reverse_provision_tx` | 変わらない | 打ち消しの行、監査 `document.provided` |

どの操作も呼出し側の transaction の中で動き、在宅台帳だけに書く。ほかの DB への書込みは伴わない。ほかの DB の内容を根拠にする読み手（部屋の投稿）は、照合のときに読むだけである。監査・候補の扱いの記録・出力の記録のどれかを書けなければ、その操作の書込みはすべて取り消される。

状態を変える4つの操作と担当者の変更は文書の行の `version` を1つ進める。出力と提供の記録は進めない。

### どの操作も最初に確かめること

次の順に確かめる。台帳のほかの操作と共通の符号は、符号だけを持つ `ValueError` で返る。

1. 有効な職員の操作か（`actor_required`）
2. 文書があるか（`not_found`）
3. 患者が起動の範囲にあるか（`project_not_allowed`）
4. 種別のモジュールが有効か（`module_disabled`）。無効なモジュールの文書は読めるが、どの操作も受け付けない

その後に、画面が見た文書の版と今の版が同じかを確かめる（`version_conflict`）。打ち消しだけは版を取らない。

資格と役割を確かめるのは確定だけである。ほかの操作は有効な職員なら受け付ける。操作ごとに要るサインインの段階は、経路の宣言（`WRITES`）が決める（「API の経路」）。

例外の型は符号で決まる。

| 型 | 符号 |
| --- | --- |
| `ValueError`（符号だけ） | 上の4つ、`auth_required`、`not_qualified`、確定版や提供の記録が無いときの `not_found` |
| `Conflict`（状態の衝突） | `version_conflict`、下の表の符号、`already_provided`、`already_reversed`、`not_reversible` |
| `ContextError` | `recipient_required`、`version_altered`、`invalid_binding`、`drafter_unavailable`、B01 の符号 |
| `ContractError` | `item_not_allowed`、`invalid_instance`、`document_incomplete` |
| 入力エラー（`InvalidFields`） | 訂正の理由と、提供の記録の値。合わない項目の名前を持つ |

状態が合わないときの符号は次のとおりで、どれも状態の衝突（`Conflict`）の例外になる。

| 場面 | 符号 |
| --- | --- |
| 確定済み・取り下げ済みの文書を確定する | `document_not_editable` |
| `confirmed` でない文書（訂正中を含む）の訂正を始める | `not_confirmed` |
| 訂正中でない文書の訂正をやめる | `not_correcting` |
| 一度確定した文書（`confirmed`・`correcting`）を取り下げる | `already_confirmed` |
| 取り下げ済みの文書を取り下げる | `document_not_editable` |

## 確定

`confirm_tx` は、画面が見た下書きの版（`expected_version`）と digest（`expected_digest`）を受け取る。最初の確認の後、次の順に確かめる。

| 順 | 確かめること | 拒否の符号 |
| --- | --- | --- |
| 1 | 確定する人。種別が資格か役割を宣言していれば、サインインした職員の操作であること（`clinical_confirm`）、その資格を持つこと、その患者のケアチームで今その役割に就いていること | `auth_required`、`not_qualified` |
| 2 | 同じ確定の再送でないか（下の「同じ操作の再送」） | — |
| 3 | 下書きの版 | `version_conflict` |
| 4 | 状態が `draft` か `correcting` か | `document_not_editable` |
| 5 | digest が、今の下書きと見出しの表示名から計算した値と同じか | `version_conflict` |
| 6 | 用途が今も成り立つか（患者・訪問・期間・提供先の有効と結びつき。B01 の `validate_request`） | B01 の符号（`unlinked_recipient` など） |
| 7 | 下書きの束縛が台帳と合うか（B02 の `binding_problems`。確定する人を職員として確かめる）。作り手が読んだ人の選択が今の下書きと同じか。生成に使った表し方が今も効いているか | 最初の問題の符号（`visit_changed`・`evidence_corrected`・`selection_changed`・`adaptation_changed` など） |
| 8 | `rule` の値が、束縛の出力 digest と合うか。束縛の無い下書きが `rule` の値を持たないか | `invalid_binding` |
| 9 | 下書きの値が、提供先の関係の組にある項目だけで、様式の版の型に合うか | `item_not_allowed`、`invalid_instance` |
| 10 | 必須の項目が埋まっているか | `document_incomplete` |
| 11 | 見出しの `drafter.confirmation_notice` に確認事項がある場合、その文書の digest と `expected_notice` が一致するか | `check_required` |

- 資格と役割のどちらも宣言していない種別は、有効な職員なら確定できる。
- 必須の検査が見るのは、その文書が持てる項目（提供先の関係の組）の中の必須だけである。組の外にある必須の項目はその文書では問わない。`document_incomplete` は未記入の項目の名前を詳細に持つ。
- 9 の拒否は保存を通った下書きでは起きない。保存（B02）は組の外の項目と型の合わない値を受け付けないからである。`item_not_allowed` は符号だけを持ち、`invalid_instance` は型の合わない項目の名前を詳細に持つことがある。どちらも値は持たない。
- 8 は整合の確認である。束縛は下書きと同じ行にあるので、行を書き換えられる相手への備えにはならない。`rule` の値と束縛が別々に入れ替わる誤りを見つける。
- 7 と 8 の拒否は生成をやり直すと直る（人が書いた項目は残る）。ただし 7 の符号が `drafter_unavailable`（種別の作り手が無い）のときは、生成の開始も同じ符号で拒むので、作り手が戻るまで直らない。6 の拒否も生成をやり直しても直らない。生成の開始も同じ検証で拒むからである。台帳の側（提供先との結びつき、訪問など）が用途に合うまで確定できない。

通ると、確定版を1行足し、候補を返した生成があれば候補の扱いも記録する（`homecare-document-feedback.md`）。番号は文書ごとに1から増える。文書の行は `confirmed` になり、下書きと束縛と訂正の理由を持たなくなる。

確定と生成が重なったときは、確定が先に通る。文書が `confirmed` の間に届いた生成の結果は `document_not_editable` で捨てられる（B02）。その後に訂正を始めた場合の扱いは次の節に書く。

## 訂正

- 担当者を替える（`retarget_draft_tx`）: まだ確定していない下書き（`draft`）だけが対象で、ほかは `document_not_editable`。同じ事業所・関係のまま、担当者を今の結びつきの担当者に替える。手動で採用した引用が残っていれば、`version_conflict` で宛先の変更を拒む。新しい宛先は開くときと同じ検証で確かめる。人が書いた項目は残し、束縛を外して根拠を作り直させる。動いている生成は無効にし、版を1つ進めて監査（`document.retarget`。担当者の番号だけ）を書く。
- 始める（`start_correction_tx`）: 文書の版、状態、用途（確定と同じ検査。担当の交代などで今の提供先でなくなった文書は `unlinked_recipient` で拒み、訂正を始めない）、理由の順に確かめる。理由は1〜200文字で（合わなければ `reason` の入力エラー）、前後の空白を除いて残す。最新の確定版の値と束縛を下書きへ写し、状態を `correcting` にする。確定版は残り、読むことも出力することもできる。その文書で動いている生成は無効にする（束縛は `stale`）。確定の前や、やめた訂正の中で始めた生成の結果が後から届いても、新しい訂正の下書きには入らない（`session_closed`）。根拠を読んでいる途中で束縛をまだ保存していない生成は、保存の時点で `version_conflict` で拒まれる（B02）。
- 直す: 下書きの保存と生成は `draft` のときと同じに動く（B02）。写した束縛は確定のときの根拠を指すので、その後に元の記録が訂正されていれば `evidence_corrected`、文書の対象の訪問が変わっていれば `visit_changed` が出る。直すには生成をやり直す。
- 確定する（`confirm_tx`）: 次の番号の確定版ができ、訂正の理由はその版に残る。2版目からの確定版は必ず理由を持つ。
- やめる（`cancel_correction_tx`）: 訂正の下書きを捨てて `confirmed` へ戻る。確定版は増えない。

訂正の理由は自由記述なので、監査には入れない。文書の行と確定版に残る。

訪問も期間もない文書は用途ごとに `draft` を1件に限る（B02）。`correcting` はこの数に入らないので、訂正中の文書があっても、同じ用途の新しい下書きを開ける。訂正は確定した文書を直す操作で、新しい下書きは別の文書である。

## 取り下げ

`discard_tx` は、一度も確定していない下書きだけを `discarded` にする。元へは戻せない。取り下げた下書きの値は消さずに残り、読める。訪問か期間のある文書は取り下げると同じ用途の新しい文書を開ける（B02）。

## 出力

`output_tx` は確定版を紙面へ出す前に呼ぶ。確かめるのは、文書の版（`expected_version`）、確定版があること（`not_found`）、digest（`expected_digest`。違えば `version_conflict`）、確定版の値が提供先の関係の組にある項目だけであること（`item_not_allowed`）である。通ると出力の記録を1件書き、確定版（`version` と同じ形）に出力の記録の番号（`output_id`）を足して返す。

- 出力できるのは確定版だけである。下書きの紙面への出力はこの契約に含めない。
- 描画はしない。画面は返した値の `form`（種別と様式の版の表示名と並び）で紙面を組む（`document_paper.js`）。
- 1通ずつの出力では前の版も指定できる。前の版でも、引用の利用許可が失効していれば出力できない。一括出力は訂正中の文書と旧版を受け付けない。返す値の `current` で、最新の確定版かどうかが分かる。
- 出力の記録は `report` が `document`、`format` が `print` で、範囲に文書ID・確定版の番号・患者・種別・digest を持つ。項目の値は持たない。
- 元の記録に訂正があれば出力前に確認を求める。確定版の値は変えない。別の患者の根拠、閲覧範囲外の記録、無効な提供先は確認しても出力できない。
- `document-review` は指摘、対象外の日付の数、お知らせ、点検表の版と確認用の digest を返す。指摘がなければ成功の文言を出さず、そのまま出力できる。
  画面は確定版を開いたときと印刷直前に、その版の点検結果を読む。読めないときは印刷を進めず、読み直しを案内する。
  印刷の確認画面で種類ごとの確認と点検表の回答をまとめて受け取る。回答は次の印刷に引き継がない。指摘と回答は紙面には載せない。
- 画面からは指摘がないときも `document.output` と一括出力の各文書に `expected_check`（確認用の digest）を渡す。指摘があれば個別の出力で `checked` も渡す。
  kinds は確認した種類の配列、rows は必須事項の行の符号と回答の組。出力と同じ取引内で再計算し、
  内容が変われば version_conflict、確認が足りなければ check_required で拒む。
  出力記録の `check` には照合規則の版、種類別件数、確認した種類、点検表の版、適用した行の符号と版、行ごとの回答の符号を残す。
- ブラウザで要求キーを作れる場合、印刷の確認ごとに日時付きの `request_key` を付ける。同じキーの同じ要求が再び届いても新たに記録しない。
  受領記録には文面を写さず、出力番号を残す。記録済みの要求には `output_already_recorded` を返し、同じ紙面は返さない。
  受領記録の保存期間は24時間。期限切れのキーは再利用できない。通信が途切れたら画面を更新し、必要に応じて改めて印刷を確認する。
  印刷画面を開いても印刷やPDF保存の成否は分からない。提供と薬歴への転記は別々に人が記録する。

## 提供の記録

`provide_tx` は、確定版を提供先へ渡した事実を1件残す。送信も既読化もしない。

- 確かめる順は、文書の版、提供先のある文書であること（`recipient_required`）、確定版があること（`not_found`）、入力の値である。
- 値は、方法（`hand` 手渡し・`fax` FAX・`mail` 郵送・`electronic` 電磁的方法・`other` その他）、渡した日（サイトの暦で今日まで）、備考（200文字まで）である。合わない値はその項目の名前を持つ入力エラーになる。この3つのほかの項目を含む入力は、`values` の入力エラーになる。
- 渡した確定版の番号を持つ。前の版への記録も残せる。読むときの `superseded` で後の版があるかどうかが、`reversed` で打ち消されたかどうかが分かる。
- 誤りは `reverse_provision_tx` の打ち消しの行で直す。元の行は残る。打ち消しの行は元の行と同じ文書・版・方法・日付を持ち、備考は元の記録の番号を書いた定型の文になる。記録した人は打ち消した人である。打ち消しは1件につき1回で（`already_reversed`）、打ち消しの行は打ち消せない（`not_reversible`）。打ち消す記録が無ければ `not_found` になる。

## 同じ操作の再送

返事が届かずに同じ操作を送り直しても、記録は二重にならない。台帳共通の再送の控え（`homecare_write_requests`）は1日で消えるので使わず、操作ごとに台帳の記録そのもので見分ける。

| 操作 | 再送の扱い |
| --- | --- |
| 確定 | 最新の確定版が、同じ人・同じ下書きの版・同じ digest でできていれば、何も書かずに今の文書を返す |
| 提供の記録 | 打ち消していない記録に、同じ文書・版・方法・日付のものがあれば、足さない。人と備考も同じならその記録を返し、違えば `already_provided`（`Conflict`） |
| 訂正を始める・やめる、取り下げ | 状態を1回だけ変える。再送は `version_conflict` になり、台帳は変わらない |
| 打ち消し | 2回目は `already_reversed` になり、台帳は変わらない |
| 出力 | 呼ぶたびに1件の記録になる。出力の記録は、紙面を返した回数より少なくならない |

## 読取り

`get`（文書1件）は状態に応じて次を返す。

| 状態 | `values` と `evidence` | `header` | `digest` |
| --- | --- | --- | --- |
| `draft`・`correcting` | 下書き | 今の台帳の表示名 | 確定に渡す値 |
| `confirmed` | 最新の確定版 | 確定版が固定した表示名 | 確定版の値 |
| `discarded` | 残っている下書き | 今の台帳の表示名 | なし |

- `confirmed` は最新の確定版の要約（番号・digest・確定した人と時刻・理由）で、確定版が無ければ値を持たない（`None`）。`correction_reason` は訂正中の理由である。
- `problems` は、返した値の束縛を今の台帳と照合した結果である。確定した文書では、確定の後に変わったことを示すだけで、確定版は変わらない。
- `changed` は、返した値の束縛のうち、今の台帳と違う根拠の行（`[符号, 行ID]` の並び）である。画面はこれで、どの元の記録が変わったかを示せる。束縛を持たない文書では空、作り手が無い（モジュールが無効）ときと束縛が使えないときは確かめられないので `None` になる。読めなくなった根拠も変わったものに入る。`version` も同じ値を返す。
- `generated` は、返した値（下書きか、確定した文書では最新の確定版）が生成の束縛を持つかどうかである。患者の文書の一覧（`of_patient`）も同じ値を返す。
- 患者の文書一覧には、同じ患者の訪問に結び付いた文書に限り、訪問日（`visit_date`）と訪問の作成時刻（`visit_created_at`）が入る。該当する訪問がなければどちらも `null`。一覧や選んだ訪問を照合するための値で、文書を作った日時とは区別する。
- `missing` は、確定までに要る未記入の項目である。直せない状態（`confirmed`・`discarded`）では空になる。
- `form` は、返した値を読む様式の版の項目の定義（`homecare-document-contract.md` の「画面へ渡す項目の定義」）で、`items` と同じ項目を同じ順に持つ。確定した文書では確定版の様式の版で返す。後から新しい版を登録しても、前の版で確定した文書は前の版の表示名で返る。無効なモジュールの文書でも返す。digest には入らない。`version` と出力の応答も同じ `form` を持つ。
- `version` は確定版1件を、`versions` は確定版の一覧（値を含まない）を返す。どちらも、返す版の digest を確かめる。`version` は番号を省くと最新の確定版を返す。一度も確定していない文書と、指定した番号の確定版が無い文書では `not_found` になる。返す値の `status` と `version` は確定版のものでなく、文書の行の今の値である。
- `provisions` は提供の記録の一覧（古い順）を返す。打ち消した記録と打ち消しの行も含む。各行は渡した確定版の見出しの宛先（`recipient`。`confirmed_row` で照合した確定時の値。宛先がない場合や確定版の欠落・改変で照合できない場合は、行を残して `null`）を持つ。

### 訪問ごとの報告書の確認（薬局）

`pharmacy/report-status` は、`from` から `to` までに実施した訪問のうち、訪問記録が確定したものを返す。両端の日を含め、翌月の同じ日の前日まで指定できる。翌月に同じ日がなければ翌月末までとする。

`items` は報告書1通につき1行で、新旧どちらの報告書もない訪問にも1行を割り当てる。新様式は宛先の事業所番号と担当者番号を返す。出力した版のうち最も新しい版を `output_version` に、現在の確定版の有効な提供日を `provided_on` に示す。出力の記録だけでは印刷の成否は分からない。旧様式は提供の記録だけを調べ、宛先の名前が一致しても新様式とは別に扱う。

報告書が見つからない場合、下書きや訂正中の場合、または新様式の現在の確定版に出力と提供の少なくとも一方の記録が見つからない場合は、`message` に確認する内容を示す。`missing_visit_count` は、こうした行がある訪問と、宛先別に報告書が見つからない訪問を、重複を除いて数える。

日・月の一覧では、薬剤師が担当する訪問について、報告書の作成時と同じ条件で宛先を調べる。新旧どちらの様式でも報告書が見つからない宛先があれば、訪問の先頭行の `recipient_check` に選択理由の `reason` と宛先の種類の一覧 `missing` を返す。緊急の訪問などで宛先を決められない場合は、`missing` を空にする。月の画面では、宛先の判断が必要なだけの訪問も確認件数に含める。ほかの宛先の文書番号や出力・提供・転記の記録を流用しない。起動の範囲外の患者は、行にも件数にも含めない。

担当などの範囲を選んだときは、起動の範囲と選択した範囲の両方に含まれる患者だけを返す。訪問記録ごとに、現在の版を薬歴へ写した印の有無を `chart_copied` に、打ち消されていない最新の印の日付を `chart_copied_on` に示す。印の表がない台帳では両方とも `null` を返す。

新様式で報告書を確定し、台帳に転記を記録する表があれば、`report_copied_on` にその宛先の現在の確定版を薬歴へ写した記録の日付を示す。打ち消されていない記録が見つからなければ `null` を返す。転記の有無は出力と提供の判定や `missing_visit_count` に影響しない。操作は[報告書を薬歴へ写した記録](pharmacy-visit-report.md#報告書を薬歴へ写した記録)を参照。

## API の経路

経路はどれも `api/hc/` の下にあり、下書きの保存と生成（B02）の経路もここにまとめる。handler（`mcs/homecare/core/homecare_document_routes.py`）は要求の値を文書の関数へ渡すだけで、規則は渡す先の関数が持つ。登録と段階の宣言は `homecare_api.py` の `READS`・`WRITES` にある。

| 読取り | 引数 | 応答 |
| --- | --- | --- |
| `documents` | `patient_id` | `documents`（`of_patient` の値） |
| `document` | `id` | `record`（`get` の値） |
| `document-review` | `id`、`confirmed_version`（省くと編集中の内容、確定済みなら最新版）、`expected_version`（任意。`confirmed_version` を省いたときだけ表示中の文書の版と照合し、不一致は `version_conflict`） | `issues`・`notices`・`unread_dates`・`table`・`digest` |
| `document-version` | `id`、`confirmed_version`（省くと最新） | `record`（`version` の値） |
| `document-versions` | `id` | `versions` |
| `document-provisions` | `id` | `provisions`、`methods`（提供の方法の符号と表示名）、`note_limit`（備考の上限の文字数） |

書込みは下の引数のほかに操作する職員（`actor`）を受け取る。

| 書込み | 段階 | 引数 | 応答 |
| --- | --- | --- | --- |
| `document.save` | `clinical_draft` | `id`・`expected_version`・`values` | `record`（`get` の値） |
| `document.generate` | `clinical_draft` | `id` | `generate` の値（`homecare-document-pipeline.md`） |
| `document.suggest` | `clinical_draft` | `id` | 候補の依頼の状態と照会番号（`homecare-local-inference.md`） |
| `document.discard` | `clinical_draft` | `id`・`expected_version` | `record`（`get` の値） |
| `document.confirm` | `clinical_confirm` | `id`・`expected_version`・`expected_digest`、確認事項がある場合は `expected_notice` | `record`（`get` の値） |
| `document.correct` | `clinical_confirm` | `id`・`expected_version`・`reason` | `record`（`get` の値） |
| `document.correct-cancel` | `clinical_confirm` | `id`・`expected_version` | `record`（`get` の値） |
| `document.output` | `nonclinical_write` | `id`・`confirmed_version`・`expected_version`・`expected_digest`、指摘があれば `expected_check`・`checked`。任意で `request_key` | `record`（`version` の値に `output_id` を足したもの） |
| `document.output-bundle` | `nonclinical_write` | `documents`（各要素に `id`・`confirmed_version`・`expected_version`・`expected_digest` が必須。`expected_check` は任意。1〜30件で、同じ文書を2回含めない）。要求全体に任意で `request_key` | `records`（`document.output` の `record` の並び。要求の順） |
| `document.provided` | `nonclinical_write` | `id`・`confirmed_version`・`expected_version`・`values` | `record`（提供の記録1件） |
| `document.provision-reverse` | `nonclinical_write` | `id`（文書でなく、打ち消す提供の記録の番号） | `record`（打ち消しの行） |

- 段階の意味は `homecare-module-contract.md` の「write の `level`」のとおりである。確定と訂正の経路は、種別が資格も役割も宣言していなくても、サインインしていない起動からは使えない。
- 文書を開く経路は core に置かない。開いてよい条件は職種ごとに違うので、職種のモジュールが自分の経路で条件を確かめてから `open_draft_tx` を呼ぶ。
- `document.generate` と `document.suggest` は transaction を自分で区切る（`homecare-document-pipeline.md`）。1つの transaction の中で操作を実行する候補の採用（`suggestion.accept`）は、この経路を対象にした候補を `invalid_fields` で断る。
- 患者の文書一覧では、現在の状態が `confirmed` で確定版がある文書だけを一括印刷の候補にする。選んだ後に訂正が始まれば、全件の印刷を中止する。画面は一括出力の前に各確定版を点検する。指摘がある文書は名前と番号を示し、残りの件数を明示して印刷の確認を求める。全件に指摘があるときは個別の確認を案内し、出力を要求しない。
- 日別の報告では、点検を読めなかった文書も一括出力から外す。出力する各文書には点検の digest を `expected_check` として渡す。一括出力では回答（`checked`）を受け付けない。点検結果や版が変わったときは、`batch_index` の文書を個別の確認に回し、残りの出力には再度の操作を求める。
- `document.output-bundle` は全件を1つの transaction で記録する。1件でも版や digest が合わない・範囲の外にある・存在しないときは、全体を拒んで何も記録しない。並びの形が合わない要求（空・31件以上・重複・引数の過不足）は `bad_request` で拒む。画面は応答の各件の版と digest を見たものと照らしてから、まとめて印刷画面に出す。
- 起動の範囲の外にある文書と提供の記録は、ほかの経路と同じ決まりで拒む（`homecare-module-contract.md` の「起動の範囲と応答」）。
- 拒否の応答は符号を返し、例外が持つ詳細は返さない。入力エラー（`InvalidFields`）では、合わない項目の名前も返す。一括出力で全件の閲覧範囲を確認した後、版や照合の条件などで拒んだ場合は、該当する文書の順番を1から数えて `batch_index` に返す。`homecare_api.py` の `ERRORS` に無い符号は `bad_request` になる。
- 要求の本文は1回64KBまでで、超えると 413 で拒む（`mcs/ops/mcs_local_chat.py` の `MAX_BODY`）。下書き全体の上限（10万文字、`document_too_large`）より先に当たるので、大きい下書きは項目を分けて保存する。

## 非目標

- 文書を開く経路（C 系列）。画面と紙面は `mcs/views/local_chat/` にあり、この契約は応答の形だけを定める。出力と提供の記録の画面（`document_delivery.js`）は、`document.output`・`document.output-bundle` の応答の版と digest を、見せた確定版と照らしてから印刷画面を開く。PDF はブラウザの印刷画面で保存し、サーバーは PDF を作らない。
- 下書きの紙面への出力。
- 薬局の新旧の報告書の切替えは、薬局モジュールが[訪問の報告書の仕様](pharmacy-visit-report.md)に従って行う。旧い報告（`pharmacy_reports`）の行と表示方法は変えない。確定時の氏名や注記は分からないので、後から埋めない。
- 閲覧の記録（#453）。
- 訪問記録の要点の写し。確定した訪問記録の要点を薬歴へ写す経路は薬局のモジュールにあり（`pharmacy_chart_copy.py`）、文書の版には付かない。読取り `pharmacy/chart-copy` は版・digest・「薬歴へ写した」の印と、確認の画面に出す項目（`review`: 見出しの患者名・訪問日・担当と、記入のある欄。選択の欄は `RECORD_CHOICES` の表示名で、未選択は出さない）を同じ読取りで返し、文そのものは返さない。担当は、今の台帳で薬剤師の資格を確かめられたときだけ「薬剤師」、ほかは「担当」と書き、別の人が確定したときは「確定した薬剤師」を別の行に書く。`chart-copy.text` は確認した版と digest を照らし、出力の記録（`report` が `pharmacy.visit-record.chart-text`）を書いてから文を返す。文は台帳に残さない。印は `chart-copy.mark` を人が押したときだけ付く。画面は写したときの版と digest を送り、今の文と違えば `version_conflict` で断って写し直しを求める。同じ版と digest の印は1つにまとめる。誤りは `chart-copy.reverse` の打ち消しの行で直し、打ち消しは1回だけで、打ち消しの行は打ち消せない。今の印は打ち消していない印のうち最後のもので、最後の印を打ち消すと、その前の印が今の印に戻る。印の後に記録が訂正されると `corrected` が、患者名・訪問日・担当の名前など文だけが変わると `text_changed` が真になり、どちらかで `changed` が真になる。
