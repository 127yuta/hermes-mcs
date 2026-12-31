# v1.5.5 報告書の受入境界と差分表

Issue #1905 の「報告書全体の受入」の準備として、比較点 `33784a391288b242357c9bd483f520d887f5ee33` からこの文書作成時点の `release/1.5.5` 基点 `0ac0e599a9e9c610b995775189c667dfad5ff48e` までの報告書関連差分と、Issue #1416・#1417・#1418・#664・#719・#1098・#1115・#1586 の受入境界を整理したもの。コードとテストは変更していない。

`docs/development/PHARMACY_DOCUMENTS_INVENTORY_A01.md` は固定 SHA の棚卸しなので、この版の受入境界は別ファイルに分ける。運用面の正本は `docs/specs/pharmacy-visit-report.md` と文書基盤の仕様で、この文書は受入時の照合表である。

## 比較点からの報告書関連差分

比較点から現在の基点まで、報告書の受入境界に直接関わる製品コードの差分は `mcs/homecare/pharmacy/pharmacy_visit_report.py` の内部整理だけである。処方ごとの比較周辺の組立てを `_comparison_courses`、比較できない処方の行の組立てを `_uncompared_prescription_changes` に分けた。返す選択状態・処方順・比較相手の選び方・書面の文は変えていない。

テスト側は、選択状態と比較周辺を固定する `tests/homecare/test_pharmacy_visit_report.py::test_the_selection_keeps_each_comparison_neighbourhood` が増え、`tests/homecare/test_pharmacy_visit_report_set.py` の検査用 DB 構築だけが速くなった。さらに #1905 の回帰基準として `tests/homecare/test_v155_reporting_regression.py` が増え、旧様式の閲覧と新規作成スイッチ、現在の宛先結びつき、取消・同日訪問の根拠除外、保留中の抜粋非採用と記録訂正後の全文復帰を固定している。月次、旧様式、提供、転記、点検、短縮の製品コードと `docs/specs/pharmacy-visit-report.md` に、この比較区間での差分はない。

## 受入境界の表

「正本となる読取」は受入時に意味を決める側、「書込先」はその操作が永続化する側を示す。画面の表示だけで出力・提供・転記を完了扱いしない。

