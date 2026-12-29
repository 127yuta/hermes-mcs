# 在宅文書の下書きと生成パイプラインの契約（documents B02）

この文書は在宅台帳の文書について、**下書きの保存**と**生成の流れ**の正本である。実装の正本は `mcs/homecare/core/homecare_documents.py`（下書きの保存）と `mcs/homecare/core/homecare_document_pipeline.py`（生成の流れ）で、ここに書く規則はコードが機械的に強制する。種別・項目の契約（A02、`homecare-document-contract.md`）と、用途の検証・根拠の固定（B01、`homecare-document-context.md`）を前提にする。

保存と生成を呼ぶ経路は `homecare-document-lifecycle.md` の「API の経路」に挙げる。画面は共通エディター（C02、`mcs/views/local_chat/document_editor.js`）で、保存では変えた項目だけを送る。文書を開く経路と、下書きを起こす作り手は職種のモジュールが足す。最初の種別は薬局の訪問の報告書（`pharmacy-visit-report.md`）で、設定 `pharmacy.report.document_form`（既定は無効）を有効にするまで、文書は新しくできない。

## 保存するものと保存しないもの

| 表 | 持つもの | 分類 |
| --- | --- | --- |
| `documents` | 文書1件と、その下書き。下書きは項目の値（人が保存した値と、規則で起こした値）と、生成のときに固定した根拠の束縛を持つ | 版つき・監査つき |
| `document_sessions` | 生成1回ぶんの束縛（用途・読んだ根拠の原本IDと版・digest）と状態。候補を返した生成では、候補の digest・分類用の digest・検査の結果も持つ（`homecare-document-feedback.md`）。文面は持たない | 一時的な状態。30日で消す |

- 人が保存した下書きは期限を持たず、訪問をまたいで残る（薬局の報告と記録の今の前提と同じ）。
- 推論の候補の文面は保存しない。候補は生成の応答で返すだけで、人が採って保存した値だけが下書きに残る（`homecare-local-inference.md` の「形2」）。
- 監査（`document.create`・`document.save`・`document.generate`）には、文書の用途（ID・期間・関係）と項目の名前だけを残す。項目の値は残さない。`document.save` は、値が変わった項目を `items` に、使わなかった選択（束縛の `unused`）か、固定した版と見比べたと言えない選択（`uncompared`）を同じ値で保存し直した項目を `resaved` に残す。`resaved` は、その項目があるときだけ付く。
- 確定版・出力・提供の記録は B04 が持つ（`homecare-document-lifecycle.md`）。

### 薬局の既存の報告との関係

`pharmacy_reports` の行は動かさない。旧い報告はその表が正本のままで、`reports`・`report-document`・`report.confirm`・`report.provided` は `report_id` のまま旧い行を扱い続ける。薬局の報告書をこの基盤へ移す（C01）と、それ以後に作る報告は `documents` に入る。同じ報告を両方の表に持つことはなく、旧い行を `documents` へ写すこともしない。旧い作成経路（`report.draft`）は、新しい種別を有効にした導入先では新しい行を作らない。この切替えは C01 で行い、B02 の時点では何も切り替わらない。

## 文書の単位と状態

文書1件は**用途**で決まる。用途は種別・患者・訪問（任意）・期間（任意）・提供先（任意）の組である。提供先は事業所・担当者（任意）・患者との関係で区別する。同じ事業所が2つの関係で患者と結ばれていれば、文書は関係ごとに分かれる。スキーマの版は用途に入らず、すでにある文書は作ったときの版のまま返る。

- 訪問か期間のある文書は用途ごとに1件に限る。同じ用途でもう一度開くと、状態に関わらず同じ文書が返る。確定した後に直すときは、同じ文書の訂正（新しい版）になる。
- 訪問も期間もない文書は用途ごとに下書きを1件に限る。確定した文書があっても、次の下書きを新しく開ける。
- 取り下げた下書きはどちらの数にも入らない。

状態は `draft`（下書き）・`confirmed`（確定）・`correcting`（確定版を残したまま訂正の下書きがある）・`discarded`（取り下げ）の4つで、遷移は `homecare_states.DOCUMENT` が持つ。B02 が作るのは `draft` だけで、ほかの状態へ進める操作は B04 が持つ（`homecare-document-lifecycle.md`）。

## 項目ごとの生成方式

生成方式は項目ごとに決まる。`Field.generation` が空の項目はスキーマの `generation` を使う。

