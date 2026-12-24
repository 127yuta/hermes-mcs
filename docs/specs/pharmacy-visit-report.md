# 訪問の報告書の様式と作り手（pharmacy.visit_report）

この文書は、薬局の訪問の報告書の新しい様式（種別 `pharmacy.visit_report`）について、**項目・宛先ごとの組・値の起こし方・根拠**の正本である。実装の正本は `mcs/homecare/pharmacy/pharmacy_visit_report.py` で、ここに書く規則はコードが機械的に強制する。保存・生成・確定・訂正・提供の記録は文書基盤がそのまま行う（`homecare-document-pipeline.md`・`homecare-document-lifecycle.md`）。

報告書を開く経路と画面はまだ無い。今は種別と作り手を宣言しただけなので、実際の環境では報告書はできない。旧い様式の報告（`pharmacy_reports`）は変えずに残る。

## 文書の単位

- 訪問1件・宛先1件につき1件。用途は訪問（`encounter`）と提供先で、提供先の関係は `physician`（医師）か `caremanager`（ケアマネジャー）に限る。
- 確定できるのは薬剤師（資格 `pharmacy.pharmacist`）だけ。
- 薬剤師が外す処方の番号（`prescription_excluded`）のほかは、規則で起こす（`rule`）。値を直すときは、元の記録を直して生成し直す。
- 医師あてとケアマネジャーあては同じ内容にする（所有者の決定 2026-12-24）。宛先で違うのは、後で足す先頭の連絡の欄だけ。

## 作れる条件

生成（`collect`）は次を確かめ、合わなければ何も作らない。

| 条件 | 拒否の符号 |
| --- | --- |
| 文書が訪問を持つ | `unsupported_context` |
| 訪問が実施済み（予定のまま・中止は不可） | `visit_not_done` |
| その訪問の訪問記録があり、薬剤師が確定している | `not_confirmed` |

材料は、確定した訪問記録・その訪問の処方・その訪問日の保険の別だけにする（#664 の決まり）。下書きの訪問記録・候補・MCS の投稿は材料にしない。

## 項目

書面の並びはこの表の順である。どの項目も、医師あてとケアマネジャーあての両方に入る。

| 項目 | 型 | 必須 | 値 | 根拠 |
| --- | --- | --- | --- | --- |
| `title` | 1行 | ○ | 訪問日の保険の別で決まる題 | 保険の別 |
| `visit_date` | 日付 | ○ | 訪問日 | 訪問 |
| `insurance` | 1行 | ○ | 訪問日の保険の別と要介護度 | 保険の別 |
| `purposes` | 行の並び | ○ | 訪問の目的の表示名（最大3つ、先頭が主な目的）。空なら「未記入」 | 訪問の目的 |
| `purpose_note` | 1行 | | 目的に添えた一言。空なら値を持たない | 訪問の目的 |
| `request_on`・`request_note` | 日付・複数行 | | 緊急の訪問の依頼の日と内容。あるときだけ写す | 訪問の目的 |
| `consultation` | 複数行 | | 訪問記録の「相談の事項」。書面の見出しは「主訴・相談」 | 訪問記録 |
| `prescription_changes` | 行の並び | | 処方の前回との違い（下の「処方」） | 処方・比べた前回の処方・訪問 |
| `prescription_list` | 行の並び | | 処方の内容（下の「処方」） | 処方と訪問 |
| `prescription_excluded` | 行の並び | | 薬剤師が書面から外す処方の番号（文字列）。既定は何も外さない | — |
| `leftover` | 複数行 | | 訪問記録の残薬。「残薬なし」の印があれば先頭に「残薬なし」 | 訪問記録 |
| `adherence`・`storage`・`support` | 複数行 | | 訪問記録の同名の欄 | 訪問記録 |
| `condition_change`・`concurrent`・`guidance` | 複数行 | | 訪問記録の同名の欄 | 訪問記録 |
| `patient_specific` | 複数行 | ○ | 訪問記録の「患者個別の確認結果」 | 訪問記録 |
| `interactions` | 複数行 | | 訪問記録の「重複・相互作用の確認」 | 訪問記録 |
| `points` | 複数行 | | 訪問記録の「今後の留意点」 | 訪問記録 |

