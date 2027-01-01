# 在宅台帳の職種モジュール契約

この文書は、在宅台帳の共通コアが職種モジュールから受け取る宣言の正本である。対象は #620・#692 の基板で、個別機能の画面や読取りは各 issue がこの契約の上に実装する。

## 有効なモジュール

- 職種モジュールの集合は3つに分ける。この版に同梱する集合（`homecare_catalog.shipped()`）、その導入で利用を許可する集合（`homecare_catalog.permitted_modules()`）、`config.json` の `homecare.modules` から起動時に有効と解決する集合（`homecare_catalog.configured(cfg)`）である。`configured` は保存済みの設定を書き換えず、同梱・許可・形式のどれにも合わない一覧を薬局へ置き換えずに拒む。
- v1.6.0 の製品導入では、1台につき1つの薬局です。`mcs_config.INSTALLATION_MODULE` は `pharmacy`、導入機能のカタログを読む前の表示名は `INSTALLATION_LABEL` の `薬局` で、利用を許可するのも `pharmacy` だけです。初期設定後に事業所や職種を切り替える操作はありません。同じ薬局の職員は交代できます。
- 従来の `config.json` で `homecare.modules` を省略した場合も、`["pharmacy"]` を指定した場合も同じです。空の一覧や重複、未知の職種、許可されていない職種、複数の職種を指定すると、構成チェック・起動・職員登録を止めます。
- 常駐起動、台帳を使う手動起動、職員登録、設定表示、状態表示（meta）は同じ解決結果を使います。手動起動で `--homecare-module` を付ける場合は、設定と同じ職種を同じ順序で指定できます。設定を上書きすることはできません。職員登録の事業所の職種は1つで、有効にした複数の機能モジュールとは別に扱います。有効な一覧は機能の構成で、事業所の職種を示すものではないため、職員登録は一覧との一致を要求しません。
- この版に同梱する職種は `homecare_shipped.SHIPPED` だけで宣言し、`homecare_catalog.AVAILABLE`・バックアップの台帳・配布前の検査はその宣言から導く。新しい職種を同梱しても、利用できる職種は増えません。共通基盤の試験では、合成職種を `AVAILABLE` と許可集合へ Python の monkeypatch で注入し、`Registry` に複数の合成職種を渡します。設定・CLI・環境変数に試験用の解除手段はありません。試験では、過去の記録を読み取れることと、職種をまたいで操作できないことを確かめます。

## モジュールが宣言するもの

`homecare_modules.Module` は次の宣言を持つ。符号はすべて `<module>.` で始める。core が職種名や職種固有の意味を持たないようにするため、名前空間の外の符号は登録時に拒む。例外は `errors` と `check_rules`、core の共通資格を指す `shared_qualifications`、モジュール全体の名前を表す `audit_nouns` の `<module>`、案内項目の `setup_topics`（`<module>` または `<module>-...`）である。

| 宣言 | 用途 |
| --- | --- |
| `migrations` | モジュールの forward-only 移行 |
| `setup_topics` | 導入案内（`mcs setup guide`）の職種固有の項目。項目名は `<module>` または `<module>-...` とし、共通の案内はモジュールに入れない |
| `profile_rows` / `profile_checks` | 患者プロフィールへ足す職種固有の欄と、欄をまたぐ検査。ページ・グループ・行の並び・キー・表示名・型・選択肢を宣言し、core が有効なモジュールの宣言だけを投影する。キーは保存上のflatな名前で、core・別モジュールと重複できない。モジュールを無効にしても保存済みの値は消えず、表示・入力・検索からは外れ、履歴は同梱の宣言から表示名を引く。検査が読むキーは core か自分の欄に限る |
| `qualifications` | 職員の資格。同じ表示名の資格が2つになる宣言は、登録時に拒む |
| `shared_qualifications` | 複数の職種で使う共通の資格のうち、このモジュールが使うもの。符号と表示名は core の `SHARED_QUALIFICATIONS`（`core.nurse` 看護師・`core.assistant_nurse` 准看護師・`core.physician` 医師）だけが持ち、ほかの符号は拒む。選べる資格（`meta.qualifications`）には、有効なモジュールが宣言したものだけが1回ずつ入る。`roles` と `done_requires` で指定できるのは、自分の資格・宣言した共通資格・`core.clerk`・`core.other` である。無効にしたモジュールの資格も職員に残り、表示名は同梱の全モジュールの `meta.qualification_labels` から引く |
| `roles` | 患者ごとの担当の役割 |
| `visit_kinds` / `done_requires` | 訪問の種類と、実績を記録できる資格。登録で選べる種類は、core と有効なモジュールの宣言だけ。記録済みの訪問の表示名は `Registry.visit_kind_label(種類)` が同梱の全モジュールの宣言から引き、どこにも宣言がない種類は「訪問」と出す。`meta.visit_kind_labels` は、無効にしたモジュールに訪問の種類があるときだけ付く |
| `companion_requires` | 実施済みの訪問で、同行の職員にも求める資格（訪問の種類ごと）。既定は空で、宣言のない種類では求めない |
| `visit_cause_targets` | 訪問のきっかけにできる台帳の種類（`VisitCauseTarget`）。表示名・種別・使えるきっかけ・照合関数を持ち、所有元は宣言したモジュールである。照合関数は患者・番号・版（旧形式だけ `None`）を受け、その版が今も選べる記録かを答える。同じ種類を1つのモジュールが2回宣言したり、形や照合関数の署名が合わなければ登録時に拒む |
| `evidence_sources` | 患者内の根拠検索に出す台帳の検索元（key → `EvidenceSource`）。表示名・`rows`・その検索元だけへ渡す照合項目 `params` を持ち、所有元は宣言したモジュールである。`chat` は core の検索元なので宣言できない。点を含む key は `<module>.<name>` の形で自分の名前空間に置き、点を含まない key は薬局の既存名（`records`・`prescriptions`）のような互換名だけに使う。同じ key を2つのモジュールが宣言した構成は登録時に拒む |
| `local_chat_adapter` | 常駐画面の HTTP 境界に置く職種固有アダプターのモジュール名。core は import せず名前だけを持ち、常駐サーバーはその職種が有効なときだけ import する。バイナリの写真受付のような JSON 経路に載せられない処理だけを置き、写真そのものは保存しない |
| `local_chat_assets` | 常駐画面の職種固有JS・CSSの所有と読込位置（`local_chat_assets.ModuleAssets`）。core は形を解釈せず、資産サーバーが有効な職種構成ごとに検査して使う。薬局の同梱資産は配信側の既定宣言を使い、新しい職種は自分の宣言を渡せる |
| `patient_state` | 患者の時系列状態として採用する報告項目（`patient_state_contract.PatientStateModule`）。職種・表示名・項目 key と表示名・項目ごとの上限・全体の保持件数を持つ。core は形だけを受け渡し、患者の集約・通知・抽出の共通処理が出所・主体・日付・否定・訂正・重複・未取得を処理する |
| 照合の寄与（`Collation`） | 書面・録音の確認で職種固有の照合を行うときの寄与。`homecare_precheck.Collation` は提供元・対象・実行結果（`executed` / `failed`）を持ち、寄与のない構成では drug/amount の照合種別は働かず処方の不一致や薬局向けの案内を出さない。`failed` は不一致を出さず、確認を省略せず原文での再確認の案内を残す。録音の確認の照合は薬局モジュールの資産と API に閉じ、共通業務側は職種名を比較しない |
| `semantic_rubric` | 意味解析の職種ルーブリックの宣言（`semantic_rubric_contract.SemanticRubric`）。チャンクごとに必須とする区分・fact kind と区分の対応・要約の表示区分とラベル・職種宛ての依頼や回答待ちを問う評価命題（薬局の P08/P09）を宣言する。共通の事実・出典・否定・条件・時点・薬剤情報の抽出は共有のままで、職種の宣言は必須とする採点と表示だけを決める。薬局の宣言は従来の値を一字も変わらず再現し、候補指紋・保存済みの意味・評価IDは動かない。core は形だけを受け渡し、解析系は `semantic_rubric_configuration` で職種の API・画面・台帳機能を import せずに解決する。既存の `pharmacy_cues` は薬局職種の所有で、抽出監査の薬局の品質点検と外部出力の区分検証に限って使う |
| `notify_profession` | 通知の職種の宣言（`notify_profession_contract.NotifyProfession`）。未担当の患者を全員の患者とする既定の資格コード（`None` なら未割当を誰にも広げない）、朝のまとめ・定期まとめ・ダイジェストで自職種宛の依頼と服薬の話題を載せる区分のアイコン・表示名・説明、「〜宛の依頼に返信記録なし」の職種名を宣言する。区分キーはモジュールの owner 名で、薬局は `pharmacy` のままなので保存済みの記録と一致する。core は形だけを受け渡し、通知系は `notify_profession_configuration` で職種の API・画面・台帳機能を import せずに解決する。訪問前準備はこの宣言を使わず、薬剤師の記録だけを根拠にする |
| `unanswered` | 未応答の検出の宣言（`unanswered_contract.UnansweredModule`）。自職種宛ての依頼の未応答（`request`）と自事業所発の照会の返事待ち（`inquiry`）を分けて持ち、種別キー・役割表示・通知の表示名・照会の宛先職種と対象の種類・照会の判定を宣言する。検出・再判定・通知表示は同じ宣言を読み、薬局の2種別は薬局の宣言が正本である。core は形だけを受け渡し、宣言の解決は職種の API・画面・台帳機能を import しない |
| `urgent_kinds` / `regular_kinds` / `record_kinds` | `visit_kinds` のうち、緊急の訪問、定期の訪問、訪問記録を伴う訪問。事業所レポートと台帳の統計はこの宣言で数え、種類の名前では判定しない。宣言していない種類や、定期と緊急の両方に入る種類は登録時に拒む。どちらにもない種類は、どちらの件数にも入らない。`record_kinds` は資格の条件（`done_requires`）とは別の宣言で、事業所レポートの `documents` のフックには自分のモジュールの `record_kinds` に当たる実施済みの訪問だけを渡す |
| `report_words` | 部屋の投稿を自分の訪問の報告と読む語。`Registry.report_words_for(種類)` が、訪問の種類を宣言したモジュールの語だけを返す。語のないモジュールや無効なモジュールの訪問には候補を作らない。core の種類（`core.other`）には有効な全モジュールの語を使い、どのモジュールにも語がなければ語では絞らない |
| `visit_counting` / `week_first_day` | 月・週の回数に数える訪問の種類と、週の回数を数える週の始まりの曜日（`date.weekday()` の番号。既定は月曜の0、薬局は日曜の6）。週の始まりは `homecare_records.week_start` で求める。職員ごとの週の確認では、集まりの名前だけで対象を推測せず、適用日つき規則の `group` が指す集まりを使う |
| `visit_limits` | 訪問の数え方と上限の宣言（`CountRule`）。数える種類・単位（`visits` 回数、`days` 日数。既定は回数）・対象（`patient` か `staff`）・期間（`week` か `month`）・上限・表示名を持つ。日数では同じ日の複数の訪問を1日と数え、翌日に終わる訪問は開始日に数える。中止は数えない。上限があれば、予定チェックが超えた週・月を種別 `<module>_<符号>` で出すので、同じ種別の表示名を `check_rules` に宣言する。集計は `homecare_counting.py` が行い、期間の端の週・月は選択期間内の訪問だけを数える。`visit_counting`・`visit_limit_rules` とは別の宣言で、統計の一般の職員負荷や職種固有の週の確認には使わない |
| `visit_limit_rules` | 適用開始日つきの訪問回数・間隔の目安（`homecare_visit_limits.Rule`）。`group` は規則を適用する訪問の集まりを識別し、`unit` は規則の種類、`count_unit` は回数か日数、`since`・`source` は適用開始日と根拠を持つ。`unit` が `staff` の規則は、統計の職種固有の週の確認がモジュールごとに評価する。この規則の `group` は `visit_counting` の集まりを指し、なければ登録時に拒む。主担当の予定と実施だけを対象にし、同行は一般の勤務負荷だけに数える |
| `outlook_kinds` | 見込み日の種類の符号と表示名。実際の日付は `api.outlook` が返す |
| `notices` | お知らせの規則の符号と表示名。重さも決めるときは `{"label": 表示名, "priority": "high"}` の形で書く。表示名だけなら `normal` になる。行は `api.notices(db, today)` が返す。行に `supersedes: "core.no_next_visit"` を付けると、同じ患者の「次の訪問が決まっていない」のうち、そのモジュールの分だけを置き換え、画面はその行にも「訪問を予定する」を出す。`due` は、`visit_id` があれば「予定日」、なければ「見込み日」と表示する。フックの読取りに失敗したときは置き換えない。お知らせに出さない患者は `api.notice_tallies(db, today)` が `{"label": 見出し, "patients": [{"patient_id": …}]}` の並びで返し、画面は人数で示す。`patients` の行に真偽値 `recorded` を付けると「n件中m件」と示す。この人数は、お知らせの件数・統計・日次ダイジェストに入らない。薬局の3規則は、設定で有効にしたものだけが行を返す（#627）。設定で無効にできる規則を持つモジュールは、`api.notice_rules_off(db)` でいま無効の符号を返す。連絡の記録（#655）は、無効にして消えたお知らせと、`supersedes` で置き換えられたお知らせを、台帳の変更で消えたものとして扱わない |
| `schedule_checks` | 予定チェックの規則の符号 |
| `importers` | 外の情報を在宅の台帳へ取り込む処理の符号。薬局の取込みは、MCS の台帳にある投稿を読む。宣言したモジュールは `api.run_importer(code, ledger_db, homecare_db, registry, *, limit)` を持つ（無いと `Registry` が拒む）。複数の取込みを有効にできる |
| `suggesters` / `drafters` | 候補を作る読取りの符号と、下書きを作れる文書種別の符号。`drafters` の作り手は `api.DRAFTERS`（種別 → `homecare_document_pipeline.Drafter`）に置く |
| `api.DOCUMENT_CHECKS` | 文書の候補の検査（名前 → 関数。`homecare-document-checks.md`）。`Module` の項目ではなく `api` に置き、名前は `<module>.<name>` の形で、自分のモジュールの名前で始める。スキーマの項目が、登録されていない検査を挙げていれば `Registry` が拒む |
| `api.DOCUMENT_TERMS` | 薬名・診断・重要度の語を読む関数（文書の種別 → 関数。`homecare-document-feedback.md`）。候補の修正の分類にだけ使う。確定の書込み transaction の中でも呼ぶので、文面だけから短時間で結果を決め、台帳・ファイル・通信に触れない。`Registry` は形を確かめず、形の違う登録は無いものとして扱う |
| `api.DOCUMENT_ADAPTATIONS` | 文書の表し方のうち、改善候補にしてよいもの（key → 型付きの宣言。`homecare-document-feedback.md`）。自由文の型は許さない。承認した値は、管理者が適用したときだけ作り手の `reading.style` に渡る。`Registry` は形を確かめず、候補の読取りと集約のときに拒む。生成では拒まず、標準の表し方で作る |
| `outputs` | 印刷・CSVに出す帳票の符号（60字まで）と表示名。帳票の中身は `api.REPORTS` に置く（「帳票」を参照）。符号だけの宣言もできるが、出力はできない |
| `document_open_settings` | 文書の種別ごとに、新規作成を許可する自モジュールの真偽設定を指定する。指定がない種別には設定による制限がない。`meta.open_documents` は新規作成できる種別だけを返し、該当がなければ省略する。保存済みの文書を読むための `documents` は残る |
| `documents` | 型付き文書種別の宣言（#1101）。`homecare_document_contract.Schema` の並びで、種別は `<module>.` の名前空間を持ち、版ごとの項目・生成方式・確認条件・対象は文書契約（`homecare-document-contract.md`）のとおり。`drafters`・`outputs` の符号宣言とは別に、文書の構造と版を担う |
| `event_kinds` | 訪問以外の予定の種類 |
| `meeting_kinds` | 患者の会議の種類。種類ごとの項目は `api.MEETING_FORMS` に置く（「会議の種類ごとの項目」を参照） |
| `unavailable_events` | `event_kinds` のうち、その時間は訪問に出られない予定として警告に使う種類 |
| `system_actors` | 定期ジョブや取込など、人でない実行者の符号と `SystemActor`（表示名と、書いてよい監査の種類。`.` で終わる符号はその下の種類すべて） |
| `settings` | システム設定のキーと宣言（表示名・型・既定値・範囲・権限の印。形は `homecare_settings.py` の説明のとおり）。core の設定は `CORE_SCHEMA`、薬局は `pharmacy_settings.py` |
| `errors` | モジュールの経路がブラウザへ返してよい固定のエラーコード。従来の文字列を変えないため名前空間の検査はせず、2つのモジュールが同じコードを宣言すると `Registry` が拒む |
| `check_rules` | 予定チェックの判定の種別（`api.schedule_checks` が返す `rule`）と表示名。種別は保存済みの確認記録のキーなので従来の綴り `<module>_` のまま変えず、この接頭辞で始まることを検査する。画面は `describe` の `check_rules` から表示名を、モジュールの画面スクリプトの `checkExplanation`・`checkHelp` から説明文を出す。`visit_limits` の判定は、モジュールの説明文がなければ共通の説明文（数・上限・単位）を出す |
| `transitions` | 記録の状態と、状態ごとに変えてよい先の表。符号は `<module>.<record>`。形の検査と判定は `homecare_states`、表そのものは各モジュールが持つ（「記録の状態」を参照） |
| `code_labels` | 記録に保存する符号の表示名。符号は `<module>.<record>.<column>` で、値は保存する符号 → 表示名。訪問の状態（`core.visit.status`）と処方の取消しの理由（`pharmacy.prescription.void_kind`）を宣言している |
| `record_retention` | 記録の種類ごとの保存期間（`RecordRetention`）。符号は `<module>.<record>` で、表示名・期間の設定・完結の日の読取りを持つ（「記録の保存期間」を参照） |
| `workflows` | 利用者ごとの工程（`Workflow`）。符号は `<module>.<workflow>`（全体で32文字まで）で、状態と表示名・遷移表・最初の状態・期限・必要な資格を持つ（「利用者ごとの工程」を参照） |
| `external_visit_kinds` | 他の事業所の訪問の種類の符号と表示名。core の4種類（`homecare_external_visits.KINDS`。往診・訪問看護など）は保存済みの符号のままで接頭辞を付けない。新しい予定に選べるのは core の4種類と有効なモジュールの種類だけで、宣言にない種類は `invalid_fields` で断る。無効にしたモジュールの種類の予定は残り、表示名は同梱の全モジュールの宣言から引く（`external-visits` の `labels`）。種類を変えなければ、日程やメモの変更と取り下げもできる。取り下げた予定を有効に戻すことは、新しい予定と同じく `invalid_fields` で断る |
| `received_kinds` | 受け取る文書の種類（`ReceivedKind`）。符号は `<module>.<種類>` で、表示名と、期限の何日前から知らせるかの設定（`warn_days`。自分の `settings` にある0〜366日の整数）を持つ。指示書なら `order` を付け、有効期間の上限（`max_days`・`max_months` のどちらか一方）も書ける。上限を書けるのは指示書だけである（「指示書の型」を参照） |
| `delivered_kinds` | 患者・家族へ交付した文書の種類（`DeliveredKind`）。符号は `<module>.<種類>` で、表示名と交付方法の順序付きの集合（`methods`）を持ち、必要なら版の設定（`version_setting`）と版を進める設定（`version_triggers`）を持つ。`methods` は core の `DELIVERY_METHODS` から1つ以上を重複なく選ぶ。一覧・初期値・書込はこの宣言だけを使い、無効化したモジュールや現在は選べない方法の履歴は保存済みの符号の表示名で読む（「交付した文書の台帳」を参照） |
| `communication_subjects` | 施設・関係機関へ伝える内容の種類。`{"<module>.<種類>": 表示名}` で、符号は60文字まで。宣言したら `api.communication_subjects` が必要（「伝達と確認の記録」を参照） |
| `contact_purposes` | 連絡の記録の用件（`homecare_contact_texts.ContactPurpose`）。符号は `<module>.<purpose>`（全体で60文字まで）で、表示名と、相手に伝える文面の書式を持つ。書式に使える項目と、項目ごとに渡してよい相手の区分は core の `homecare_contact_texts.FIELDS` が決め、モジュールは項目を足せない。知らない項目を使う書式は宣言の時点で拒む。無効にしたモジュールの用件は選べないが、記録済みの用件の表示名は同梱の全モジュールの宣言から引く |
| `audit_kinds` / `audit_nouns` | 監査ログに出す表示名。`audit_kinds` は監査の種類の全体（`<module>.<record>.<verb>`）の名前、`audit_nouns` は記録（`<module>.<record>`、またはモジュール全体の `<module>`）の名前で、共通の動詞と組み合わせて「処方の登録」のように出す。`homecare_history.kind_label` が core の名前を先に、次に同梱の全モジュール（`bundled`）の宣言を引くので、無効にしたモジュールの記録にも名前が出る。どちらにもない種類は「その他の操作」と出し、内部の符号は出さない |
| `room_confirmation` | 職員が確認した部屋だけを取込みに使うモジュールで真にする。有効なモジュールのどれかが真なら、患者の画面は未確認の部屋の確認を求める。既定は偽で、薬局は真 |
| `statistics` | 統計の画面へのモジュールの寄与（#1025）。`LABELS`（事業所の件数の節の表示名）、`office_counts(db)`、`overview(db, day, month_start, month_end)`（台帳の統計の `patients`・`records` へ足す項目）、`office_report`（日付つき事業所レポートのフック。`office_report_homecare.py` の説明のとおり）を持てる。各寄与は自分の表だけを読む（薬局の `coverage_rows` は core の保険の表を読む）。自分の表が1つも無い台帳では、例外を出さずに「該当なし」を返す（`office_report` の節は足さない）。表の一部だけが無いときは「該当なし」にせず、読取りの失敗として扱う。統計のキーは従来の名前のまま接頭辞を付けず、core や別のモジュールと同じキーを出すと集約が拒む。表の有無で答えてきた従来の挙動を保つため、統計は有効・無効を問わず同梱の全モジュール（`bundled`）に尋ねる。薬局は `pharmacy_statistics.py` |