| 生成方式 | 値の出どころ | 人の保存 |
| --- | --- | --- |
| `rule` | 職種の作り手が台帳から起こす。1行をそのまま写す転記も、複数の行から組み立てる値もここに入る | 受け付けない（`locked_item`）。直すときは元の記録を直す |
| `manual` | 人が書く | 受け付ける。項目が `qualification` を宣言していれば、その資格を持つ職員だけ（ほかは `not_qualified`） |
| `llm_candidate` | 人が書く。作り手が返した候補は応答に載り、人が採るか入力欄に写して保存する | 受け付ける |

`rule` の値は生成のたびに作り直して下書きの値を置きかえる。作り手が値を返さなかった `rule` の項目は、下書きから消す。`manual` と `llm_candidate` の値は生成では変わらない。

## 提供先の項目の組

提供先のある文書では、相手に渡してよい項目を種別が宣言する。宣言は `Schema.audiences` で、提供先の関係（`physician`・`nursing`・`caremanager`・`other`）ごとに項目の組を挙げる（相手別の予定表の `FIELDS` と同じ形）。登録の検査が確かめるのは関係の符号の形までで、この4つに無い関係を宣言しても登録は通る。その関係の文書は、患者と事業所の結びつきの語彙と合わないので開けない。

- 宣言のない種別は提供先を取れない（`unsupported_context`）。宣言のある種別は提供先が要る（`recipient_required`）。
- 提供先は関係を挙げて指定する（`recipient_relation_required`）。その関係の組が宣言に無ければ拒む（`recipient_not_allowed`）。
- 文書が持てる項目はその関係の組に挙げた項目だけになる。組にない項目は作り手に求めず、生成の結果にあれば拒み、人の保存でも拒む（`item_not_allowed`）。
- 項目を足して組に挙げ忘れたときは、その項目はどの相手にも出ない。

確定の前と出力の前の検証は、B04 が同じ組で行う（`homecare-document-lifecycle.md`）。

## 職種の宣言

職種モジュールは下書きを作れる種別を2か所で宣言する。

- `Module.drafters` に、種別と同じ符号で表示名を挙げる。
- モジュールの `api` に `DRAFTERS`（種別 → 作り手）を持つ。

`Registry` は、`api.DRAFTERS` の種別がそのモジュールの `documents` と `drafters` の両方にあることと、作り手の形を、同梱の全モジュールで確かめる。作り手の形とは、`sources` が読み手（符号 `code` と `observe` を持つもの）の組であること、`collect` と `compose` を呼べること、`candidates` と `header` があれば呼べることである。生成に使うのは有効なモジュールの作り手だけである。

作り手（`homecare_document_pipeline.Drafter`）は次を持つ。

| 属性 | 呼ばれ方 | 役割 |
| --- | --- | --- |
| `sources` | — | この種別が固定してよい根拠の読み手（B01 の `EvidenceReader`）の並び |
| `collect(db, reading)` | 読取りスナップショットの中 | 台帳を読み、使った行を `reading.pin(source, row_id, items=…, text=…)` で固定して、材料を返す。材料は台帳の接続を持たない値にする |
| `compose(materials, items)` | 保存用の生成では transaction の外。未保存のプレビューでは読取り中 | 材料から `rule` の項目の値を作る。台帳には触れない |
| `candidates(materials, items)`（任意） | transaction の外 | `llm_candidate` の項目だけに候補を返す。推論を使う場合は下記の `ask` を受け取る |
| `header(db, request)`（任意） | 見出しを作るとき（読取りと確定） | 種別だけが見出しに足す表示名を返す。JSON にできる値で、同じ台帳からは同じ値を返す。見出しの `drafter` に入り、確定のときに固定される（`homecare-document-lifecycle.md`） |

訪問報告書の作成前に書面を表示するときは、宛先と初稿の材料を同じ時点の台帳から読み、`compose` で初稿を組み立てる。`candidates` は呼び出さず、文書や根拠を保存しない。[訪問報告書の取得条件](pharmacy-visit-report.md)も参照。

`reading` は用途（`request`）と、この文書が持てる項目（`items`）を持つ。`pin` に `items` を渡すと、その行が項目の根拠として残り、画面が欄から元の記録を開けるようになる。`text` に行の文面を渡すと、その項目の候補を検査する原文になる（`homecare-document-checks.md`）。原文は台帳に保存しない。

作り手が、人の書く項目の値によって起こす値を変えるとき（載せ方の選択など）は、`reading.choice(item)` で下書きに保存された値を読む。未記入と既定の値（偽・空の並び）はどちらも `None` にそろえ、選んでいないのと区別しない（既定と同じ値を保存しても `selection_changed` にならない）。持てない項目は `item_not_allowed` で拒む。読んだ値は、正準化した JSON の digest（既定なら `None`）として束縛に残る。人の書いた文面そのものは束縛に複製しない。生成の後に人がその値を変えると、下書きの読取りと確定の点検が `selection_changed` を返し、生成をやり直すまで確定できない。生成の途中で保存された値も、読んだ値と違えば同じになる。