| 業務/機能 | 正本となる読取 | 書込先 | 失効条件 | 復旧先 | 操作の重複 | 根拠となるコード/テスト/旧issue |
| --- | --- | --- | --- | --- | --- | --- |
| 訪問記録の確定 | `pharmacy_visit_records` の該当訪問・患者・`status='confirmed'`・版。新旧両様式とも `pharmacy_records_reports.confirmed_record` を使う | `pharmacy_visit_records` | 記録訂正で版が進む。確定済みでない記録は `not_confirmed` | 記録を訂正・再確定し、報告書は下書きを再生成する。確定済み報告は当時の版を残す | 下書き記録と確定記録を混ぜない。配薬だけの訪問は報告対象と残薬の直前実施日で意味が違う | `mcs/homecare/pharmacy/pharmacy_records_reports.py`; `tests/homecare/test_pharmacy_records_reports.py`; Issue #1416 |
| 新様式 `pharmacy.visit_report` の生成 | 確定記録・訪問・訪問日の保険・選択した処方。材料はこの4系統に限る | `documents` の下書きと生成値。生成の根拠は document evidence に固定する | 訪問・記録・保険・処方・目的・選択結果の根拠が変わる。下書きは再生成まで確定できず、確定版は `changed` に出る | 元の記録や処方を直して再生成。保存済み本文や確定版を自動で上書きしない | 医師用とケアマネ用は別文書だが本文規則は共通。新旧様式は共存でき、自動変換しない | `mcs/homecare/pharmacy/pharmacy_visit_report.py`; `docs/specs/pharmacy-visit-report.md`; `tests/homecare/test_pharmacy_visit_report.py`; Issue #1416 #1098 |
| 宛先セットの材料読取 `materials` | 確定記録・訪問・保険・現在の患者-連携先の結びつき・既存文書・旧様式報告。台帳へ書かない | なし（読取のみ） | 読取後に版・結びつき・設定が変われば、画面の答えをそのまま使わない | `pharmacy/visit-report-materials` を読み直す。結果不明時は作成状況を更新してから再開する | 今の担当あて、前の担当あて、旧様式は別物として並べる。前の担当あて確定済みを今の担当の文書と重複扱いしない | `mcs/homecare/pharmacy/pharmacy_visit_report_set.py`; `tests/homecare/test_pharmacy_visit_report_set.py`; Issue #1416 |
| 宛先セットの下書き作成 `prepare` | `record_id`・記録版・訪問版・訪問作成時刻・現在の宛先結びつき・既存文書・`seen_old_reports` | 新規下書き、または引用の無い前の担当あて下書きの宛先変更。`key_message` は新しく開いた下書きへだけ人の保存として入る | 版不一致、記録未確定、対象外訪問、事業所名なし、宛先不一致、資格不足、旧報告の未確認。1件でも宛先が合わなければ新規作成しない | 同じ内容を照合して再送する前に状態を読み直す。失敗した宛先は残った下書きから続きを生成する | 既存の下書き・訂正中・確定済みは上書きしない。応答不明の自動再送と人の明示再送を分ける | `mcs/homecare/pharmacy/pharmacy_visit_report_set.py`; `tests/homecare/test_pharmacy_visit_report_set.py`; Issue #1416 #1418 |
| 旧様式 `pharmacy_reports` | 確定記録から旧様式の11欄を固定して写す。宛先は医師・ケアマネの種類 | `pharmacy_reports` の下書き・確定行 | 下書き保存後に元記録を訂正しても旧様式本文へ自動反映しない。確認・提供時は訪問版と作成時刻を照合する | 保存済みの旧様式を開いて内容を確認し、必要なら訂正または新しい様式へ進む。旧版の画面では従来の版照合を維持する | `report_id` と `document_id` は別採番。同じ記録・同じ宛先種類の旧様式があるだけでは重複排除しない | `mcs/homecare/pharmacy/pharmacy_records_reports.py`; `tests/homecare/test_pharmacy_records_reports.py`; `tests/homecare/test_pharmacy_visit_report_set.py`; Issue #1416 #1098 |
| 旧様式の事前確認 | 同じ記録・同じ宛先種類の旧様式 `report_id` の集合 | なし（`prepare` の入力確認） | 画面で確認した番号の集合と現在の集合が1件でも違う | 一覧で旧様式を開いて確認し、現在の `report_id` 集合を `seen_old_reports` に入れ直す | IDの集合照合だけ。件数一致・宛先名一致では確認済みにしない | `mcs/homecare/pharmacy/pharmacy_visit_report_set.py`; `tests/homecare/test_pharmacy_visit_report_set.py::test_an_old_form_report_for_the_same_recipient_must_be_seen_first`; Issue #1416 |
| 処方選択と前回比較 | `visit_prescriptions` の選び方と、`pharmacy_copy.select_comparison` の同じ処方元の比較相手。選択結果は `pharmacy.visit_report_selection` に固定する | 書面の `prescription_changes`・`prescription_list` と document evidence。独立した処方選択台帳は作らない | 後から処方・保険・処方元統合が変わり選択結果が変わる。薬剤師が除外処方を変えると `selection_changed` | 選択と除外を確認し直して再生成。確定時は必要な場合だけ `expected_notice` をその文書ごとに送る | 処方除外は文書ごとの編集であり、ほかの宛先や確定版へ自動複写しない。外した処方は比較相手にも同日件数にも入れない | `mcs/homecare/pharmacy/pharmacy_visit_report.py`; `tests/homecare/test_pharmacy_visit_report.py`; Issue #1416 |
| `key_message`（先頭文） | 薬剤師が入力した現在の文書値。生成規則の値ではなく manual 項目 | 新しく開いた各下書き、または既存文書の明示保存 | 1000文字超、文字列でない、薬剤師以外の入力。空白だけは保存しない | 該当文書を開いて薬剤師が保存し直す。生成・確定・訂正では既存の文を消さない | 1回の `prepare` で新規下書きすべてに入るが、既存下書き・訂正中・確定済みは上書きしない。本文の記録欄とは別項目 | `mcs/homecare/pharmacy/pharmacy_visit_report_set.py`; `tests/homecare/test_pharmacy_visit_report_set.py`; Issue #1416 |
| 本文の点検（#719系） | 現在の文書値、患者・宛先・訪問日・処方根拠・内部メモの開示範囲。`key_message` も記録欄と同じく照合する | 点検結果は確定前の表示と document review の結果。文書本文を自動修正しない | 本文・リンク・患者・宛先・資料版が変わる。照合不能や開示不能は安全側に保留する | 該当欄または元の記録を直し、点検を読み直してから確定する | `key_message` と各記録欄は項目ごとに照合する。ある項目の確認を別項目へ流用しない | `mcs/homecare/pharmacy/pharmacy_report_review.py`; `mcs/homecare/core/homecare_document_checks.py`; `tests/homecare/test_pharmacy_visit_report.py::test_the_key_message_is_checked_like_the_record_text`; Issue #719 |
| 短縮案（#664） | 確定記録の `guidance`・`consultation`・`points` と、開示可能な原文。言い換えず原文の文を抜粋する | 候補と薬剤師が明示選択して保存した文書値。未採用候補だけでは下書きを変えない | 元記録訂正、宛先交代、照合不能、会話候補の取込歴によるクラウド短縮不可 | 候補を作り直すか、薬剤師が全文または個別の抜粋を選び直す。確定済みは原記録の訂正へ案内する | `candidates`・`held`・`dropped` を混同しない。医師向け本文とケアマネ向け短縮選択を同一操作で確定しない | `mcs/homecare/pharmacy/pharmacy_report_shorten.py`; `tests/homecare/test_pharmacy_report_shorten.py`; Issue #664 |
| 出力前の必須事項の点検表（#1417） | 訪問日に適用される、導入先で1行ずつ承認された規則版だけ | 承認・点検の判定と出力時に使った規則版の証跡。未承認の行は有効化しない | 規則版の訂正・停止・差替え、適用期間外、対象外、承認者や版の不一致 | 該当する不足欄へ戻って確認し、規則版が変わっていれば再点検する | 機械判定と人の確認を分ける。出力後にしかできない提供・転記確認を出力前の必須入力にしない | `mcs/homecare/pharmacy/pharmacy_checklist.py`; `mcs/homecare/pharmacy/pharmacy_checklist_rows.py`; Issue #1417 |
| 確定 | 現在の文書版・digest・開示照合・点検結果・薬剤師資格・起動権限 | document lifecycle の確定版 | 表示後に版・digest・根拠が変わる、照合不能、権限失効、未保存の編集 | 最新の文書と照合結果を読み直し、必要箇所だけ直して再度確定する | 複数宛先でも1通ずつ別取引。1通の失敗で成功分を取り消さず、成功分を失敗扱いもしない | `docs/specs/pharmacy-visit-report.md`; `mcs/views/local_chat/pharmacy_report_set.js`; `tests/homecare/test_pharmacy_visit_report_set.py`; Issue #1416 #719 |
| 印刷・PDF保存・出力記録 | 現在の確定版と出力対象の文書版・digest。PDFはブラウザの印刷画面の保存 | document/output ledger の出力記録。文面そのものは入れない | 出力前に確定版・権限・共有範囲が変わる。通信断や応答不明は成否不明 | 状態を再取得し、確定した当該版だけを再試行。印刷プレビューを閉じただけでは再印刷しない | 印刷・PDF保存・提供・薬歴転記は別操作。一括出力は1〜30件で、31件を黙って分割しない | `mcs/homecare/pharmacy/pharmacy_report_status.py`; `mcs/views/local_chat/pharmacy_report_outputs.js`; `tests/homecare/test_homecare_document_delivery.py`; Issue #1418 |
| 提供記録 | 宛先ごとの現在の確定版・方法・渡した日・メモ | document delivery/provision ledger | 文書版・宛先結びつき・権限・患者範囲が変わる。応答不明は未確定 | 提供状態を読み直し、同じ版・方法・日・メモなら文書基盤の冪等性で重ねない | 出力したことと提供したことを混同しない。宛先間で方法・日付・メモを複写しない | `docs/specs/pharmacy-visit-report.md`; `tests/homecare/test_pharmacy_report_handoff.py`; Issue #1418 |
| 月次・日別の報告状況 | 確定記録を起点に、訪問日・患者・新旧報告・出力・提供を読む一覧。読取のみ | なし | 元の記録・文書・出力・提供が変われば一覧は古い | 個別の文書・旧報告・出力確認へ戻る。一覧から直接本文を直さない | 旧様式と新様式を別通数として扱いつつ、「報告書あり」の訪問記録数は1件。出力・提供・転記を互いに完了扱いしない | `mcs/homecare/pharmacy/pharmacy_report_status.py`; `tests/homecare/test_pharmacy_report_status.py::test_month_counts_visits_and_only_visible_confirmed_records`; Issue #1418 #1586 |
| 報告書を薬歴へ写した記録 | 宛先・確定版・digest・患者名・生年月日・現在の結びつき・本人・転記履歴 | `pharmacy_report_copies` の印と打消し行 | 版・digest・患者/宛先・結びつき・操作者が合わない。訂正中や現行の宛先でない場合は新規記録不可 | 現在の確定版を表示し直して本人が記録。誤りは元行を残す打消しで戻す | 訪問記録の要点を写した印、印刷、提供とは独立。別宛先や別版の印を重複として消さない | `mcs/homecare/pharmacy/pharmacy_report_copy.py`; `tests/homecare/test_pharmacy_report_copy.py`; Issue #1418 #1586 |
| 影響範囲の照会（#1586） | 処方対象版・課題/介入/計画根拠・文書の changed/problems・出力/提供/取消の履歴 | なし（照会） | 照会後に根拠版や提供版が変わる | 正本の文書・出力・提供画面へ戻って読み直す | 別宛先・別提供版を重複として消さない。文書の変更判定と対象期間は文書基盤に任せる | Issue #1586; `mcs/homecare/pharmacy/pharmacy_report_status.py`; `tests/homecare/test_pharmacy_report_status.py` |