## 患者プロフィールの投影

患者プロフィールの共通の事実（本人・生活・連絡先・入室方法・アレルギーなど）は core が持ち、職種モジュールは同じキーを再宣言しない。薬の管理のうち複数の職種が読む事実も core に残し、受取状況・処方期間の日付検査・残薬の工程・調剤の準備など、職種が入力する固有の欄は `profile_rows` と `profile_checks` に寄せる。

- `profile_rows` の各宣言は `page`・`group`・`rows` を持つ。既存のページ・グループに足すときはそれぞれの安定キーを書き、新しいページには `page_title`、新しいグループには `group_title` を添える。新しいグループの位置は既存グループのキーを `before_group` に書いて宣言し、省略時はページの末尾に置く。`rows` は画面の行ごとの項目の並びで、項目は `key`・`label`・`kind`（`text`・`select`・`multi`・`date`・`time`・`tel`・`textarea`・`age`）、選択肢または文字数、`multi` の排他選択を持つ。core はこの並びを変えず、固定のページ数や項目数を仮定しない。
- 投影では各項目に所有元 `owner` を付ける。core の項目は `core`、モジュールの項目はそのモジュール名である。有効でない所有元の項目は、患者読取り・シート・検索・編集画面・下書きに出さず、書込みも `invalid_fields` で拒む。保存済みJSONからは消さず、再度有効にすると同じキーで読める。表示名が同じでもキーが違えば別の項目で、キーが同じ項目を2つの所有元が宣言した構成は登録時に拒む。
- 部分更新は送られた項目だけを検査し、送られなかった既存値を保つ。保存直前の患者の版と操作者は従来どおり患者更新の共通経路が検査する。`profile_checks` は core の項目か自分の所有する項目だけを読み、日付の前後（`date_order`）と選択に矛盾する入力（`choice_forbids`）を宣言できる。無効なモジュールの検査は実行しない。
- 監査ログは無効になった所有元の過去の値も読めるよう、同梱のモジュールの宣言から表示名を引く。シートと印刷は同じ `profile_sections` を使い、検索も同じ投影だけを対象にする。
- 切り戻しは、旧来のflatなキーの読取りを残したまま追加の職種欄の宣言を外し、追加欄の編集を止める。保存済みJSONは移行しない。

## 連絡に結ぶ照会

連絡の記録が職種モジュールの照会を担うときは、番号だけでなく `inquiry_module`（職種）・`inquiry_kind`（対象種別）・`inquiry_id`・`inquiry_version` を同じ行に残す。続きの連絡は用件スレッドのこの複合参照を引き継ぐ。照会の回答または取下げで連絡を閉じるときは、患者IDとこの複合参照に一致する未解決スレッドだけを同じ transaction で更新する。同じ参照の未解決スレッドが2つ以上あるときは先着順で選ばず、どれも自動では閉じない。回答の訂正や取下げは台帳の現在版を名指すため送信時の版とずれることがある。職種は台帳の書込みが成功した後に限り、患者・職種・対象種別・番号が同じ未解決スレッドが1つに定まるときはそのスレッドが持つ送信時の版で閉じる。有効な返事の行より後に始まった折り返し待ち・返事待ちは、回答後の続きの用件なので回答の訂正や取下げで閉じない。種別・版を持たない旧薬局の行は、所有元が薬局と分かる範囲で従来どおり読み、所有元のない行を別の照会とみなさない。