人が原文と見比べた選択を、見比べた行の版が変わらない間だけ使うときは、`reading.chosen_against(item, source, row_id, applied_to=…)` で確かめる。前の生成が固定した版と今の版が違うとき、前の生成が無い（担当の交代で束縛を外した）とき、前の生成が使わなかった選択のままのときは偽になる。偽になった項目は束縛の `unused` に残る。人がその項目を保存すると、値が前と同じでも採り直しとして束縛に印（`resaved`）が付き、作り直すまで `selection_changed` になる。次の生成は、行の版が同じならその選択を使う。ほかの項目の保存では印は付かない。

通常の生成の途中で人が保存した選択は、値を変えたときも同じ値で採り直したときも、項目の根拠の行がすべて、置きかえる前の束縛とその生成で同じ版に固定されている場合だけ、見比べた選択として新しい束縛へ引き継ぐ。版が違うときや前の束縛が無いときは、人がその版と見比べたと言えないので引き継がない。値を変えた項目は、根拠の行を持つものだけが束縛の `uncompared` に残り、人がその項目を保存し直すまで `chosen_against` は偽になる。どちらの項目も使わないまま（短縮案なら全文のまま）になり、使うには生成の後にもう一度見比べて保存する。

### 表し方

`reading.style` は、承認して適用した表し方（key → 型付きの値）を持つ、書き換えられない辞書である。標準のままの key は入らない。適用の設定が無効なら空になる（`homecare-document-feedback.md` の「適用の規則」）。作り手は、`rule` の値の言い回しと書式にだけ使う。必須の項目・検査・提供先の組・資格・確定の条件はスキーマが持ち、`reading.style` からは変えられない。推論の指示文に文章として足さない。

開始のときに解決した値・規則の番号と版・食い違った key は、束縛の `style` に残る。使った規則も食い違いも無ければ `style` は付かない。`style` の無い過去の束縛は、標準の表し方として読む。生成の途中や後で適用した規則は、次の生成から使う。

使った規則が停止・失効・値の変更・モジュールや設定の無効化で効かなくなるか、下書きを生成した職員が規則の範囲（資格など）から外れると、下書きの読取りと確定の点検が `adaptation_changed` を返し、生成をやり直すまで確定できない。確定版では問題にせず、値も束縛も変えない。訂正の下書きは確定前なので、同じ点検を受ける。文書の応答は、`style` があるときだけ `adaptations`（名前・値の表示名・規則の版・食い違いの有無）を持つ。

## 生成の流れ

生成は3段に分かれ、台帳の書込みロックを持ったまま職種の計算や推論を待たない。

1. 開始（`begin`）: 読取りスナップショットの中で、用途を検証し（B01 の `open_session`）、作り手の `collect` が根拠を固定する。続く短い transaction で、生成の束縛を `document_sessions` に `running` として保存する。読取りの後に文書の版が進んでいたり、患者の部屋の結びつきや起動の範囲から外れていれば、束縛を保存せずに拒む。
2. 生成: transaction の外で `compose` を呼ぶ。候補を依頼したときだけ、続けて `candidates` を呼ぶ。
3. 終了（`finish`）: 短い transaction で束縛を点検し（B01 の `inspect_session`）、保たれていれば `rule` の値を下書きへ入れ、束縛を閉じて下書きに写す。項目が挙げた検査（`Field.checks`）は、commit の後に transaction の外で掛ける。返す候補があれば、最後にその digest を束縛に残す。

`generate` はこの3段を続けて行う。既定の `suggest=False` では規則の値だけを入れ、候補の関数を呼ばない。`document.generate` は常にこの動きになる。

### 候補を別に依頼する（#1428）

`document.suggest` は要求の中で `begin` を済ませ、照会番号を返す。推論の依頼を扱うスレッドが別の接続を開き、生成と終了を行う。薬局では薬剤師がケアマネジャーあての報告で短縮案を求めたときに使う。

職種は作り手の `candidate_purpose` に自分のモジュールで宣言した用途を指定する。
`candidates(materials, items, *, ask)` は宣言した項目を `ask` に渡す。1回だけ呼べて、推論を使えなければ `CandidateUnavailable` が出る。候補の検査、保留、除外は下記と同じで、候補の値は保存しない。

