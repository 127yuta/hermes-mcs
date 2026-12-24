# 在宅文書の種別・項目の共通契約（documents A02）

この文書は、在宅台帳の職種横断の文書について、種別・項目・生成方式・確認条件・版の語彙と検証規則の正本である。実装の正本は `mcs/homecare/core/homecare_document_contract.py` で、ここに書く規則はコードが機械的に強制する。登録の配線（職種モジュールの宣言と Registry への搭載）は A03（#1101）が行うため、この契約自体は DB・API・画面を持たない。

## 用語

- **文書種別（document kind）**: `<module>.<name>` の名前空間つきの符号（例: `pharmacy.care_plan`）。名前空間の検査は職種モジュール契約と同じ形で、Registry への搭載時に `<module>.` の接頭辞が強制される。
- **版（version）**: 種別ごとに1から増える整数。同じ種別の複数の版は共存できる。
- **項目（field）**: 文書の1項目。`item`（スキーマ内で一意のID）・`type`・`required`・`choices`・`max_length`・`generation`（項目ごとの生成方式。任意）・`checks`（候補の検査の名前）・`qualification`（人の項目を保存するのに要る資格の符号。任意）・`paper`（紙面での出し方。既定は `row`）・`label`（画面と紙面に出す表示名）・`group`（項目が入る見出し）を持つ。`qualification` は生成方式が `manual` の項目だけが持て、下書きの保存のときに照合する（`homecare-document-pipeline.md`）。`paper` は `row`（表示名と値の1行）・`lead`（本文の先頭に、見出しの行と全幅の本文で出す。空なら行ごと出さない）・`none`（操作のための項目。紙面・検索・紙面の比較に出さない）のどれかで、`none` は生成方式を `manual` または `llm_candidate` と明示した項目だけが持てる。応答の `form` は項目ごとに `paper` と `qualification` を返し、画面は資格を持たない職員には資格の要る項目を読取りで出す。`label` と `group` は空でもよく、改行を含まない100文字までの文字列に限る。画面と紙面は項目の符号を出さず、`label` が空の項目は「（表示名のない欄）」と出す。同梱の職種が宣言する種別は、どの項目にも `label` を持つ（`tests/homecare/test_homecare_document_registry.py` が確かめる。合成の種別を使うテストが多いので、登録の検査では強制しない）。
- **生成方式（generation）**: 文書の内容の作られ方。`rule`（台帳から規則で起こす）・`manual`（人が書く）・`llm_candidate`（推論の候補。#664 のとおり候補は永続化せず確定は人の操作）。スキーマの値がその版の既定で、`Field.generation` を書いた項目だけはその値を使う。項目の生成方式は `Schema.method(item)` で引く。
- **候補の検査（checks）**: 推論の候補を原文と突き合わせる検査の名前の並び。名前は `<module>.<name>` の形で、検査の登録と規則は `homecare-document-checks.md` に置く。
- **提供先の項目の組（audiences）**: 提供先の関係ごとに、渡してよい項目を挙げた宣言。`{"physician": ("a", "b")}` のような辞書か、関係と項目の組を対にして並べた形で書き、関係の昇順にそろえて持つ。宣言の無い種別は提供先を取らない。ある関係の項目の組は `Schema.provided_items(relation)` で引き、宣言に無い関係は `None` になる。提供先と項目の組の検査は、下書きを開くとき・保存するとき・生成を入れるとき（`homecare-document-pipeline.md`）と、確定と出力の前（`homecare-document-lifecycle.md`）に行う。
- **確認条件（confirmation）**: 確定に必要な条件の宣言。`qualification`（確定する人に必要な資格の符号）と `role`（必要なケアチームの役割）。実際の照合は確定（B04、`homecare-document-lifecycle.md`）が行い、この契約は宣言の形だけを定める。
- **文書対象（subject）**: 文書が誰・何についてのものか。`patient`・`encounter`・`period`・`facility`・`office` の語彙を持つ型付き識別子で、初期実装では単一患者（`patient` 1件）だけを許可する。将来の施設・事業所の文書は語彙の検査を緩めるだけで足せる。

## 項目の型

| 型 | 値 |
| --- | --- |
| `text` | 改行を含まない文字列（`max_length` まで） |
| `multiline` | 改行を含んでよい文字列（`max_length` まで） |
| `date` | `YYYY-MM-DD` の実在する日付 |
| `integer` | 整数（真偽値を除く） |
| `number` | 有限の数値（真偽値を除く） |
| `boolean` | 真偽値 |
| `choice` | `choices` に挙げた値のいずれか |
| `lines` | 文字列（各 `max_length` まで）の並び |