`api.inquiries_for_contacts(db, patient_id, refs)` は、その患者について core が表示しようとしている参照だけを読む。`refs` の各項目は `kind`・`id`・`version` を持ち、旧行では `kind`・`version` が `None` になることがある。返り値は `{(kind, id): row}` とし、row には少なくとも `kind`・`id` に対応する符号、現在の `version`、候補の短い件名 `subject`、連絡画面へ出す項目の並び `fields`（`[[表示名, 値], ...]`）を入れる。モジュールは自分の表だけを読み、core は `target_drug` など職種固有の項目名を解釈しない。読取りに失敗したモジュールの用件は、別のモジュールの同じ番号で埋めず、一部未取得として扱う。

新しい監査の種類を足すときは、core の種類なら `homecare_history.py` の `KIND_LABELS` か `_KIND_NOUNS` に、職種の種類ならそのモジュールの `audit_kinds` か `audit_nouns` に表示名を1行足す。

設定の画面は、設定の見出しを `describe` の `modules` の `label` から「薬局設定」のように作る。

バックアップで数える表は、各モジュールの表の宣言の `BACKUP_TABLES` に書き、新しいモジュールは `mcs/homecare/homecare_backup_tables.py` の `DECLARED` に1行足す。更新ツールとヘルスチェックが画面や経路を読み込まずに済むよう、ここだけは `homecare_catalog` を通さず直接並べている。

`Registry` は、有効なモジュールとは別に、この版に同梱する全モジュール（`homecare_catalog.AVAILABLE`）を `bundled` として受け取る。無効にしたモジュールの設定キーは `module_disabled` で拒み、その過去の変更の履歴には宣言の表示名を出す。`bundled` を渡さずに作った `Registry` は、渡されたモジュールの宣言だけを知る。core は職種のモジュールを import しない。同梱の全モジュールの宣言が要るバックアップの確認（`homecare_store`）・復元後の担当の引継ぎ（`homecare_sessions`）・推論の準備と実行（`homecare_inference_runs`・`homecare_inference_worker`）は、関数の中で `homecare_catalog` を import する。バックアップの確認は、数える表の一覧の `homecare_backup_tables` も import する。`ci/gates.py` の `homecare_core_neutral` は、`core/` のファイルに書かれた import 文を調べ、`mcs/homecare/` のうち `core/`・`eval/` とこの2ファイル以外（下位フォルダーを含む）の import を不合格にする。`importlib` による import と、`mcs/homecare/` の外のファイルを経由した import は検査しない。エラーコードは、core の `ERRORS` に加えて、有効なモジュールが宣言したものを `homecare_api.read`・`write` がブラウザへ返し、それ以外は従来どおり `bad_request` に伏せる。

`documents` の解決は1つの契約に集約する（#1101）。`Registry` は同梱の全モジュール（`bundled`）の文書スキーマを `homecare_document_contract.Contract` へ載せ、`document_contract` として持つ。これは `bundled` を渡した構築に限る — `bundled` を省略した Registry は与えられたモジュールの宣言だけを知り、無効なモジュールの確定済み文書は解決できないので、本番の構築は常に同梱モジュールを `bundled` に渡す。無効にしたモジュールの確定済み文書は種別と版の読み方を失わない（データは消えない）一方、新しく書ける種別の一覧である `describe` の `documents` には有効なモジュールの種別と版だけが出る。同じ種別の対象（`subjects`）は、最も新しい版の宣言を `document_subjects` に出す。確定の条件（`confirmation`）と項目の資格（`Field.qualification`）は、同梱のいずれかのモジュールが宣言する資格・役割だけを名指せ、未知のものを名指す宣言は登録時に拒む。名前空間の検査で別モジュールは同じ種別を宣言できないので、種別+版の重複は1つのモジュールの内側でだけ起こりうる。登録と解決はこの経路だけを通し、core が職種固有の文書を import して直接知ることはない。文書の生成・確定・訂正・出力の経路自体は、後続の文書 issue（B系列以降）がこの契約の上に実装する。

職種の経路は `api/hc/<module>/` に置く。`sheet`・`outlook`・`visit_tasks` など、職種が使わない機能は省略できる。

- 職種の API に `ROUTES = homecare_registry.ModuleRoutes(READS, WRITES)` を宣言する。引数には、その API が公開する `READS` と `WRITES` の表をそのまま渡す。書込みで患者の番号を別のキーでも受け取る場合は、`patient_keys` にそのキーを並べる。
- core は患者の範囲を検査してから、表に登録した各経路の関数を直接呼ぶ。職員の認証状況は `ctx.actor_context` に渡す。`ROUTES` を持たない従来の職種では、同じ範囲検査の後に `api.read` または `api.write` を呼ぶ。`api.write` には `actor_context` を受け取れる場合だけ渡す。
- HTTP で受け付ける引数や本文の上限などを指定する場合は、[HttpRoutes](../../mcs/homecare/core/homecare_http.py) を職種の `Module` の `http` に渡す。経路名には `api/hc/<module>/` の後の部分だけを書く。ここに指定できるのは API に登録済みの経路に限る。[薬局の宣言例](../../mcs/homecare/pharmacy/pharmacy_http.py)も参照する。

患者内の根拠検索（#1996）では、患者・職員・閲覧範囲・期間・ページ継続・詳細表示の再照合を core が受け持つ。`chat` は core の検索元で、職種モジュールがなくても本人の部屋の公開済み投稿を期間と範囲で検索する。職種の検索元は、有効なモジュールの `evidence_sources` に登録された key だけが使え、未登録の key は台帳を開く前に `bad_search_filter` で拒む。`describe` の `evidence_sources` は同じ有効な key と表示名を画面へ返し、画面の一覧とサービスの両方がサーバーの返す登録を正として使う。`rows` は自分の表だけを読み、`(日付または時刻, 文書番号, 行番号)` の総順序、版と記録時刻の metadata、表示項目 `(表示名, 本文)` を返す。core は職種固有の項目名や照合条件を解釈せず、`params` に挙げた項目だけをその提供元の `rows` へ渡し、ほかの検索元や `chat` には渡さない。検索語の一致・件数・期限・continuation token・詳細 token は共通に処理する。薬局の `records`・`prescriptions` は既存の key と結果を保ち、新しい職種は `clinic.orders` のような名前空間付きの key を登録する。検索できない検索元はほかの検索元や手入力を止めない。

患者の時系列状態（#1973）では、職種の `patient_state` は軽い値だけを宣言し、その宣言の解決は職種の API・画面・移行・台帳機能を import しない。`patient_state` を持たない職種は患者状態の集約・通知・抽出へ項目を足さない。項目 key は抽出済みの `patient_context` の detail key を選ぶだけで、共通側に処方や職種名の判断を足さない。同じ key を複数職種が採用してよく、行の fingerprint と抽出参照は所有職種で区別する。従来の薬局9項目だけの構成では fingerprint・順序・`pharmacy_state` の形と抽出参照を変えず、2つ目の職種は集計世代と抽出 frame の識別へ入り、薬局宣言の変更は集計・抽出に効く部分だけがそれぞれの識別へ入る。互換の判定には導入時の薬局宣言を凍結した写しを使い、後で薬局宣言を変えても無変化の構成と混同しない。集約は職種ごとに全体の保持件数と項目ごとの上限を適用し、薬局の既存の `pharmacy_state` には owner を足さない。通知は職種の表示名で節を分け、原文が今も同じ項目を示すときだけ出す。抽出参照は、参照を固定した時点の職種を保持し、現在の有効職種だけで参照先の有無を狭めない。

未応答の検出（#1974）では、職種の `unanswered` は軽い値と照会の判定の名前だけを宣言し、その宣言の解決は職種の API・画面・移行・台帳機能を import しない。自職種宛ての未応答と自事業所発の返事待ちは別の判定で、他職種間だけの投稿と本人・家族宛ては対象外とし、宛先不明は不明のまま残す。対象の種類は宛先の値全体の一致だけで、薬剤名や部屋名のような内容の語から担当職種を決めない。検出時と再判定時は同じ宣言を使い、通知文・解消理由・画面の表示名は宣言の値で比較する。属性なしの過去行は保存済みの種別キーでそのまま読め、薬局の宣言は従来の種別キー・文言・対象をそのまま再現する。宣言を持たない職種は未応答の検出を増やさず、合成の職種の宣言は本番の通知系に接続しない。

全体検索から職種の台帳へ戻る画面側の登録（#1997）では、`hc.registerModule` の `search` が検索 key・表示名・台帳の section・番号項目を宣言する。同じ検索 key を別の職種が登録したときは、後の登録で上書きせず登録時に拒む。版や行まで照合する種類は `target` に `{name, version, lines, reload}` を宣言し、共通側は対象名だけを使って未確認の理由を表示する。行の照合と再読込の要否はモジュールの宣言と行が持つ hook に委ね、共通側に処方・指示などの職種名や項目名で分岐する処理を置かない。版・行を照合する行は `registerRecord` の所有モジュール名でも区別し、別の職種の同じ番号を開かない。保存応答の再照合も、処方の行のように職種固有の項目はその画面の `matchesReview` が行い、共通の `saveRecord` は番号・版・患者だけを見る。

まちそいの静的資産（#1970）では、配信の前に必要な所有元と読込位置を `local_chat_assets` の `ModuleAssets`・`AssetGroup` で宣言する。ブラウザーの `hc.registerModule` は配信されたあとの部品登録なので、どの JS・CSS を配るかの判断には使えない。core のファイルは所有元 `core`、職種のファイルは既存の共通ファイル名を指す `before` の直前へ、宣言した職種のまとまりとして入れる。同じファイルを2つの所有元が宣言する構成、順序の循環、宣言していない位置への参照、欠落したファイルは拒む。有効な職種の一覧から1つの `AssetLayout` を作り、通常配信・常駐バンドル・体験版の生成・DOM検査が同じ順序を使う。無効な職種の JS・CSSは HTML にも個別配信にも含めず、動的URLや利用者入力からコードを読まない。バンドルのプロセス内キャッシュは職種構成と静的宣言ごとに分け、ブラウザー再検証と画面の build 識別は資産そのもののbytesから作る。どちらにも患者・職員のデータを入れない。

実行時の画面部品登録（#1971）では、`hc.registerModule` がエラー文・拒否符号・lookup/date付き操作・互換タブ・監査表示・全体検索 key の所有元を職種ごとに追跡する。同じ職種から複数ファイルへ分かれた追記は許すが、core または別の職種が登録済みの key を後の職種が上書きするときは、フックや共通表を一部だけ変える前に登録を拒む。共有で使う語は core の既存定義を使い、職種側で同じ key を上書きしない。動的 getter は登録後も生きたまま読み、登録時に読めた key と後の読取りで現れた key の両方を同じ規則で検査する。

画面側の利用可否は登録の有無と分ける。`moduleState` は `unloaded`（資産未読込）・`meta_unfetched`（meta未取得）・`disabled`・`enabled` を区別し、`moduleForKind` は enabled の所有職種だけを返す。`visitModules` は種類のない対象を所有者なしとして扱い、`core.` の種類と namespace を持たない従来の core の種類では有効な全モジュールの寄与を許し、職種の種類ではその所有モジュールだけを返す。今日・患者・予定・訪問・文書の共通画面はこの順に確かめ、無効な職種の操作・空タブ・件数・読取りを作らない。薬局の事務と薬剤師の差のような職種内の許可は、モジュールが宣言する許可 hook とサーバー側の権限で判断し、表示制御だけを権限の根拠にしない。

対象を選んだ訪問では所有モジュールだけを呼び、訪問を選ばない患者単位の事前確認では `previsit` のように対象なしを受け取る hook に限り有効な全モジュールを呼ぶ。職種が自分で管理する記録番号は owner-local とみなし、画面内の照合・再読込では番号だけでなく所有職種と対象種別も条件に含める。同じ番号の記録が複数職種にあっても印・履歴・遷移を取り違えない。

職員交代・範囲変更・対象変更・meta/設定の再読込では、操作者と範囲だけでなく meta の実体・有効職種の並び・操作者の資格と権限も読取りガードに含め、旧応答を新しい画面・職員・職種構成へ適用しない。書込み水準は画面の帰属を示す範囲ガードではなく、読み書きを実行する操作者ガードと各画面の書込可否で再確認し、権限を失った入力は残したまま送信しない。未保存の下書きは既存の `leaveEditors` / draft 保護に委ね、形式を変えず他職員へ引き継がない。1職種の取得失敗はその職種の欄だけに示し、ほかの職種や手入力を止めない。

退院・施設からの復帰後の案内と紙面の表示（#1998）では、共通画面は職種名や処方の項目名で分岐しない。入院・施設への入居・不在の終了後に出す「確かめること」は、共通の「次の訪問の予定」に、有効なモジュールが `afterReturnChecks(context)` で返す確認事項だけを重複なく足す。`context` には起こった操作（`absence.end`・`residency.start` など）と分かっている患者・施設・種類を渡し、返答の失敗や配列でない値はそのモジュールの寄与を足さない。薬局だけが「持参薬」「処方の変更」を返し、薬局を無効にした画面ではこれらを表示しない。