- 訪問記録で空の欄は値を持たない。書面では空として扱い、「なし」とは書かない。
- 上限は訪問記録の列の上限と同じ。`leftover` だけは「残薬なし」を前に付ける分だけ広い。

### 処方

その訪問の処方は次の順で選ぶ（`visit_prescriptions`）。取り消した処方は選ばない。

1. 前の訪問の日を決める。この訪問日より前の実施済みの訪問のうち、薬剤師が確定した訪問記録のある、いちばん新しい日。
2. 前の訪問の日より後で、この訪問日までに出た処方をすべて選ぶ。処方元が複数でも、臨時の処方でも選ぶ。
3. 2 で1件も無いか、前の訪問が無ければ、この訪問日までのいちばん新しい定期の処方を1件選び、その処方日を1行目に書く（「前の訪問の記録が無いため、この訪問日までのいちばん新しい定期の処方（処方日 2026-11-01）を載せています。」）。
4. それも無ければ「処方の記録が見つかりません。」とだけ書き、根拠は固定しない。

処方の前回との違いと処方の内容は、いつも両方を載せる。どちらも1行が `lines` の1要素で、処方の行が増えても1要素は伸びない（60行の処方でも1要素は薬1つ分）。

| 項目 | 値 |
| --- | --- |
| `prescription_changes` | 処方ごとに、写す画面と同じ規則（`pharmacy_copy.select_comparison`・`diff_lines`）の前回との違い。比べる相手は同じ処方元の、それより前のいちばん新しい定期の処方 |
| `prescription_list` | 処方ごとに、処方日・処方元・Rp ごとの用法と薬・調剤の指示（`pharmacy_copy.document_lines`）。薬局のメモは写さない |

- 規則が選んだ処方が実際と合わないときは、薬剤師が処方を1件ずつ外せる（`prescription_excluded` に処方の番号を入れる。候補は作成前の材料の読取りが並べる）。外した処方は読まず、根拠にも固定しない。選んだ処方をすべて外したときは、処方が無かったと読めないよう「処方は記載しません。」と書く。
- 生成した後に外す処方を変えると、読取りと確定の点検が `selection_changed` を返し、作り直すまで確定できない。空の並びを保存しても、何も外さない既定と同じなので変化にならない。
- 同じ処方元（統合をたどる）・同じ処方日の定期の処方が2件以上あれば、互いを比べてしまうので違いは載せず、その旨を書く。内容は載せる。
- 用法を読めない行のある処方は、違いも内容も載せずにその旨を書く。比べる前回の処方だけが読めないときは、違いだけを載せない。
- 値は生成の材料を読むとき（`collect`）に文字列まで作る。比べ方は承認済みの辞書を読むので、`compose` では作らない。

### 題と保険の別

| 訪問日の保険の別 | `title` | `insurance` |
| --- | --- | --- |
| 介護保険 | 居宅療養管理指導 報告書 | 介護保険（要介護度があれば括弧で添える） |
| 医療保険 | 在宅患者訪問薬剤管理指導 報告書 | 医療保険 |
| 未登録 | 訪問の報告書 | 未登録 |

保険の別は、訪問日を期間に含む登録を使う（`pharmacy_coverages.on_day`）。未登録のときは推測しない。

## 見出し

書面に出る名前と注記は項目にせず、見出しに入れる（`homecare-document-lifecycle.md`）。core が患者の氏名・生年月日・性別・住所・電話番号、事業所の名前と連絡先、提供先を入れ、この種別の作り手が `drafter` に次を足す。