通常の生成では途中で人が保存した項目を残す。候補の依頼では途中の保存で文書の版が進むと、古い入力から作った結果を丸ごと捨て、束縛を `stale` にする（`version_conflict`）。確定や取り下げ、訂正、根拠や職員の変更には下表の規則を使う。
取消しは実行中の束縛を `cancelled` にする。スレッドを開始できない場合や予期しない例外では `failed` にする。例外の本文は返さない。

### 拒否とそのとき残るもの

| 場面 | 符号 | 残るもの |
| --- | --- | --- |
| 同じ文書で生成が動いている（重複した要求） | `generation_running` | 先の生成はそのまま続く |
| 開始が根拠を読んでいる間に文書が変わった（保存・確定・訂正の開始など） | `version_conflict` | 開始は何も残さない。文書を直せる状態なら、もう一度始めれば通る |
| 取り消した生成の結果が後から届いた | `generation_cancelled` | 結果は捨てる |
| 期限を過ぎた生成の結果が届いた | `session_expired` | 結果は捨て、束縛は `failed` になる。次の開始は通る |
| 開始した職員と別の職員が終了・取消しをした | `session_other_actor` | 束縛は変わらない |
| 生成の間に根拠が訂正・削除された、文書の対象の訪問・結びつき・提供先が変わった | B01 の符号（`evidence_corrected`・`visit_changed` など） | 結果は捨て、束縛は `stale` になる |
| 作り手の値が契約に合わない（知らない項目・`rule` でない項目・型の違い・保存できない値・組にない項目） | `invalid_generation` | 結果は捨て、束縛は `failed` になる |
| 作り手の値を入れると下書きが上限を超える | `document_too_large` | 結果は捨て、束縛は `failed` になる |
| 生成の間に文書が確定・取り下げになった | `document_not_editable` | 結果は捨て、束縛は `stale` になる |
| 生成の間に文書の訂正が始まった（確定の前や、やめた訂正の中で始めた生成） | `session_closed` | 訂正の開始が束縛を `stale` にしている（`homecare-document-lifecycle.md`）。結果は捨てる |
| 種別に作り手が無い（モジュールが無効になった） | `drafter_unavailable` | 開始は何も残さない。終了は結果を捨て、束縛は `stale` になる |
| 終わった束縛・知らない束縛 | `session_closed`・`unknown_session` | —。期限を過ぎた束縛を、ほかの開始の後始末が先に `failed` にしていれば、遅れて届いた結果の符号は `session_expired` でなく `session_closed` になる |

どの場合も下書きは変わらず、人の保存はそのまま通る。期限は開始から15分（`JOB_TIMEOUT`）で、B01 の上限（8時間）を超える値は取れない。

`generation_running`・`document_not_editable`・`version_conflict` は状態の衝突（`Conflict`）の例外になり、ほかは契約の拒否（`ContractError` と `ContextError`）の例外になる。開始・終了・人の保存で、同じ符号は同じ型になる（次の段落の `project_not_allowed` を除く）。

台帳のほかの操作と共通の符号は、符号だけを持つ `ValueError` で返る。文書が無い（`not_found`）、無効なモジュールの文書を開く・保存する（`module_disabled`）、起動の範囲の外の患者（`project_not_allowed`）、有効な職員でない人による人の保存（`actor_required`）の4つである。このうち `project_not_allowed` は、B01 の検証が見つけたときは `ContextError` になる。文書を開くとき、`collect` が根拠を固定するとき、終了の点検のときである。終了の点検で見つかれば、束縛は `stale` になる。開始の入口・人の保存・読取りでは `ValueError` で返る。

有効な職員でない人の操作は、文書を開くときと生成の開始・終了では B01 の検証が `unknown_actor`（`ContextError`）で拒み、人の保存では台帳のほかの書込みと同じ `actor_required` で拒む。

期限を過ぎたまま終わらなかった束縛は、次にどれかの文書で生成を始めたときに `failed` になる。終わった束縛は開始から30日を過ぎると、次にどれかの文書で生成を始めたときに消える。下書きに写した束縛は消えない。

候補は次のどれかに当たる項目を落として返す。落としても生成は失敗にしない。

- 手入力（`manual`）や規則（`rule`）の項目（`not_candidate_item`）、組にない項目、型の合わない値
- `llm_candidate` の項目で、`collect` がその項目の根拠を1行も固定していないもの
- 項目が挙げた検査（`Field.checks`）が捨てたもの

検査が保留にした候補は落とさずに理由を付けて返す。検査の規則と符号の正本は `homecare-document-checks.md` である。