確認画面の長い項目をページに分ける処理は共通の `reviewPager` フックで受け取る。`ui_kit` はページ番号・操作の位置・再測定の共通処理だけを持ち、処方の用法・調剤・改ページの判断は薬局側の `fitPrescriptionReview` に置く。共通だけのDOMに処方描画関数は存在せず、別の職種は同じフックへ自分のページ分けを渡せる。紙面は `care-paper` を共通の基礎クラスとし、印刷時に頁をまたぐ文書だけが `care-document-paper` を持つ。core の文書と既存の薬局計画書はこの印を保ち、薬局の既存文書は互換のため `pharmacy-document` を併記する。これにより、計画書のA4縦・頁番号・改頁は従来どおりで、印を持たなかった既存の薬局報告へは広げない。印刷用のページ番号・透かし・表の幅・文字拡大は共通CSSに残し、薬局専用のクラス（`rx-*`・`pharmacy-*`・調剤画面の名前を含むものに加え、薬局の記録確認・訪問報告・残薬・薬剤年表だけに使う接頭辞なしのクラス）は `pharmacy_prescription.css` に置く。調剤画面の横向き配置や患者レイアウトを共有するために必要な印は、職種名を持たない `board-screen`・`patient-layout-toolbar` とし、共通CSSはその一般名だけを読む。

`local_chat_adapter` のアダプターは `RAW_POSTS`（完全な経路 → handler）と、必要なら `signed_out(staff_id)` を公開する。常駐サーバーは有効なモジュールのアダプターだけから完全一致の経路を引き、宣言のない経路は実行しない。職員のログアウトでは、有効・無効に関係なく同梱モジュールのアダプターへ破棄を通知し、職員に結ぶ読取り状態を次の職員へ渡さない。薬局の写真読取りだけがこの宣言を使い、ほかの職種へ写真読取りを自動で広げない。

core から呼ぶ関数と引数は [homecare_module_hooks.py](../../mcs/homecare/core/homecare_module_hooks.py) に定める。`Registry` は同梱する職種ごとに、実装した関数がキーワード引数も含めて呼出しを受けられるかを確かめる。職種の API ファイルで定義した公開関数の名前が契約にない場合も、起動時に拒む。内部だけで使う関数の名前は `_` で始める。

見込み日を返す `outlook(db, patient_ids, today)` は `{patient_id, kind, date}` の並びを、患者と種類ごとに1行で返す。`kind` は `outlook_kinds` に宣言した符号だけを使う。必要なら、ほかに数えた日付の件数 `more`、補正の表示語 `adjusted`、印の表示語 `mark` を添える。見込みではなく記録済みの日付には `recorded: True` を付ける。この日付は「見込み日が近い順」の並べ替えに使わない。患者一覧の `homecare_outlook.for_patients` が次の訪問と合わせる。渡す患者は、閲覧範囲内で利用中の人だけにする。問い合わせの回数は患者数で変えない。core は種類の意味を持たず、並べる処理だけを引き受ける。フックの読取りに失敗したときや、契約に合わない行があるときは、モジュール名を `outlook_unavailable` で返す。

`visit_progress(db, visit_ids)` も省略できる。訪問ごとに `{phase, departed_at, onsite_at, version}` を返し、進みを記録できるがまだ無い訪問は `None`、記録できない訪問はキーを入れない。訪問数によらず問い合わせは1回にする。core は日の訪問一覧の `progress` に載せ、`phase` が `planned` 以外の訪問を経路の計算と提案で動かさない。

これら9つの宣言（`outlook_kinds`・`notices`・`schedule_checks`・`importers`・`suggesters`・`drafters`・`outputs`・`event_kinds`・`system_actors`）のうち、`event_kinds` と `unavailable_events` は職員の予定（`homecare_schedule`）で、`system_actors` は `system_audit` の検証で使う。予定チェックは `homecare_checks.py` が共通規則に加えて各モジュールの `api.schedule_checks`（薬局は `pharmacy_checks.py`）を呼び出して実行する。お知らせは `homecare_notices.py` が共通規則を計算し（複数モジュール時は `visit_kinds` ごとに分離）、候補作成は `homecare_post_suggestions.py`、取込は `homecare_mcs_import.py` と `pharmacy_cooperation_import.py` が担う。`outlook_kinds`・`notices`・`schedule_checks`・`importers`・`suggesters`・`drafters`・`outputs` の辞書宣言自体は、現時点では名前空間の検査と画面への一覧（`describe`）に用いる。ただし `outputs` は `api.REPORTS` の帳票の照合にも、`importers` は、定期処理の導出（`run_derive.py`）が有効なモジュールの宣言から `api.run_importer` を呼ぶ起動にも使う。宣言が無い構成では何も呼ばず、従来の理由 `pharmacy_module_disabled` で飛ばす。取込みは宣言の順に、それぞれ別の接続で動かし、1つが失敗しても次へ進む。1回に読む件数の上限（最大200件）は、有効な取込みの数で等分する（どの取込みも最低1件は読む）。時間も、残りをまだ動かしていない取込みの数で等分する。割り当てを使い切った取込みは次回へ持ち越し、余った時間は後の取込みへ回す。結果の `homecare_cooperation` は、取込みが1つなら取込みの戻り値そのまま、2つ以上なら符号ごとの戻り値になる。2つ以上のときは、エラーと持ち越しの記録にも符号を付ける。定型投稿の取得順・本文待ち・再照合は core の `homecare_post_imports.py` が受け持つ。モジュールは表の名前、投稿の判定、患者への反映を `PostImport` で渡し、表は自分の migration で持つ。`drafters` は文書の作り手の検査にも使う。`Registry` は、同梱の全モジュールの `api.DRAFTERS` について、種別がそのモジュールの `documents` と `drafters` の両方にあり、作り手が `collect` と `compose` を持つことを確かめ、違えば拒む。`drafters` だけを宣言して作り手を持たない符号は拒まない。生成に使うのは有効なモジュールの作り手（`document_drafters`）だけで、流れは `homecare-document-pipeline.md` のとおり。

`calendar_marks(db, patient_id, start, end)` も省略できる（#628）。患者1人の月のカレンダー（`api/hc/marks`）へ、`start` から `end` までの日付を `{date, kind, sign, label, detail, forecast}` の並びで返す。`kind` は `<module>.` で始める。`sign` は升目に出す1字、`label` は一覧に出す表示名、`detail` は補足（なければ空文字）、`forecast` は見込みなら `True`、記録済みの日なら `False`。訪問の印は core が返す。フックの読取りに失敗したときや、契約に合わない行があるときは、モジュール名を `unavailable` で返す。画面で日を選んだときの操作は、モジュールの画面スクリプトの `hc.modules[name].dayActions({patient, day, current, changed})` が部品を返して足す。

`facility_sheet(db, patient_ids, day)` も省略できる。施設の1枚（`api/hc/facility-sheet`）へ、`day` の時点の項目を `{patient_id: [項目]}` で返す。

- 項目は次の5つのキーだけを持つ。
  - `label`（表示名）と `value`（値）: 空でない文字。
  - `started_on`（開始日）: `YYYY-MM-DD` か `None`。
  - `caution`（注意点）: なければ空文字。
  - `basis`（根拠）: `{"kind": "<module>.…", "id": 行ID}` の並び。根拠になる行がなければ空にする。
- `patient_ids` は起動時の患者範囲に入る入居者だけで、hook はモジュールごとに1回呼ぶ。問い合わせの数を入居者の数で増やさない。
- 例外、形の違う項目、渡していない患者の項目があれば、core はそのモジュールの項目をすべて捨て、`unavailable` に名前を出す。
- 判断できないときは項目を省かず、確かめるよう `caution` に書く。
- 病名は載せない。core は保存・確定・印刷をしない。

薬局は `pharmacy_facility_sheet.py` で処方の変更点を返す。

## core の訪問

- 訪問（`visits`）は core が持ち、書ける欄は `homecare_visits.py` の `FIELDS` が決める。モジュールは種類（`visit_kinds`）、目的（`visit_purposes`）、緊急の種類（`urgent_kinds`）を宣言する。
- 読取り専用の旧台帳に目的の列がないときは、空の配列を返す。申し送りの追加（`visit_carryover.add`）は `request_key` で再送できる。同じ申し送りを同じ訪問で持ち越せるのは1回だけで、元の訪問を取り消した後も取り下げられる。
- 目的（`purposes`）は選んだ順に3つまで。先頭が主な目的で、空の配列は未記入を表す。目的の一言と実施後の結果は各100字まで。種類や従来の記録からは転記しない。
- きっかけ（`cause`）の関連記録は、新しい書込みでは `record:<所有モジュール>/<種別>/<番号>/<版>` を保存する。選べる種類は core と有効なモジュールの `visit_cause_targets` だけで、書込みの直前に宣言した照合関数へ患者・所有元・種別・番号・版を照合する。版が進んだ記録、別患者の記録、取消済みの記録、無効にした所有元の記録は拒む。照合関数の例外は受理しない。`cause` か `cause_ref` を変えない更新では、保存済みの根拠を当時の版のまま再検査しない。旧形式の訪問（`visit:番号`）・処方（`prescription:番号`）・MCS の投稿（`mcs:部屋:投稿`）は移行せず読め、従来の互換検査も残す。処方や指示の画面から訪問を予定するときは、所有モジュールの画面側の宣言が出典と版を初期値へ引き継ぎ、共通側は職種名で分岐しない。画面では対象の種類と記録を一覧から選び、番号の手入力は受け付けない。緊急の訪問では訪問日以前の要請日と内容（200字まで）も記録できる。緊急を外すと要請、実施を外すと結果を消し、変更履歴に残す。切り戻しは新形式の追加を止め、保存済みの参照と履歴は残す。
- 実施済みの訪問は、予定の開始時刻（`start_time`）とは別に、実際の開始（`actual_start_time`）・実際の終了（`actual_end_time`）・終了は翌日（`actual_end_next_day`）を持てる（`ACTUAL_FIELDS`）。時刻は `HH:MM` か未入力、印は 0・1 か未入力である。終了には開始が要り、印がなければ開始より後、印があれば開始より前の時刻とする。実施済みでない訪問は3欄を持たない。
- 3欄は訪問の版つき更新と監査の経路だけで書く。入口は `visit.update` と、巡回の実施（`round.complete`）の `actuals` の2つで、どちらも同じ検査を通る。モジュールは自分の表に写しを持たない。薬局の訪問記録の画面は、実際の時刻を `visit.update` で先に保存し、応答が返す訪問の新しい版を記録の保存の `expected_visit_version` に使う。
- 集計・帳票・点検の日付は開始日（`visit_date`）のままで、帳票の列に3欄は出さない。
- 同行の職員は `visit_staff`（訪問・職員・役割）に持ち、主の担当は `visits.staff_id` のままにする。書込みは `visit.create`・`visit.update` の `companions`（`staff_id` と50字までの `role` の一覧）で受ける。在籍中の職員か、すでに付いている退職者だけを受け付け、重複と主の担当本人は拒む。欄を送らない更新では変えない。訪問の応答には、同行がいるときだけ `companions` を足す。
- 保存前の確認（`visit-move-preview`）は `companions` に職員IDのカンマ区切りか `none`（全員を外す）を受け、書込みと同じ検査をする。省くと保存済みの同行のままで確かめる。同行の重なりも `warning_token` に入るため、同行を変える画面は必ず渡す。
- 職員で絞った訪問一覧の出力と地図（`route.map`・`route.location`）は、同行の訪問も含める。地図の地点は、うち何件が同行かを `joined` で返す。`map_version` には同行の訪問を入れず、ルートの試算と同じ範囲を照合する。
- 職員ごとの時間と負担は `homecare_visits.STAFF_VISITS`（訪問1件を、主の担当と同行の職員の行に展開した読取り）から数える。予定チェックの重なり、空き、急な訪問の人員、1日の目安の件数、統計の一般の職員負荷、ルート案、退職前の確認がこれを使う。職種固有の週の確認は主担当の訪問を `visits` から職種ごとに数え、同行も一般の負荷とは分ける。訪問の件数と実績は `visits` から数え、同行がいても1件とする。
- 巡回と繰り返し予定から作る訪問には同行を写さない。同行がいる訪問は、ルート案で時刻を動かさず、担当なしの訪問としても割り当てない。開始時刻が未定なら、ルート案は時刻を決めずに `companion_time` として対象から外し、時刻が入るまでその日の案を予定に反映させない。
- 薬局の訪問の進行にある `accompanying`（往診への同行の印）は別の記録で、職員の予定には使わない。