| 名前 | 値 |
| --- | --- |
| `pharmacist` | 訪問した職員の名前 |
| `care_manager` | 訪問日に患者と `caremanager` の関係で結ばれていた事業所の名前と担当者の名前。無ければ `null` |
| `footer_note` | 設定 `pharmacy.report.footer_note` の文言。空なら空 |

見出しは digest に入るので、下書きの後に注記・名前・担当を変えると、確定は `version_conflict` で止まる。確定した後は確定のときの見出しのまま変わらない。

## 根拠と変化の見方

| 根拠の符号 | 読む行 | 変わったと見るとき |
| --- | --- | --- |
| `pharmacy.visit_day` | 訪問 | 訪問日が変わったか、中止になったとき。集金や事務の保存で訪問の版が進んだだけでは変わらない |
| `pharmacy.visit_record` | 訪問記録 | 訂正で版が進んだとき |
| `pharmacy.coverage` | 保険の別 | 版が進んだとき |
| `pharmacy.prescription` | 処方 | 保存されている列のうち書面に関わるもの（処方日・処方元・定期と臨時の別・取消し・医療機関と処方医・薬の行・調剤の指示・混合）が変わったとき。比べるのは列の値で、画面や書面の組立ての文面は入れない（文面の書き換えで確定済みの報告が変わったことにならない）。メモ・服用期間の開始日と終了日・服用期間の確定だけでは変わらない |
| `pharmacy.visit_purpose` | 訪問 | 目的・一言・依頼の日と内容が変わったとき |

確定した報告では、変わった根拠の行が読取りの `changed` に出る。訪問記録が訂正されれば `["pharmacy.visit_record", 記録の番号]` が出るので、画面は「元の記録が訂正されています」と示せる。

下書きを作った後に登録した保険の別は、固定した根拠に無いので変化として出ない。処方も同じで、後から登録した処方や、前の訪問の日付の変更・中止によって選ぶ処方が変わっても、固定した根拠に無い行は変化として出ない（訪問日の変更は `pharmacy.visit_day` で出る）。

## 宛先のセット

確定した訪問記録1件から、宛先ごとの下書きを1回の呼出しでそろえる処理と、その前に見せる材料の読取りは `mcs/homecare/pharmacy/pharmacy_visit_report_set.py` にある。経路（書込み・読取りの登録）はまだ無い。経路と画面（後の単位）は、次の関数をそのまま呼ぶ。

### 材料の読取り `materials(db, registry, record_id, *, allowed=None, today=None)`

台帳には書かない。存在しない記録の番号と、起動の範囲（`allowed`）の外の記録は、同じ `not_found` で拒む。返す辞書は次のとおり。

| 鍵 | 内容 |
| --- | --- |
| `record` | 記録の `record_id`・`version`・`status` |
| `visit` | 訪問の `visit_id`・`version`・`visit_date`・`status`・`kind` |
| `coverage` | 訪問日の保険の別（`coverage_id`・`kind`・`care_level`）。未登録なら `null` |
| `selection_reason` | 初期の選択の理由の符号（下の表） |
| `recipients` | 今日の時点で結びついている主治医・ケアマネジャーごとに、`relation`・`organization_id`・`organization`・`contact_id`・`contact`・`selected`（初期の選択）・`document`（既にある文書。無ければ `null`）・`old_reports`（同じ記録・同じ宛先の種類の旧い様式の報告の `report_id`・`recipient_kind`・`status`） |
| `unsupported` | この版で作れない宛先。主治医と別の医師（緊急の訪問を求めた医師など）・歯科医師と、結びついているほかの関係の事業所。符号はどれも `recipient_not_supported` |
| `prescriptions` | 載る処方の選び方の結果（`state`・`previous_visit_on`）と、処方ごとの `prescription_id`・`issued_on`・`institution`・`department`・`prescription_kind`。薬剤師が外す処方を選ぶ候補になる |
| `blockers` | 作成を止める理由の符号（`not_confirmed`・`visit_not_done`・`office_profile_missing`） |
| `office_missing` | 事業所の設定で空の項目（`name`・`address`・`phone`・`fax`）。名前が空なら作れず、住所・電話・FAX が空なら、その行を出さずに作れる |