候補を作る先が止まっている・混んでいるとき（`candidates` が `CandidateUnavailable` か `OSError` を出す）と、`candidates` が壊れた値を返したとき（`ValueError` を出す、または辞書でない値を返す）は、候補なしで `rule` の値だけを入れる。`candidates` と `compose` がそれ以外の例外を出したときは、束縛を `failed` にして、その例外をそのまま返す。`generate` の中で、終了が拒否でない例外（台帳の待ち切れなど）で終わったときも同じにする。台帳に書けず `failed` の印を付けられなかった束縛は、期限を過ぎてから `failed` になる。

終了（`finish`・`generate`）は次を返す。

| 名前 | 内容 |
| --- | --- |
| `document` | 生成を入れた後の文書（`get` と同じ形。未記入の必須項目は `missing` に入る） |
| `candidates` | 検査を通った候補（項目 → 値）。保存はしていない |
| `held` | 検査が保留にした候補（項目 → `{"value": 値, "reason": 符号}`）。保存はしていない |
| `held_sources`（該当する原文があるときだけ） | 保留した抜粋の照合に使った原文（項目 → 文字列）。紙面に出さない選択欄で、`core.excerpt` の対象となる原文が1件だけあり、4,000文字以内の場合に返す。下書きの現在の文からは補わず、台帳には保存しない |
| `dropped` | 落とした候補（項目 → 理由）。理由は `unknown_item`・`not_candidate_item`・`item_not_allowed`・`empty`・`invalid_value`・`no_evidence` と、検査の符号 |
| `candidate_state` | `ok`（返す候補か保留の候補がある）・`none`（候補が無い。すべて落とした場合を含む）・`unavailable`（作る先が止まっている・混んでいる）・`invalid`（候補の形が壊れている） |

## 人の入力の保存

`save_draft_tx` は渡された項目だけを置きかえる。

- 版の一致が要る（`version_conflict`）。状態が `draft` か `correcting` の文書だけを直せる（`document_not_editable`）。
- `rule` の項目（`locked_item`）、スキーマに無い項目（`unknown_item`）、組にない項目（`item_not_allowed`）、型の合わない値と保存できない値（`invalid_instance`）は拒む。
- 資格を宣言した `manual` の項目と、確定の資格（`Confirmation.qualification`）を持つ文書の `llm_candidate` の項目は、その資格を持つ職員だけが保存・解除できる（無資格は `not_qualified`）。
- 空の値（`null`・空白だけの文字列・空の並び）は、未記入として下書きから消す。
- 下書きの JSON は10万文字まで（`document_too_large`）。

## 下書きの寿命と束縛の期限

- 生成の束縛（`document_sessions`）の期限は、開始から終了までに掛かる。B01 が定める上限はこの幅の上限である。
- 終了した束縛は下書きに写る。下書きの束縛は期限を持たない。
- 下書きを読むときと確定するときは、下書きの束縛を台帳と照合する。翌日でも、根拠が変わっていなければ問題は出ない。根拠の版か確認状態が変わっていれば `evidence_corrected`、行が無ければ `evidence_missing` になり、`session_expired` にはならない。文書の対象の訪問が変わっていれば（中止や日付の変更を含む）`visit_changed` になり、その訪問を根拠にも使っていれば `evidence_corrected` も続けて出る。訪問の変化を引き受ける読み手（`covers_visit`）で固定した訪問では `visit_changed` は出ず、書面に関わる変化だけが `evidence_corrected` になる（[束縛の仕様](homecare-document-context.md)）。直すには生成をやり直す（人が書いた項目は残る）。
- 作り手が読んだ人の選択（`reading.choice`）が、見せている値（下書きか確定版）と違うか、使わなかった選択を人が保存し直していれば `selection_changed` になる。直すには生成をやり直す。
- 下書きの束縛は開いたときに入力 digest を計算し直して確かめる。合わない束縛と、固定していない行を項目の根拠に挙げる束縛は使わない（`invalid_binding`）。入力 digest の計算（B01）が変わると、前の形の束縛は `invalid_binding` になる。生成をやり直すと直る。
- 作り手の無い種別（モジュールが無効）の下書きは、根拠を読めないので照合しない。読むことはでき、問題として `drafter_unavailable` を返す。

## 非目標

- 確定・訂正・出力・提供（B04、`homecare-document-lifecycle.md`）、候補の検査の規則（B03、`homecare-document-checks.md`）、文書を開く経路（C 系列）。
- 推論の入口（`homecare-local-inference.md` の「入口と枠」）。`candidates` は職種が推論を呼ぶ場所を決めるだけで、渡す項目の宣言・枠・回数の上限・使ったモデルの記録は入口の側が持つ。
- 施設・患者本人を提供先にする文書。提供先は関係事業所に限る。