ブラウザ側では、訪問のきっかけにできる記録の一覧をモジュールが `hc.modules[所有モジュール].causeTargets[種別]` に宣言する。`choices(patient, offset, editing=null)` は `{items, more, nextOffset}` を返し、`items` の各行は `{id, version, label}` とする。`fromWorkTarget(patient, workTarget)` は、作業中の出典を自分の記録と確かめられるときだけ `{id, version, cause}` を返し、違うときは `null` を返す。複数のモジュールが同じ作業から根拠を名乗ったときは、共通側はどれも初期値にしない。core も自分の訪問台帳の選択肢を同じ hook で登録する。

## 当番（夜間・休日）

- 当番は `duty_assignments`（種類・職員・順番・開始の日時・終了の日時・備考・版）に日時の範囲で持ち、日をまたぐ。同じ種類と順番の行は時刻が重ならない。`staff_duties`（#546 の通知用の日ごとの時間帯）とは別の表で、通知の配送は変えない。
- 当番の種類（夜間・休日・その他）と既定の時間帯は `duty_kinds` に事業所が登録する。種類は符号で持ち、表示名を変えても過去の行は変わらない。当番用の連絡先（`core.duty.phone`）と連続の上限（`core.duty.consecutive_limit`）は事業所の設定で、連絡先は事業所の番号だけを持ち、職員個人の番号は台帳に持たない。
- `homecare_duty.on_duty` は時刻を受けて種類の並びと順番で整えた当番を返し、当番のない時刻は空を返す。誰かに丸めず、画面は「当番が決まっていません」と示す。連絡先は `tel:` リンクで、番号の未設定では出さない。
- 月の表（職員 × 日）で夜間と休日の当番をまとめて入れ、週替わりの繰り返しは曜日を選んで展開する（#441 の共通の規則の表現）。交代は本人どうしの申し出（`duty_swaps`）を管理者が承認して記録に残す。書込みは管理者だけで、権限の段は `nonclinical_write` を宣言する。
- 予定チェックは、当番のいない夜・休日（`duty_gap`）、同じ職員の当番が連続の上限を超えること（`duty_consecutive`）、当番と休みの重なり（`duty_overlaps_leave`）を挙げる。
- 当番だけでは患者の閲覧・訪問の完了・自動送信の権限を付けない。勤怠・手当の計算はしない。空白・重複・日跨ぎ・同時変更・担当終了・連絡先未設定のどれでも、個人の番号や誤った職員へ自動で代替しない。

## 会議の種類ごとの項目

患者の会議（`patient_meetings`）の日時・場所・出席者などは core が持つ。モジュールは `meeting_kinds` で宣言した種類に、自分の表へ保存する項目を足せる（#1183）。

`api.MEETING_FORMS` に、会議の種類から `homecare_modules.MeetingForm` への対応を置く。自分の `meeting_kinds` にない種類や形の違う宣言は、`Registry` が拒む。

| 項目 | 内容 |
| --- | --- |
| `fields` | 画面に出す項目（`MeetingField`）の並び。`key`・`label`・`type`（`text`・`textarea`・`date`・`time`・`select`・`checkbox`）・`options`（`select` の選択肢）・`limit`（`text`・`textarea` の上限。1〜2000字で必須）・`required` を持つ。`checkbox` は必須にできない |
| `clean(db, values)` | 保存する値を `dict` で返す（ほかの値を返すと保存を止める）。`values` には宣言した項目がすべて入り、型・選択肢・上限・必須は core が検査済みである。モジュール独自の誤りは、項目の `key` を挙げた `InvalidFields` で拒む |
| `save_tx(db, meeting_id, row, *, actor)` | 自分の表へ保存し、自分の名前空間の監査を残す。会議の行と同じ transaction で呼ばれ、どちらかが失敗すれば両方とも保存しない |
| `load(db, meeting_ids)` | 記録がある会議だけを `{会議の番号: {key: 値}}` で返す。宣言した項目をすべて入れる。値は文字で、未入力は空文字、`checkbox` は真偽とする。モジュールが無効のときも呼ぶので、自分の表がなければ空を返す |

- 1つの会議が持つ値は項目ごとに1つである。
- 書込みは `meeting.create`・`meeting.update` の `values.module_values` で送る。省いた更新では保存済みの項目を変えず、一部だけ送ると残りの項目は保存済みの値のままになる。項目の宣言がない種類に送ると `invalid_fields` で拒む。項目の誤りは `<種類>.<key>` の名前で返す。
- 必須の検査は `module_values` を送ったときに行う。訪問予定の画面からの会議の登録は項目を送らないので、あとから会議の編集で入力する。記録のない会議を種類を変えずに編集し、項目を1つも入力しなければ、画面は `module_values` を送らず、必須の項目が空でも core の項目だけを保存できる。
- 版は会議の `version` を共用し、モジュールの項目だけの変更でも上げる。
- モジュールの記録がある会議の種類は変えられず、`invalid_fields`（`kind`）で拒む。モジュールが無効のときも同じである。
- 読取りの `meetings` と `meetings-on` は、記録がある会議にだけ `module_part` を付ける。`load` は種類ごとに1回呼ぶ。失敗したときや形が違うときは `module_part_unavailable` を付け、画面は読み込めなかったことを示して、その項目を編集の対象にしない。この間は、種類の変更を `kind`、`module_values` の更新を `module_values` の `invalid_fields` で拒む。
- 無効にしたモジュールの種類の会議には、core の項目だけを返す。記録は残る。
- 宣言したモジュールがなければ `meta` に `meeting_forms` は出ず、画面も変わらない。薬局は宣言していない。

## 事業所レポートの期限見込み（#1995）

日付つき事業所レポートの `expectation_periods` フックは、職種ごとの現在の期限見込みを `{"<見込み種類>": {"title": 見出し, "entries": [...], "uncomputable": [...]}}` で返す。core は現在有効な職種の見込みだけを、見込み種類ごとに職種を分けて集計し、モジュールの登録順や別の職種が同じ患者に返す日で上書きしない。無効化した職種の保存済み文書は過去の実績として残しても、現在の期限見込みには入れない。職種をまたいだ人数の単純加算はしない。

- `entries` は有効な現在業務の文書ごとの行で、`patient_id`・`target_id`・`version`・`base_date`・`end_date`・`patient_end_date` を持つ。`end_date` はその文書の期限の当日を含む日、`patient_end_date` はその職種の患者単位の判断に使う日で、いずれも ISO の日付である。core は翌日への変換や1日引く変換をしない。薬局は服用終了の当日を `end_date` に置き、従来の「終了の翌日」への変換は薬局側の意味として閉じる。診療指示など `valid_until` を持つ文書は、その当日を `end_date` に置く。
- `uncomputable` は現行の対象があるのに期限を計算できない行で、`patient_id`・`target_id`・`version`・`base_date` を持つ。対象がない患者は計算不能にせず、表のある職種では実測0として数える。モジュールの表が一度もない台帳ではフックが `None` を返し、core はその見出しを出さない。
- core は同じ条件で患者数と文書件数を分けて出す。患者数は `patient_end_date`、文書件数は各文書の `end_date` を使い、どちらも期限の当日を含む。取消し・無効化・古い版はモジュールが `entries` から外し、過去実績の読取りと現在業務の見込みを混ぜない。
- `entries`・`uncomputable` の対象は版まで区別する。`patient_id` は正の整数、`target_id`・`version` は正の整数か空でない文字列である。同日に複数の対象や版があっても core は先着で捨てない。同じ患者・対象・基準日・版に衝突する日付や、計算可能と計算不能の両方の行が返ったときは、その見込み種類を実測0にせず外す。ただし、どの対象が現行か、複数の指示を患者単位でどう扱うかは、その職種の意味を知るモジュールが決める。
- `received_kinds` で `order=True` を宣言した種類は、core が受け取った文書の台帳から同じ形に写す。見出しは `<種類の表示名>の期限`、対象は今の版の receipt、`base_date` は `valid_from`（ない旧データでは `issued_on`・`received_on`）、`end_date`・`patient_end_date` は `valid_until` である。打ち消し済み・次の版がある版は含めず、`valid_until` のない旧データは計算不能に分ける。

## 期限と営業日

- 期限を営業日で数えるときは、core の `homecare_calendar` を使う。職種モジュールは休業日・祝日の表も営業日の計算も持たない。
- `load(db, start, end)` で暦を読み、`business_days_before(day, n, calendar)`（n 営業日前）か `next_business_day(day, calendar)`（次の営業日）に渡す。どちらも `day` 自身は数えない。読んだ期間の外へ出る計算は `ValueError` になるので、期間は連休の分も含めて広めに取る。
- 期限の日が休みのときに前か後の営業日へ移すには、`on_business_day(day, "before" か "after", calendar)` を使う。`day` が営業日ならそのまま返す。
- 土日は休みとする。登録した休業日（`closed`）と祝日（`holiday`）を休みに加え、臨時営業（`open`）の日は土日でも営業日とする。
- 戻り値の `unconfirmed` が真なら、登録を確認済みにしていない年の日を数えている。その年は土日と登録済みの日だけで計算するので、呼出し側は祝日がないと断定しない。
- 暦は管理者が「事業所」の「設定」で登録する。外部からは取得しない。経路は `office-calendar`（読取り）と `office-calendar.save`・`office-calendar.remove`・`office-calendar.confirm-year`（書込み）である。
- 訪問の候補日（`homecare_route_candidates`・`pharmacy_visit_candidates`）と連休前の一覧（`pharmacy_holiday_prep`）は、この暦を使わない。

## 帳票

文書（`documents`）は患者1人の書類、帳票（`outputs`）は一覧の出力である。1人の患者へ渡す書類を帳票で作らない。

モジュールは `api.REPORTS` に、符号から `homecare_report_contract.Report` への対応を置く。符号と表示名は `outputs` の宣言と一致させる。宣言にない符号や形の違う帳票は `Registry` が拒む。

| 項目 | 内容 |
| --- | --- |
| `label` | 表示名。`outputs` と同じ文字列 |
| `formats` | `print`・`csv` のうち出せるもの |
| `fieldsets` | 項目の組の名前（40字まで）と列名の並び。先頭の組が既定になる |
| `clean_scope(scope)` | 範囲を検査して返す。必ず `date` を含め、誤りは `InvalidFields` で拒む。返した値は出力の記録に残るので、氏名を入れず id と日付だけにする |
| `rows(db, registry, scope, *, actor, allowed)` | 1行ごとに「項目の組の名前 → 値の並び」を返す。`allowed` は起動の範囲で、範囲外の患者の行を返さない |
| `expects_visits` | 真なら、画面に出ていた訪問の版（`expected_visits`）を `rows` で照合する。訪問予定の画面は真の帳票にだけこの版を送る。偽の帳票に送ると拒む |

- 訪問予定の画面は、選んだ日・担当・患者の範囲を `date`・`staff_id`・`patient_scope` で送る。この範囲を使う帳票は `clean_scope` に `homecare_outputs.day_scope`、患者の絞り込みに `homecare_outputs.scoped_patients` を使う。
- 操作者の検査、CSV の数式対策と文字コード、出力の記録と連鎖は `homecare_outputs.output` の共通の処理が行う。モジュールは行だけを作る。
- 出力できるのは有効なモジュールの帳票だけで、無効なら `output_unknown` になる。過去の出力の表示名と列名は同梱の全モジュールから引く（`meta.known_reports`）。
- 帳票を足したモジュールがなければ `meta` に `reports`・`known_reports` は出ず、画面も変わらない。

## 記録の保存期間

保存期間は表示のためだけに持つ。期間を過ぎた記録を消す処理は作らず、既存の削除処理（録音・取り下げたファイル・再送用の応答）もこの設定を読まない。

- `setting` は自モジュールの整数の設定で、単位は年とする。`nullable` を真、`min` と `max` を1〜100の範囲にする。未設定なら期限を出さない。期間は職種と自治体の条例で違うので、説明文に「自動では削除しません。期間は自治体の条例を確かめて設定してください」と書く。
- `completed_on(db, patient_ids)` は、記録ごとに `record_id`・`patient_id`・`completed_on` を返す。完結の日がなければ `None` にする。無効にしたモジュールにも尋ねるので、自分の表がなければ空を返す。
- 期限は完結の日から数えた年の同じ月日で、当日は期間内、翌日から「過ぎた」とする。2月29日に完結した記録の期限は、2月29日がない年では2月28日になる。計算は `homecare_retention.retention_until` だけが行う。
- 完結の日がない記録には期限を推測せず、画面に「完結の日が登録されていません」と出す。
- 読取りは `record-retention`（`patient` が必須、`subject` は `patient`）で、core は求めた患者以外の行を捨てる。無効にしたモジュールの記録も表示名つきで返す。
- 宣言したモジュールがなければ `meta` に `record_retention` は出ず、画面は読取りも行わない。薬局は宣言していない。

## 利用者ごとの工程

「計画がどこまで進んだか」のような、患者1人ごとの工程の状態と期限を持つ仕組みである。状態の名前・遷移・期限はモジュールが宣言し、保存・検査・期限の警告は core の `homecare_workflows` が行う。

