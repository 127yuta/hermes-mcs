# 在宅台帳の権限の表

起動の形ごとに、どの操作まで進めるかを示す（#457）。経路ごとの一覧は載せない。一覧の正本は各経路の登録と `homecare_registry.describe` の出力である。

## 段と起動の形

経路は `level` で必要な段を宣言する（`homecare_auth.LEVELS`）。dispatcher（`homecare_api`）は、処理に入る前に起動の上限と比べ、上限を超える経路を `auth_required` で拒む。

| 段 | 通常起動 | ログイン済み・資格なし | ログイン済み・資格あり |
| --- | --- | --- | --- |
| `read_only`（閲覧） | 可 | 可 | 可 |
| `nonclinical_write`（臨床に当たらない書込み） | 可（設定で不可にできる） | 可 | 可 |
| `clinical_draft`（臨床の下書き） | 不可（設定で可にできる） | 可 | 可 |
| `clinical_confirm`（臨床の確定） | 不可（設定でも変えられない） | 段は通る。資格の要る操作は、操作の側で拒む | 可 |

- 通常起動の上限は設定 `core.security.normal_mode_write_level` で決まる。既定は `nonclinical_write` である。
- 管理者の権限は段を上げない。管理者も、通常起動では確定できず、資格の要る操作には資格が要る。
- read の `level` は、省くと `read_only` になる。今はすべての read がこの段で、どの起動からも使える。
- 患者ファイルの閲覧（`file`）は経路の表に無く、段の検査を受けない。患者の範囲の検査と閲覧の記録は、専用の処理が行う。

## 段のほかに確かめること

| 確かめること | 確かめる場所 | 拒否の符号 |
| --- | --- | --- |
| 実行者が在籍中の職員か | 各操作（`homecare_records.require_actor`） | `actor_required` |
| 管理者か（職員の登録・変更、管理者だけの設定） | 各操作 | `admin_required` |
| 常駐のログインか（保護する設定） | `homecare_settings.update_tx` | `resident_required` |
| 訪問の種類が求める資格（実施済みの訪問） | `homecare_visits` | `visit_not_qualified` |
| 薬剤師の資格（薬局の確定） | `pharmacy_staff.require_pharmacist` | `pharmacist_required` |
| 文書の種別が求める資格と、その患者のケアチームでの役割 | `homecare_document_lifecycle` | `not_qualified` |
| 患者が起動の範囲の中か | dispatcher と各操作 | `project_not_allowed` |

- 訪問の実施のように、入力によって確定になる操作は最低限の段を宣言し、確定する箇所で `clinical_confirm` を求める。
- read が患者の範囲をどう確かめるかは、`subject` の宣言で決まる（[職種モジュールの契約](homecare-module-contract.md)の「read の `subject`」）。
- 拒否の応答は符号だけで、本文と患者名を含まない。拒否した操作は台帳に何も書かない。

## 出力の宣言

印刷・CSV・写しの文のように、台帳の情報を外へ出す経路には `effect="output"` を付ける。

- 付ける目安は、出力の記録（`homecare_outputs.record_output`）を残すことである。
- `effect` は経路が何をするかの宣言で、可否を変えない。可否は `level` で決まり、今の出力はすべて `nonclinical_write` である。
- 1つの handler を複数の経路で使うときは、出力する経路にだけ付ける。試験は handler ごとに照合するので、すでに印のある経路と handler を共有する経路では、付け忘れを見つけられない。

## 経路を足すとき

1. write は `level` を必ず宣言する。read は、閲覧より上の段が要るときだけ `level` を書く。
2. 出力の記録を残す経路には `effect="output"` を付ける。
3. 試験は `tests/homecare/test_permission_matrix.py` が登録から経路を集めて行うので、経路の名前を足す必要はない。臨床の下書きか確定の段にした write だけは、`tests/homecare/test_write_levels.py` の一覧にも足す。