## 検証規則

定義の登録時（`Contract` を作るとき）に拒むもの:

- 種別+版の重複（`duplicate_version`）、スキーマ内の項目IDの重複（`duplicate_item`）
- 名前空間の無い種別（`invalid_document_kind`）、形の不正な項目ID（`invalid_item_id`）、1未満の版（`invalid_version`）
- 未知の項目の型（`invalid_field_type`）、未知の生成方式（スキーマと項目のどちらでも `unknown_generation`）
- `choices` の無い `choice`、あるいは `choice` でない項目の `choices`、項目の無いスキーマ（`invalid_field`・`invalid_schema`）
- 文字列でないか、改行を含むか、100文字を超える `label`・`group`（`invalid_field`）
- 形の違う名前か重複のある `checks`、生成方式が `rule` の項目の `checks`（`invalid_field`）
- 形の違う名前の `qualification`、生成方式が `manual` でない項目の `qualification`（`invalid_field`）
- `row`・`lead`・`none` のどれでもない `paper`、生成方式を `manual` または `llm_candidate` と明示していない項目の `paper="none"`（`invalid_field`）
- 生成方式が `llm_candidate` なのに `checks` の無い項目（`candidate_checks_required`）
- 未知の文書対象の種類（`unknown_subject_kind`）、名前空間の無い確認条件の符号（`invalid_confirmation`）
- 提供先の項目の組の誤り（`invalid_audience`）: 対の形でない宣言、形の不正な関係、関係の重複、空の組、組の中の項目の重複、スキーマに宣言していない項目

読取り時に拒むもの:

- 未知の種別（`unknown_document_kind`）、整数型以外の版（`invalid_version`）、未登録の整数の版（`unknown_version`）、未知の項目（`unknown_item`）
- 必須項目の欠落・型の合わない値（`invalid_instance`）
- 未知の項目の生成方式を引いたとき（`Schema.method`。`unknown_item`）

書きかけの下書きは `read_instance(..., partial=True)` で読む。このときだけ必須項目の欠落を問題にせず、型と未知の項目の検査は変わらない。確定した文書は既定（`partial=False`）で読む。

文書の対象の形は `validate_subject` で検査できる。文書を開く流れはこの関数を呼ばない（「版の約束」）。対象は患者1人に限る。語彙に無い種類は `unknown_subject_kind`、未対応の対象は `unsupported_subject`、患者番号の誤りは `invalid_subject` として、入力値をエラーに含めずに拒む。

## 画面へ渡す項目の定義

`Schema.form(items)` は、画面が入力欄と紙面を描くための項目の定義を、スキーマの順で返す。`items` に挙げた項目だけを返し、提供先の関係の組の外にある項目は出さない。1件は次の形である。

```
{"item", "label", "group", "type", "required", "choices", "max_length", "method", "paper", "qualification"}
```

`choices` は並び、`method` は `Schema.method(item)` の生成方式である。`paper` と `qualification` は項目の宣言のままで、宣言の無い項目では `"row"` と `""` になる。文書の読取り（`get`・`version`）と出力は、この定義を `form` として値と同じ応答に載せる（`homecare-document-lifecycle.md` の「読取り」）。定義は文書の様式の版のもので、digest には入らない。

## 版の約束

確定した文書は種別と版を記録し、読むときはその版のスキーマで読む（`Contract.schema(kind, version)`・`read_instance`）。`read_instance` は項目の型と必須条件を検査し、`lines` のリストを複製して返す。文書の対象（患者）が正しいかどうかは、文書を開くときに、用途の検証（B01 の `validate_request`）が確かめる。`validate_subject` は対象の形を確かめる関数で、文書を開く流れからは呼ばれない。

項目の追加・型の変更・表示名と見出しの変更は新しい版として登録し、登録済みの版は変えない。これにより、雛形を直しても過去の確定文書の読み方は変わらない。古い版の文書に、その版に無い項目を混ぜることはできない。

## 非目標

- 文書の保存・確定・出力の経路（B 系列）、共通エディタ（C 系列）、修正フィードバック（D 系列）はこの契約の範囲外。
- 職種モジュールの宣言への搭載とRegistryの検査は A03（#1101）。
- 既存の薬局文書（`pharmacy_plan_document.py` 等）は、まだこの契約に載せていない。A04（#1102）が行ったのは描画の共通化（`homecare_document_render.py`）までで、この契約への移行は文書ごとに後の課題で行う（薬局の報告書は C01、#1107）。この契約の追加だけでは実行時の挙動は変わらない。