- `Workflow` の `states` は符号から表示名への対応、`transitions` は状態ごとの変えてよい先（「記録の状態」と同じ形）である。変えてよい先のない状態に着くと、その回は終わる。終わったあとは次の回を始められる。
- `period` は `once`（既定）か `month` とする。`month` の工程は毎月1回あるものとして扱い、記録が見つからない患者を知らせる。最初の状態に `month_day` の期限があれば、当月から `months_after` + 1 か月前までの記録を待ち、期限を過ぎた月は「超過」として出す。期限がなければ当月だけを待つ。患者を登録した月より前の分は知らせない。先の月と、待つ範囲より古い月は始められず、`period` の `invalid_fields` で拒む。
- `due` は状態から `DueRule` への対応である。`days`（その状態になった日からの暦日数）か、`month_day` と `months_after`（対象の月から数えた月の日。31は月末。`month` の工程だけ）で書く。期限が休業日に当たるときの扱いは `closed` に `keep`・`before`・`after` で書く。
- 期限の日は、その状態になったときに決めて保存する。あとから暦を変えても動かさない。
- `warn_days` は、期限の何営業日前から「期限が近い」とするかである。営業日は `homecare_calendar` で数え、確認済みにしていない年が入るときは画面と文に示す。
- `requires` は状態から資格への対応である。書いた状態へ変えるには、職員認証でのログインと、いずれかの資格が要る。
- 宣言にない遷移は `invalid_fields`、画面を開いたあとに別の人が変えていたときは `version_conflict` で拒む。変更の履歴は追記だけで残す。理由・メモは履歴にだけ残し、監査ログには写さない。
- 経路は `patient-workflows`（読取り。`patient` が必須）と `workflow.start`・`workflow.advance`（書込み）である。無効にしたモジュールの工程は、記録があれば読めるが、変更は `module_disabled` で拒む。
- お知らせは `core.workflow_overdue`・`core.workflow_soon`・`core.workflow_missing`、予定チェックは `workflow_overdue`・`workflow_soon`・`workflow_missing` として、同じ計算から出す。対象は利用中の患者だけである。宣言から外れた状態に残った記録は、進められないので対象にしない。患者の画面には残る。職種モジュールが2つ以上あるとき、月ごとの工程の記録を待つ患者は、その職種の訪問・担当・工程のどれかがある人に限る。
- 宣言したモジュールがなければ `meta` に `workflows` は出ず、画面・お知らせ・予定チェックは変わらない。薬局は宣言しておらず、訪問の進行（`pharmacy.episode`）も工程へ移していない。

## 伝達と確認の記録

施設や関係機関へ伝えたことと、相手がそれを確かめたことを残す仕組みである。相手は台帳にログインしない。確かめた人の氏名・役職は、職員が聞き取って記録する。保存と検査は core の `homecare_communications` が行う。

- 伝達（`communications`）には、患者・相手・伝えた内容の種類と番号・伝えたときの版・方法・日付・要約が入る。相手は、その患者が入居した施設か、紐付けた関係機関（終了したものも含む）に限る。
- 確認（`communication_confirmations`）は、伝達のほか、予定表を渡した記録と文書の提供の記録にも付けられる。渡した記録は写さず、番号で指す。残るのは渡したときの版である。
- 内容の版は、モジュールの `api.communication_subjects(db, kind, patient_ids)` が `{番号: {"patient_id", "label", "version", "digest"}}` で返す。種類ごとに、患者をまとめて1回だけ呼ぶ。返した行に1つでも形の違うものがあれば、その種類は読めなかったものとして扱う。
- 状態は4つに分ける。「今の版を確認」「前の版への確認」「確認の記録が見つかりません」と、今の版を読めないときの「今の版を確かめられません」である。確認の記録がないことを、相手が確かめていないこととして表示しない。
- 書込みは、画面に出ていた今の版（`expected`）と照合し、違えば `version_conflict` で拒む。
- 記録は追記だけで、誤りは打ち消しの行で直す。要約と、確かめた人の氏名・役職は監査ログに写さない。
- 範囲を限った起動では、範囲外の患者を含む予定表に確認を付けられない。渡した日と確認の状態は見える。施設・関係機関に渡した予定表のメモは、範囲外の患者の訪問がその月に無くても出さない。
- 経路は `communications`（読取り。`patient` が必須）・`recipient-communications`（読取り。施設ごと、または相手と月ごと）と、`communication.record`・`communication.reverse`・`communication.confirm`・`communication.confirm-reverse`（書込み）である。
- 電話の結果や折り返しの予定は、この表ではなく連絡の記録（`homecare_contacts`）に残す。
- 薬局は種類を宣言していないので、伝達を登録する欄は出ない。予定表と文書への確認は使える。無効にしたモジュールの記録は読めるが、伝達と確認の追加は `module_disabled` で拒む。

## 受け取った文書の台帳

外の事業所から受け取った文書の写しについて、いつ、どこから、どの版を受け取ったかを残す仕組みである。種類はモジュールが `received_kinds` で宣言し、保存・検査・期限の知らせは core の `homecare_received_documents` が行う。正本の作成や送信はしない。

- 記録は追記だけで、直さない。新しい版は `supersedes` に前の版を書いて足す。誤りは `reverses` を持つ行で打ち消し、前の版があればそれが今の版に戻る。
- 今の版とは、打ち消されておらず、打ち消されていない次の版もない記録である。次の版を続けられるのは今の版だけで、すでに次の版があれば `version_conflict` で拒む。次の版がある記録は、次の版を先に打ち消すまで打ち消せない（`not_reversible`）。
- 相手は、その患者に紐付けた関係機関（終了したものも含む）から選ぶ。受け取ったときの名称を写して残すので、改名しても変わらない。
- ファイルは、同じ患者の、取り下げていないものだけを指せる。版の名前・メモ・医師名は患者の画面にだけ出す。監査ログには値も相手の名称も写さず、記入のあった項目の符号を `items` に残す。
- 経路は `received-documents`（読取り。`patient` が必須）と `received-document.record`・`received-document.reverse`（書込み）である。無効にしたモジュールの記録は読めるが、追加と打ち消しは `module_disabled` で拒む。
- 今の版の有効期間が終わると `core.received_expired`、`warn_days` の日数以内になると `core.received_soon` をお知らせに出す。お知らせを確認済みにしても、次の版の打ち消しで前の版が今の版に戻ったときは、あらためて出す。患者一覧の見込み日には、患者ごとに最も早い終わりの日を `core.received_until` で出す。対象は利用中の患者で、有効なモジュールの種類だけである。
- 種類を宣言したモジュールがなければ、`meta` の `received_kinds`・画面の欄・お知らせの規則・見込み日の種類は増えない。薬局は宣言していない。

### 指示書の型

`order` を付けた種類は指示書として扱う。受領の記録に、指示した医師（60文字まで）・文書の日付（交付日）・有効期間の開始と終わりがそろっていなければ `invalid_fields` で拒む。指示書でない種類に医師名を付けた記録も拒む。

- 医師名は `received_orders` に、受領と同じトランザクションで書く。日付・期間・版・打ち消しは `received_documents` の行が持ち、`received_orders` には写さない。期限の知らせも受け取った文書のものをそのまま使う。
- 有効期間は開始と終わりの両方の日を含む。`max_days` は開始の日を1日目と数える。`max_months` は暦の月で数え、最後の月の、開始と同じ日の前日までとする。最後の月に同じ日がなければ、その月の末日までとする。4月1日から6か月なら9月30日まで、8月31日から6か月なら2月の末日までになる。
- 期間の検査と、切れた・切れそうの判定は `homecare_orders` にある。台帳を読み書きしない関数なので、指示書を発行するモジュールも自分の記録の検査に使える。
- 職種ごとの項目は、モジュールが `receipt_id` を参照する自分の表に持つ。モジュールの経路でトランザクションを始め、`homecare_received_documents.record_tx` を呼んでから自分の行を書けば、途中で失敗したときに全部が戻る。
- 発行の記録と、指示にもとづく実施の記録は、それぞれのモジュールが持つ。薬局の計画書にある医師の指示は、この型へ移していない。

## 交付した文書の台帳

患者・家族へ渡した文書について、種類・版・交付日・方法・相手を残す仕組みである。種類はモジュールが `delivered_kinds` で宣言し、保存・検査・履歴は core の `homecare_delivered_documents` が行う。文書の生成や、医師・関係機関への提供の記録とは別である。

- 交付方法の符号と表示名の正本は core の `DELIVERY_METHODS` で、保存形式のSQL側のCHECKもこの全集合を許す。種類ごとに新しく選べる方法は `DeliveredKind.methods` の順序付きの部分集合だけである。省略時の初期値は宣言の先頭で、薬局固有の方法を core が補うことはない。選択肢が1つでも、確認画面で受取人・交付日・文書の版を確かめてから記録する。
- `delivered-documents` の `methods` と `kinds.<種類>.methods` は、有効な種類が現在選べる方法だけを返す。`meta.delivered_methods` も有効な種類の同じ宣言を返す。画面は種類ごとの応答に方法があればそれを使い、なければ `meta.delivered_methods` を使う。どちらにもなければ交付を記録させない。無効にしたモジュールの履歴や、宣言変更前の方法で残った履歴は読め、`method_label` は `DELIVERY_METHODS` の表示名を使う。
- 書込みは `delivered-document.record` が同じ宣言で方法を検査し、宣言外の方法は `invalid_fields`（`method`）で拒む。打ち消しは `delivered-document.reverse` が元の記録の方法を写す打ち消し行として残し、新しい交付を自動登録しない。打ち消し後の新しい記録も同じ宣言で検査する。
- 無効にしたモジュールの記録は読めるが、追加と打ち消しは `module_disabled` で拒む。種類を宣言したモジュールがなければ、`meta` の `delivered_kinds`・画面の欄・交付方法の選択肢は増えない。
- 切り戻しは、追加した方法の書込みを止め、履歴と保存済みの符号は保持する。旧SQLのCHECKを無効にしない。

## 患者の保険の別

医療保険・介護保険の別は、職種に共通の患者の属性として core の `patient_coverages` に期間つきで持つ（#1186）。読み書きは `homecare_coverages` が行い、モジュールは自分の表を持たない。

- 期間は重ならず、続いている期間は患者ごとに1つだけである。重なる登録は `coverage_overlap` で拒む。登録のない日は `None` を返し、どちらの保険かを推測しない。
- 経路は `coverages`・`coverage-on`（読取り。`patient` が必須）と `coverage.create`・`coverage.update`（書込み）である。監査の種類は `coverage.*` になる。
- 自分の経路から書くモジュールは、`audit_kind` に自分の符号を渡す。薬局の経路は、従来の `pharmacy.coverage.*` を残す。
- 薬局の古い表にだけ保険の記録があり、薬局が無効で移行が当たっていない間は、登録と変更を `coverage_migration_pending` で拒む。読取りは `pending` を真にして返す。統計は保険の人数を0とせず、取得できないものとして扱う。薬局を有効に戻して台帳を開くと、番号と版を保って写し、登録できるようになる。
- 患者の「登録内容」には、core の「医療保険・介護保険」（`patient_coverages.js`）を出す。自分の欄で保険の期間を出すモジュールは、画面の登録（`hc.modules.<名前>`）で `showsCoverages` を真にする。このとき core の欄は出さない。期間の入力と一覧の部品は両方で共有する。
- 回数の例外、介護保険の確認記録（申請中・区分変更中・証の確認・負担割合）は薬局のモジュールが持つ。

## 記録の状態

- 状態を変える処理は、書く前に `homecare_states.allows` へ尋ねる。`describe`（`api/hc/meta`）は同じ表を `transitions` として、変えてよい先を並びにして返す。
- 画面は `state_actions.js` の `canChange(記録, 今の状態, 変える先)` で、操作を出すかどうかを決める。表が決めるのは遷移の有無だけで、資格・請求や入金の記録・患者の範囲・巡回の条件はサーバーが検査する。応答に `transitions` がない旧サーバーでは、操作をすべて従来どおり出す。
- 状態を変えない操作は表に載せない。例: 確定した訪問記録の訂正（確定のまま版を増やす）、下書きの編集。
- 表示名の正本はサーバーの `code_labels` である。画面が持つ同じ語は、応答に `code_labels` がないときだけ使う。

操作の名前（公開契約）と画面の語は次のとおりに対応する。操作の名前は変えない。

| 記録 | 操作 | 状態 | 画面の語 |
| --- | --- | --- | --- |
| 候補 | `suggestion.accept` | `pending` → `adopted` | 採用 |
| 候補 | `suggestion.reject` | `pending` → `rejected` | 不採用 |
| 訪問 | `visit.update` | `cancelled` へ | 中止 |
| 巡回 | `round.cancel` | 予定の訪問を `cancelled` へ | 巡回を取り消す（訪問は中止） |
| 処方 | `pharmacy/prescription.void` | `effective` → `voided` | 取消し |
| 処方 | `pharmacy/prescription.restore` | `voided` → `effective` | 取消しを戻す |