## Issue #1905 が指定した事実の検証

| 事実 | 判定 | 根拠と理由 |
| --- | --- | --- |
| `6bb2ad0ee` で、初回に臨時の処方だけがあるときの帳票選択は0件 | 確認済み | `6bb2ad0eefe0c34f19dfa5724ef28f61b714280a` と現在の `visit_prescriptions` は、前回確定記録が無ければ `prescription_kind='regular'` だけを最新1件として探し、臨時だけでは選ばない。`tests/homecare/test_pharmacy_visit_report.py::test_no_regular_prescription_says_what_was_looked_for` が `temporary_only` を固定する。ここでいう「0件」は選択された処方の件数であり、「帳票選択」という語はコードの用語ではない |
| 記録は15欄、旧様式は11欄 | 確認済み | 現在の `pharmacy_visit_report.RECORD_ITEMS` は15項目、`pharmacy_records_reports.REPORT_FIELDS` は11項目。`6bb2ad0e` でも同じ項目数だった。旧様式は列追加に追従しないよう写す欄を固定している |
| 月次は確定記録起点 | 確認済み | `pharmacy_report_status` の月次読取は `pharmacy_visit_records r` を `r.status='confirmed'` で読む。`tests/homecare/test_pharmacy_report_status.py::test_month_counts_visits_and_only_visible_confirmed_records` が未確定記録を外す |
| 旧報告確認はID照合 | 確認済み | `prepare` は同じ記録・同じ宛先種類の旧様式について、現在の `report_id` 集合と `seen_old_reports` の整数集合が一致しない限り1件も開かない。`test_an_old_form_report_for_the_same_recipient_must_be_seen_first` と `test_an_old_form_for_another_patient_cannot_be_shown_or_acknowledged` がある |
| 先頭文と本文の合算時に総量制限 | 差異あり | 現在確認できるのは、`key_message` 自体の1000文字上限と、`homecare_document_checks` の項目ごとの原文・値の4000文字上限だけ。`test_each_candidate_and_its_sources_have_independent_limits` は候補と原文の上限が独立であることを固定しており、先頭文と本文を項目またぎで合算する制限は見つからなかった。`homecare_precheck` の200000文字は別系統なので、この事実の根拠にしない |