`document` は `document_id`・`status`・`version`・`generated`・`problems`・`outdated` を持つ。`outdated` は、生成した後に選び方の結果が変わった（後から処方や保険を登録した）ことを示す。固定した根拠には出ない変化なので、ここで知らせる。

| 初期の選択 | 宛先 | 理由の符号 |
| --- | --- | --- |
| 緊急の訪問 | 選ばない（訪問を求めた医師は台帳から分からない） | `emergency_visit` |
| 在宅移行の初期の訪問 | 主治医とケアマネジャー | `transition_initial` |
| 保険が未登録 | 選ばない | `no_coverage` |
| 介護保険 | 主治医とケアマネジャー | `care_insurance` |
| 医療保険 | 主治医 | `medical_insurance` |

### そろえる処理 `prepare(db, registry, record_id, *, expected_record_version, expected_visit_version, recipients, actor, seen_old_reports=(), allowed=None, now=None, today=None)`

`recipients` は `[{organization_id, contact_id, relation}]` で、関係は `physician` か `caremanager`、同じ関係は1件だけ（違えば `invalid_fields`）。生成は transaction の中では動かないので、呼出し側は transaction を開かずに呼ぶ。

1. 1つの transaction で、範囲、記録と訪問の版（どちらも整数で渡す。違えば `version_conflict`）、記録の確定（`not_confirmed`）、訪問の実施（`visit_not_done`）、事業所の名前（`office_profile_missing`）を確かめる。記録の確かめ方は旧い様式の作成と同じ関数（`pharmacy_records_reports.confirmed_record`）を使う。
2. 同じ記録・同じ宛先の種類の旧い様式の報告があるときは、その番号の組を `seen_old_reports` で渡さない限り1件も開かず、`old_reports` に返す。
3. 宛先ごとに、同じ訪問・事業所・関係の取り下げていない文書を探し、あればそれを使う。担当者は比べないので、担当者だけが変わっても2件目はできない。無ければ下書きを開く。提供先が今の結びつきでないなど1件でも開けなければ、1件も開かない。
4. transaction を閉じた後、宛先ごとに生成する。生成するのは、状態が下書きで、まだ生成していないか `problems` があるものだけ。確定済み・訂正中の文書には触れない。

返り値は `{"record_id", "old_reports", "results"}`。`results` は宛先ごとに `relation`・`organization_id`・`document_id`・`status` と、`state` を持つ。

| `state` | 意味 |
| --- | --- |
| `created` | 今回開いて生成した |
| `regenerated` | 既にあった下書きを生成した（まだ生成していないか、`problems` があった） |
| `kept` | 触れなかった。`outdated` が付く |
| `failed` | 生成が拒まれた。`code` に符号が付く。開いた下書きは残り、もう一度呼ぶと続きから生成する |

1件の失敗でほかを取り消さない。何度呼んでも、同じ文書を使い、件数も版も増えない。

### 担当の交代

提供先は、確定と訂正の開始のときに今の結びつきを確かめる。主治医やケアマネジャーが交代した後は、前の担当あての報告は読めるが、訂正を始められない（`unlinked_recipient`）。

## 非目標（後の単位で足す）

- 統計・検索で新旧の報告を数える（W4）。
- 訪問記録に足す連絡・有害事象・残薬の調整の欄（W5）と、次回の訪問の日。
- 新旧の様式の切替えの設定と、開く経路（W6）。画面（W7）。
- 施設あての報告。いまのコードに施設向けの報告の経路は無い（`pharmacy_reports` の宛先は医師とケアマネジャーだけ）。