訪問の「中止」は予定した訪問を行わないこと、処方の「取消し」は登録した記録を無効にすることを指す。意味が違うため、語をそろえない。処方に `status` の列はなく、`voided_at` の有無で状態を読む。

### 引継ぎ・出力・患者ファイルの操作

引継ぎ（`schedule_handovers`）と出力（`output_events`）は追記だけの記録で、`status` 列も遷移表も設けない。履歴と状態の2か所に同じ事実を保存せず、記録から現在の状態を読み取る。`homecare_states.RECORD_ACTIONS` に状態ごとに使える操作と監査先を定める。サーバーは台帳に書く前に操作を照合する。

| 対象 | 操作と条件 | 監査記録 |
| --- | --- | --- |
| 引継ぎ | 渡すたびに `handover.record` で新しい行を作る。元の記録は一度だけ `handover.reverse` で打ち消せる。打ち消しの行は取り消せない | どちらも `handover.record`。打ち消しの行は `reverses` で元の記録を指す |
| 出力 | `output` のたびに追記する。予定表は同じ相手・対象月の発行記録があれば再発行として扱う。取消しはできない | `output_events` と検証用の `output_event_chain` を一緒に保存する |
| 患者ファイル | `file.upload` で登録する。取下げ前は繰り返し閲覧できる。`withdrawn_at` に取下げ日時が入ると閲覧も再度の取下げもできない | 登録は `file.add`、閲覧は `file.view`、取下げは `file.withdraw` |

`api/hc/meta` の `record_actions` は記録の種類と状態ごとに操作名を返す。予定表と患者ファイルの画面は `canRecordAction` で表示する操作を選ぶ。旧サーバーの応答にこの項目がなければ従来の表示条件を使う。サーバーは従来どおり閲覧範囲や操作者を確かめ、版の指定が必要な操作では版を照合する。

確定文書の出力記録には文書ID、確定版の番号と内容の要約値が残る。患者ファイルは同じ内容でも別の患者や用途で登録できるため、内容の一致から旧版との関係を推定しない。

## 人でない実行者

- `system_actors` にない符号を名乗る監査や、宣言にない種類の監査は作れない（`unknown_system_actor`、何も書かない）。職員の行を仕組みのために作ってはいけない。
- 監査の行は職員か仕組みのどちらか一方だけを持つ。`homecare_store.audit` は整数の職員IDだけを受け、`system_audit` は職員IDを空にする。
- 仕組みの監査は `homecare_store.system_audit` を通す。`audit_events.actor_staff_id` は空、`system_code` に宣言済みの符号、`source_json` に元になった取込や候補の識別子を残す。
- 仕組みの入口は画面の `homecare_api.write` から直接呼べない場所に置く。要求の値で仕組みを名乗らせない（`{"actor": "core.import"}` は職員IDでないので拒まれる）。
- 本番処理では、`homecare_mcs_import.py`・`homecare_records.py` が `core.import` として MCS 患者・部屋の自動取込と保留を、`pharmacy_cooperation_import.py` が `pharmacy.cooperation_import` として在宅協力薬局の定型投稿取込を `system_audit` に記録している。候補作成は `homecare_post_suggestions.py`（訪問の実施・中止）と `homecare_absence_suggestions.py`（入院・退院・退去）が担い、採用や確定は人の操作として扱う。
- 候補の確定・却下、患者とMCSの部屋を結ぶ操作、職員・権限・設定の変更、訪問の実績は、人の操作として扱う。

## 台帳書込みとトランザクション

#691 の基板として、束ねて使う書込みは「外側」と「内側」に分ける。

- 外側は従来どおり `with homecare_store.transaction(db)` を開き、内側を呼ぶ。画面からの呼び方と戻り値は変えない。
- 内側は名前の末尾を `_tx` とし、`db.in_transaction` を確認してから、入力検査・実行者確認・`expected_version`・書込み・監査までを行う。外側は内側を呼ぶだけで、入力検査を外側にだけ置かない。
- 公開の `_tx` はすべて `db.in_transaction` を確認し、トランザクションの外では書く前に失敗する。入力検査は型の簡易検査も含めて内側に置き、外側は内側を呼ぶだけである。施設（`homecare_facilities`）の更新系のように内側を持たない書込みは、外側の `with transaction(db)` の中に検査と書込みを同居させる従来の形で、束ねる使い方はしない。
- `transaction()` は既存のトランザクションへ暗黙に join する明示設計である。commit・rollback は最外側だけが行い、内側の失敗は全体を巻き戻す。呼び出し側からは、自分が開いた `with transaction(db)` のブロックが巻き戻しの境界である。この仕様は `tests/homecare/test_homecare_transaction_join.py` が直接固定する。
- 束ねる側は通信・ファイル解析・長い計算をトランザクションの外で済ませ、中では書込みだけを行う。入れ子の SAVEPOINT は使わず、1件ごとに分けるべき処理は束ねる側がトランザクションを分ける。
- ロックを持つ時間の目安: トランザクションの中は台帳への書込みとその検査だけなので1件あたりミリ秒の級であり、通信・ファイル解析・OCR・長い計算を入れてはいけない。1回に束ねる件数の目安は200件までとし、それを超える処理は入院・休止の予定の取消しと同じく200件ごとの塊に分けて、塊の途中で失敗したときは全体を書かずに止まる形にする。

## route registry（#933）

core（`homecare_api`）と職種モジュール（`pharmacy_api`）の経路は、宣言的な registry に集める。契約は `homecare_registry` が正本である。

- 1経路は1項目で、`{handler, actor, transactional, idempotent, kind}` に加えて、read と write は `level` と `effect`、read は `subject`、write は `dated_request_key` を持つ。`level` は経路に必要な段で、write では必須、read では省くと `read_only` になる。出力の記録を残す経路には `effect="output"` を付ける。段ごとの可否と出力の宣言は[在宅台帳の権限の表](homecare-permission-matrix.md)に示す。read の handler は `(db, params, ctx)`、write の handler は `(db, body, op, ctx)` を受け取る。`ctx` は registry・scope・snapshot の協力オブジェクトを運ぶ。
- 患者の範囲を調べるための宣言は内部の `scope` に持つ。`homecare_registry.describe` の公開一覧には含めない。記録の番号で患者を指すときは、経路の `row_refs` に `(入力のキー, 表名, 列名, values の中を調べるか)` を並べる。表名と列名はコードで決め、利用者が送った値を使わない。
- core で `row_refs` を使えるのは書込みだけ。機能別の経路モジュールは `ROW_REFS = homecare_registry.row_references(WRITES)` で同じ宣言から参照先の表を作る。読取りで記録の番号から患者を調べるときは、各経路の関数が範囲を検査する。
- 職種の経路では読取りにも `row_refs` を使える。書込みで参照先が変わる場合は `alternate` に、切替えの条件となるキーと、そのキーがあるときの参照先を指定する。`alternate`・`office_wide`・`snapshot` は職種専用で、core の経路に指定すると起動時に登録を拒む。
- 職種の経路では、core が必要な権限を確かめた後、`homecare_scope.read_module`・`write_module` が患者の範囲を検査してから処理を渡す。薬局の API を直接呼ぶ場合もこの範囲検査を通る。
- 経路を足すときは registry 1項目と handler の追加で済ませ、dispatcher 本体は編集しない。core の新しい機能の経路は `homecare_api.py` に書かず、機能別の経路モジュールで宣言する。モジュールは `READS`・`WRITES`・`ROW_REFS`・`DIRECT`・`ERRORS` を公開し、`homecare_routes_extensions.MODULES` に1行足すと `homecare_api` の表へ合流する。同じ名前を二重に登録すると import 時に止まる。dispatcher が持つのは、body の形の検査・スナップショット・起動の範囲の検査・`level` の検査・`request_key` による再送の扱い・モジュールへの委譲・未登録の `bad_request` である。
- `transactional`・`actor`・`idempotent` は現行の形を写す記録であり、新しい権限モデルではない（権限モデルは v1.12.0 の #940）。通常、トランザクションは handler か業務関数が開く。制限起動で `transactional` が真の write だけは、範囲の検査と書込みの間に連携の解除が入らないように dispatcher が先に開き、handler のトランザクションはそこへ join する。通信やファイル出力はトランザクションの内側に入れない。`actor` は `none`・`required`・`first_optional`（最初の職員だけ実行者なしで作れる）のいずれか。`transactional` は1回の呼出しが単一のトランザクションに収まるときだけ真で、行ごとに確定する一括処理と、トランザクションの外で通信やファイルの処理をする経路は偽。`idempotent` は同じ入力の再送が再利用や無書込みで済むとき真。
- `dated_request_key` は、発行時刻で始まる受付番号を使うモジュールの write で真にする（既定は偽）。handler は自分の権限の検査をしてから `homecare_write_requests.once` を `registry` つきで呼ぶ。`once` はこの宣言がある経路だけを受け付け、保存した答えの保存期間（24時間）を過ぎた受付番号と、時刻のない受付番号を拒む。core の経路の `request_key` は `homecare_write_requests.OPS` に載せ、この宣言は使わない。
- 経路と宣言の一覧は `homecare_registry.describe` で機械検査できる。一覧の正本はこの出力で、この文書には写さない。対象は JSON の read/write 経路で、患者ファイルの閲覧（`file`）は対象外: バイナリ応答で、閲覧の監査書込みが済まない限り実体を返さない安全ゲートなので、常にロールバックする read_snapshot の内側には置けず、dispatcher の専用分岐のままにする。payload の形・未登録経路・actorなし・版不一致の応答は `tests/homecare/test_homecare_route_registry.py` が固定する。
- 関数内 import は循環回避が必要なものだけ残す（`pharmacy_module` はモジュール宣言が api を読むので関数内のまま）。

### read の `subject`

`subject` は、経路がだれの情報を返すかの宣言で、省くと登録できない（`homecare_registry.SUBJECTS`）。

| 値 | 返す情報 | 制限起動での扱い |
| --- | --- | --- |
| `patient` | 患者1人の情報 | handler の前に `patient`・`patient_id` を検査して拒否する。職種が `row_refs` に宣言した記録の id も先に検査する。入力の検証後に参照先が決まる場合は、handler が `homecare_links.require_row_patient_scope` で検査する |
| `office` | 複数の患者にまたがる情報か、事業所の情報 | `patient`・`patient_id` は同じく検査する。そのうえで handler が行を範囲内の患者に絞るか、経路ごと拒否する |
| `reference` | 患者の情報を含まない参照データ | `patient`・`patient_id` があれば同じく検査する |
| `self` | 患者の登録と対応付け、連絡・タスクなど core の経路 | dispatcher は検査せず、handler が範囲外の情報を除く。職種モジュールで指定すると `Registry` の構築時に拒む |

### write の `level`

`level` は、その操作にどこまでの許可が要るかの宣言で、省くと登録できない（`homecare_auth.LEVELS`）。低い順に次の4段である。

| 値 | 意味 |
| --- | --- |
| `read_only` | 書込みを許さない。通常起動の設定で使う値 |
| `nonclinical_write` | 臨床の確定にも下書きにも当たらない書込み |
| `clinical_draft` | 訪問記録・報告書・計画などの下書き |
| `clinical_confirm` | 臨床の確定。ログインのない通常起動には許さない |

ログインした職員の操作は `clinical_confirm` まで進める。通常起動の上限は設定 `core.security.normal_mode_write_level` が決め、既定は `nonclinical_write` である。上限を超える操作は `auth_required` で拒む。入力によって確定になる操作は最低限の段を宣言し、確定する箇所で `clinical_confirm` を求める。資格の検査は別に行う。

### 起動の範囲と応答

制限起動は、扱う MCS の部屋を限った起動である（`allowed` が部屋の集合。事業所全体の起動では `None`）。患者が範囲内になるのは、連携した部屋のどれかが `allowed` に入るときで、部屋と連携していない患者は範囲外とする。

- 範囲外の患者を指す読取りと書込みは `project_not_allowed` で拒む。id で指した行が存在しないときも同じ応答にし、範囲外の行があるかどうかを応答の違いから分からないようにする。事業所全体の起動では、存在しない行は従来どおり `not_found` などの経路自身の応答になる。
- 値がない id や形の正しくない id には、経路自身の入力検査が答える。
- 一覧と集計は範囲内の患者の行だけで作る。事業所全体の文書は一部だけでは作らず、拒む。
- 職員の予定と負担を見る次の経路は、制限起動でも全患者の訪問から計算し、範囲外の訪問を含む件数を返す。範囲内だけで数えると、空いていない職員を空きと示し、週の件数の上限も誤るためである。返すのは職員ごとの空き時間と件数だけで、患者名や患者の id は返さない。対象は緊急の人員の提案（`urgent-staffing` の `visits_that_day`）と、薬局の職員別の週の件数（`staff-week-counts`）である。
- 次の経路は別の応答を返すが、存在しない行と範囲外の行を区別しない点は同じである。まとめ操作の明細（`visit-batch`）と、id で指す連絡・タスク・通知は `not_found`、まとめ操作の履歴（`history/batch`）は空の結果を返す。患者ファイルの閲覧と取下げ（`file`・`file.withdraw`）は、HTTP の応答で `not_found` に置き換える。
- 患者のない事故報告は、一覧・集計・id 指定（写しと更新）のどれでも範囲外として扱う。登録は拒まない。
- `check.dismiss`・`check.restore` の旧形式（`start`・`end`・`scope`・`review_version` のどれも送らない要求）は、`rule` と `target_key` だけでは患者の範囲を調べられない。範囲を限った起動では、対象の有無を調べる前に `project_not_allowed` で拒否する。事業所全体の起動では受け付ける。どれかを送る要求は、範囲内の予定チェックの結果と照合する。