## #1928〜#1942 の報告書関連の合成再現分類

この文書では、報告書の受入境界だけを対象にする。分類は現行コードと既存の合成テストから確実に読み取れる範囲に限定し、新しい再現テストは追加していない。「失敗」は issue が問題にした現在の挙動または不足が現行にも残ることを意味し、実機確認の完了/未完了とは別である。

| Issue | 分類 | 判定の範囲と根拠 |
| --- | --- | --- |
| #1928 期間表示63 | 適用外 | 訪問記録の入力作業が主体で、報告書の受入境界ではない。報告書へ確定記録が入る境界は上表で別に固定する |
| #1929 期間表示64 | 未確認 | 再現の中心は訪問前の処方差と画面選択。報告書側も同じ比較基盤を使うが、報告書の同文2行・行除外に対応する既存回帰テストは見つからず、現行挙動を断定しない |
| #1930 期間表示65 | 適用外 | 残薬候補の読取が主体。報告書は確定記録の残薬欄を読むだけで、候補抽出の正本ではない |
| #1931 期間表示66 | 適用外 | 残薬計数操作が主体。報告書の受入境界ではない |
| #1932 期間表示67 | 失敗 | 「今回数えた実測だけを訪問記録へ引用し、実測/申告/使用済み/予測の区別を報告書まで維持する」経路は現行で確認できない。`visitResiduals` は計数を残薬台帳へ保存し、報告書は `pharmacy_visit_records.leftover` を読む。計数から記録欄への引用を行う既存経路と回帰テストは見つからなかった |
| #1933 期間表示68 | 失敗 | 紙の未転記の特殊日程を薬ごとに報告比較へ示す経路は現行で確認できない。報告書は `pharmacy_copy.comparison_problem` だけを見て、読めない用法/対象を外す。`has_untranscribed_special_schedule` は残薬や分割確認では使われるが、報告書比較に接続されていない |
| #1934 期間表示69 | 失敗 | 変更と比較不能の併記は `tests/homecare/test_pharmacy_prior_instructions.py::test_partial_comparison_keeps_both_change_and_unknown` で下位の比較にはある。しかし報告書は `_instruction_report_lines` が `entry['summary']` だけを使い、`status='different'` の文は `changed_axes` だけを出す。`uncomparable_axes` を報告書へ併記する既存回帰テストは `tests/homecare/test_pharmacy_visit_report.py` に無い |
| #1935 期間表示70 | 適用外 | 訪問画面の復帰とパネル再読取が主体。報告書の受入境界ではない |
| #1936 期間表示71 | 適用外 | 出発前の資料確認が主体。確定後の報告書境界ではない |
| #1937 期間表示72 | 適用外 | 記録の未保存・不足欄への移動が主体。報告書生成の材料確定には関係するが、報告書自体の受入境界ではない |
| #1938 期間表示73 | 失敗 | 医師用とケアマネ用の共通/相違索引は現行で確認できない。`pharmacy_report_set.js` の `confirmAll` は各文書を順に確かめるだけで、比較索引や相手ごとの位置を返さない。対応する既存DOM回帰テストも見つからない |
| #1939 期間表示74 | 失敗 | 31件の未出力では全件が初期選択され、印刷は無効になる現行挙動が `tests/views/local_chat_dom/suites/report_outputs.js` に残る。1操作で先頭30件を選ぶ補助は `mcs/views/local_chat/pharmacy_report_outputs.js` に無い |
| #1940 期間表示75 | 失敗 | 個別の `pharmacy_chart_copy.state` は `record_version` と digest を比べるが、月次の `pharmacy_report_status` は転記印の有無と版を中心に読み、digest の一致判定を行わない。月次と個別を全件突合する既存回帰テストは見つからない |
| #1941 期間表示76 | 適用外 | 帰局後の作業遷移と一覧整理が主体。報告書の正本・書込・失効の境界ではない |
| #1942 期間表示77 | 適用外 | 作業時間・待ち・手戻りの評価基盤が主体。報告書実装の受入境界ではない。Issue #1115 の評価基盤と同じく、安全性の悪化を時間短縮で相殺しない判定材料である |

## 受入時に残す未確認事項

- `key_message` と本文を項目またぎで合算する総量制限を要求しているのか、項目ごとの4000文字上限を指しているのか。現行コードは後者であり、前者は未実装に見える。
- #1929 の同文2行の選択解除が報告書生成にどう影響するか。訪問前画面と報告書のどちらを正本再現とするかが未確定。
- #1932〜#1934・#1938〜#1940 を修正した場合の回帰テストの置き場。現状は製品コード・テストを変えていないため、ここでは場所を断定しない。
- #1933 の特殊日程について、服用予定・残薬・報告比較のどの段階で原本へ戻すのが正本か。現行は領域ごとに判定が分かれている。
- #1115 の文書生成評価基盤は v1.5.5 の報告書受入で直接の正本ではない。安全性・根拠一致・修正負担・処理時間を分けて扱う評価入力としてだけ参照する。