write の op は、患者の見つけ方で分類する。分類の表はコードにあり、新しい op をどれかに入れるまでテスト（`test_core_write_scope.py`・`test_scope_guard_remaining.py`）が通らない。

| 分類 | 検査 | 表 |
| --- | --- | --- |
| 記録の id で患者を指す | id の行の患者を dispatcher が検査する | 各経路の `row_refs` から `_WRITE_ROW_REFS`（経路モジュールでは `ROW_REFS`）を作る |
| 患者を直接指すか、患者に触れない | dispatcher が body と `values` の `patient`・`patient_id`・`patient_ids` を検査する。職種が `patient_keys` に指定した body 直下のキー（薬局の `patient_a`・`patient_b`）も検査する。それ以外の指し方は handler が検査する | core は `_DIRECT_OR_NO_PATIENT_WRITES`（経路モジュールは `DIRECT`）、薬局はテストの表 |
| 患者と部屋の対応付け | handler が部屋を検査する | core の `_LINK_WRITES` |
| 事業所全体の行を書き換える | 制限起動では必ず拒む | 薬局の経路の `office_wide=True` から `_OFFICE_WIDE_WRITES` を作る |

## 検証

合成の台帳だけを使い、`scripts/run_tests.sh tests/homecare/` で確かめる。core の語彙に職種名を持ち込まないことは、表・列・経路と画面文言のテストで確認する。

## 推論を使う用途の宣言（#1428）

職種の `api.INFERENCES` に「職種名.用途名」をキーとして `homecare_inference_contract.Purpose` を登録します。
用途ごとに専用の真偽値の設定を用意し、初期値を無効にします。
`subject` で患者を特定し、`collect` でその患者の材料と根拠の版を集めます。
`fields` には必須の文字列・整数・真偽値だけを列挙します。行全体や入れ子の値は渡せません。
文の分け方や答えの検査（`accept`）を変えたときは `version` を上げ、評価をやり直します。

収集後に端末内で準備する用途には `BackgroundPurpose` を使います。
職種側が `prepare` に処理を登録し、共通部分が有効な用途だけを順に呼びます。
この用途は画面から開始できません。外部への送信もできません。
共通部分は、既存の台帳を読み取り専用で確認し、準備できる用途がある場合だけ書き込み用に開きます。
移行が済んでいない台帳は使いません。各処理の直前に承認と残り時間を確かめます。
実行できなかった場合も、収集をきっかけに台帳を作成したり移行したりしません。

## 出力前の点検（#719）

職種は自分が宣言した文書種別に限り、`api.DOCUMENT_REVIEWS` に種別と関数の組を登録できます。
関数は `(db, registry, document, *, allowed)` を受け取り、閲覧範囲内で集めた
`homecare_document_review.Inputs` を返します。texts と material は文面の照合に使い、
issues は確定版に限って加える必須事項、table は最後の承認・停止の番号です。
行と選択肢の符号は英字で始まる32文字以内の半角英数字と下線に限ります。
登録がなくても、元の記録の変更は共通で確かめます。

体験版の職種別の組立て（#2000）では、初期データ・利用できる操作・検証用の演習・資産の生成が同じ職種の集合を参照する。その集合は同梱の宣言（`homecare_shipped.SHIPPED`）とインストールの許可の交わりで、体験版は本番と同じ共通画面と宣言を使い、職種名を比較する分岐を共通業務側に足さない。共通の患者・予定・連携先は職種に属さない初期化が作り、薬局の処方シナリオや診療の要請・指示のシナリオは職種の寄与が担当する。寄与は `begin`（職員と事業所の設定）・患者ごとの hook・`finish`・演習の準備の4つに分かれ、共通の患者の行の順序は構成に関わらず同じで、患者ごとの処理は同じ反復の中で呼ばれる。会話の練習やQRの演習のような職種固有の演習は寄与が用意し、用意しない構成では「この構成では使えない」と明示する。有効でない職種の初期行は作られず、その職種のAPI操作は経路として登録されない。寄与を持たない職種だけの構成は体験版の操作者を作れないので生成を拒む。

体験版の資産が読む移行ファイルは同梱の宣言だけが決め、SQLファイルの有無は職種を決めない。宣言のあるフォルダに未知のSQLや場所の分からない移行ファイルがあるとき、宣言自体が形をなしていないときは生成を明示的に失敗させる。資産の静的な収集は実行せずに依存をたどるため、職種ごとの宣言表（`_DECLARATIONS`）と同梱職種を名前で組み立てる動的な取り込み（`f"{name}_module"`・`f"{name}_tables"`・各職種が宣言する画面アダプタ）は宣言の値から解決し、どちらにも当てはまらない動的な取り込みは従来どおり拒む。既定の薬局だけの構成では操作の集合・初期データ・通信量を変えず、別の構成の患者データがブラウザーの再読込で残ることはない。

事業所の登録情報と台帳の所属の照合（#2018）では、所属は事業所の登録情報が持つ tenant_id と導入先種別（登録情報の profession、台帳の印では industry）の一致だけで決める。有効な職種の一覧・先頭・順序や職員の資格から同一性を推定せず、職種の集合を変えても所属は変わらない。導入先種別は登録時に一度だけ決まり、有効職種の設定とは別に管理する。印の受入表はキーが industry・tenant_id の2つだけ・重複キーなし・職種は `[a-z][a-z0-9]{1,30}` の形・tenant_id は32桁の16進という1つの表で、通常の登録・起動時の再読取・移行・復元と独立した復旧ツールが同じ表に従う。復旧側はアプリの稼働や職種APIに依存せず、同じ規則の独立した実装を持ち、両者は共通の合成例（tests/fixtures/tenant_binding_cases.json）で判定の一致を固定する。職種の値は形だけを検査する不透明な識別子なので、職種を追加しても復旧処理・共通業務側のどこにも職種名を追記しない。新しい台帳には登録情報の職種を書き、既存の印を現在の有効職種や新しい種別で再刻印しない。未知・混在・重複・別事業所・互換性不明なら置換や起動の前に停止し、既存の退避データを保持する。印のない旧版の台帳は、登録情報も持たない従来の組だけが受け入れ、設定入力だけで所属を変更しない。


訪問診療の要請と指示への復帰（#2015）では、受付・当番医・代医が「今日」と患者画面から同じ要請と指示へ戻る。画面は増やさず、今日の行と患者の診療タブに集約し、職種を選ぶ画面・空のタブ・同じ件の別ボードは作らない。今日の同じ行は担当・経過・期限・次の行動をまとめて示し、主操作は1つ（開く）で、補助の操作は行内の詳細に必要な時だけ出す。利用者ごとに今できる操作と未完了の理由だけを表示し、医師でない操作者には医師の確定を出さず理由を示す。患者・依頼元・日時・原文参照・次回の対応は参照で引き継ぎ、患者の照合は人が選び、自動では紐付けない。鍵などの詳細は通知・印刷・検索の抜粋・共有端末の復帰画面に出さない。患者が確定している要請の受付では患者を再検索させず、照合は台帳の選択肢から1回で選ぶ。詳細から戻ると開いた行へ焦点を戻し、保存結果の不明と再試行は書込みの共通処理が区別する。交代・無効化・応答の遅れでは旧い内容を完了とは表示しない。clinic の画面資産（clinic.js・clinic.css）は職種の宣言どおり clinic を有効にした構成にだけ載り、薬局だけの構成のページはバイト単位で変わらない。診療だけの構成では処方・薬歴・調剤の必須入力は現れない。切り戻しでは登録した診療部品を外し、共通の予定・連絡・読取履歴の入口と未完了の照合手順を残す。

訪問診療の指示書の宛先別連絡（#2014）では、一つの改訂について誰にどの版を・どの用件で伝え、どの相手から返答が要るかを宛先ごとに記録する。伝えた版・受領の確認・回答は別の事実で、既読やスタンプ、投稿者の所属だけでは完了しない。一律に指示書の全文は配らず、相手ごとの必要最小限の要点と期限を診療側が作る。改訂で版が進むと開いている宛先だけが再確認へ戻り、要点の変わらない相手は確認を保つ。返信先不明は保留とし、中止・担当交代・翌朝の残件は同じ一覧に残る。伝達と受領確認は core の伝達の記録（#1185）を使い、指示書の版は communication_subjects の対象として版と要約だけを返す。外部事業所のモジュールを導入せず、相手の台帳への書込みも実送信もしない。切り戻しでは新しい候補生成を止め、伝達履歴と未回答の一覧は参照可能に保つ。

訪問診療の発行済み指示書（#2013）では、外部（紙）で発行済みの指示書を系列・版・種類・発行者・記録者・原本参照・発行日・有効期間・取消理由つきで追記する。発行・確認・取消は出来事の追記だけで、版の状態は畳んで読む。事務の仮登録と医師の確認を分け、確認待ちの版は現行版を押しのけず、将来の更新版は現在有効な版を消さない。同時に有効な別種の指示は系列が別なので上書きせず、有効期間の重なりは当人の確認対象として見せる。再発行は変更分だけの入力で前の版を引き継ぎ、同じ原本の再送と2端末の同時改訂は冪等と版の照合で二重に積み上がらない。期限の近い・切れた指示書は予定チェック（clinic_order_expiring）と患者の期限一覧（clinic.order_expiry）に出し、期限不明は未確認とする。診療録の正本や自動発行・算定は扱わない。切り戻しでは追記と通知を止め、版履歴と期限の読取りを残す。

訪問診療の往診の要請（#2009）では、受付が聞いた内容を1件の版つきの要請として clinic モジュールの表に記録する。入力元と原文参照、発生・受電・記録の時刻、依頼元、理由、担当、次の対応と期限を持ち、患者が不明なら照合待ちに残し、同姓や施設部屋から自動では紐付けない。状態は照合待ち→医師確認待ち→折返し待ち／電話完結／往診へ／取下げで、遷移はモジュールの transitions 宣言が正本になる。電話完結の判断と往診への転換は医師資格を持つ者だけが確定し、緊急度や医学的な要否をシステムが決めない。受電しただけでは出動扱いにせず、定期の診療の回数にも入れない。人が往診を選んだ時だけ要請と clinic.house_call の訪問を同一操作で原子的に結び、再送は書込み要求の冪等で同じ結果に戻す。往診へ進んだ要請は結んだ訪問の完了で往診済みと読み、中止なら引き続き未処理として残る。保存されていない応答を完了表示しない。未処理の要請は担当・経過時間・次の一手つきで翌朝の引継ぎの一覧に出る。切り戻しでは新規の受付を止め、既存の未処理・担当・原文と確定済みの訪問は読取り可能なまま引き継ぐ。

訪問診療の登録と担当範囲（#2007）では、診療の完了は医師資格と患者のチームの担当の両方で決める。共通のモジュール契約は done_roles として、訪問種類ごとに完了を許すチームの役割を宣言できる。書き手と訪問の担当職員の両方が、その患者への有効な割当てを持つ場合だけ完了でき、割当てのない医師・担当外の患者・終了した割当ての入力は資格のある別の医師へ暗黙に振り替えず拒否する。役割の割当て自体は従来どおり資格を要求し、主治医（clinic.attending）と代医（clinic.deputy）はどちらも医師資格を要件とする。同時担当は単一保持の役割では起きず、交代は明示の終了を伴い、黙って代替しない。共通業務側に職種名を比較する分岐は追加しない。

訪問診療の月の実績と連絡先（#2008）では、月の実績は訪問の台帳の投影とし、実績用の別の台帳を持たない。定期の回数は visit_counting の宣言だけで数え、往診・同行・電話だけの対応は定期の回数を増やさない。合意した計画からのずれは有効な系列のある患者に限り、その週・月が終わってからだけ出し、固定の回数や算定の可否は判定しない。系列の過去の展開は core の expand_window が担い、モジュールは自分の規則の判定だけを持つ。連絡先の候補は主治医・期間中の代医・時間帯の当番を区別して返し、当番は予定の空きや実施者から推定しない。交代や停止は過去の実績の実施者を書き換えない。
