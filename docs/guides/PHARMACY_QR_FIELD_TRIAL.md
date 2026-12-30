# 薬局QRの試験手順書（院外処方箋と電子お薬手帳）

紙の院外処方箋（JAHIS11）と電子お薬手帳（JAHIS 24-104、以下「手帳」）は、別々に試行の可否を判定する。
R09（#1629）では合成見本を作り、読み取った原指示、登録・訂正した処方、手帳の調剤結果を照合する。
実端末での読み取りは v1.5.4 の紙の試験（R10）と手帳の試験（Q21、#1620）に分ける。どちらもこの手順書の記入例を実績に含めない。

## 1. 試験に使えるデータと環境

- 架空の患者と一時DBだけを使う。実患者の氏名・生年月日・処方・調剤記録や、実帳票の匿名化データは使わない。
- 本番台帳（`~/.mcs/data/`）、本番設定、実 MCS・Slack・Discord・LINE WORKS から隔離する。
- この手順で作る見本と、導入先のレセコンが架空患者用に出力した帳票は別々に集計する。レセコンで出せない帳票は「未測定」とする。
- リポジトリと Issue に載せるのは手順・合成正解・匿名集計・採否判定だけとする。画像、QR本文、個人情報、実機ログは載せない。
- 自動試験、合成画像の復号、実ブラウザーの操作、実端末による印刷物の読み取りは別々に集計する。

## 2. 事前決定チェックリスト（実施前に必ず確定する）

実施前に以下を記録し、所有者の承認範囲（環境・対象・期間）を確認する。

| 項目 | 記録欄（実施時に記入） |
| --- | --- |
| 対象 Git SHA | 集約したコミットの完全な SHA |
| 実行先・隔離 DB パス | （例：検証専用の一時ディレクトリ配下の隔離 DB） |
| 導入先 Mac 機種・macOS・復号経路 | （Vision / 併用復号器の有無・バージョン） |
| 撮影端末（iPhone 機種・iOS・Safari / Chrome・タブレット） | （機種・OS・ブラウザー別に分けて記録） |
| 印刷環境（印刷機・倍率・用紙サイズ・印字濃度） | （A4 / 縮小印刷の有無・実測倍率） |
| QR 実寸・セル幅（mm） | （定規またはマイクロスコープでの実測値） |
| 紙の仕様と復号条件 | 版・列数・終端（CRLF、EOF）・連接の有無・写真の縦横の画素数 |
| 電子お薬手帳QR 仕様（版・出力区分・コード種別・患者欄有無） | （例：JAHISTC08 / 区分1 / 漢字・8bit 混在） |
| 手帳同一形式ファイル出力可否（`#632` 判断材料） | （可 / 不可 / 未確認。※ファイル取込は実施しない） |
| 合成印刷物・一時 DB の廃棄方法 | （シュレッダー廃棄・一時ディレクトリ削除・責任者） |

### 2.1 合成見本を作る

隔離した Mac で、リポジトリのルートから実行する。出力先は試験ごとに空のフォルダを使う。
実端末で撮影するときは、各フォルダの `page.html` を A4・倍率100%で印刷する。ヘッダーとフッターは外す。

```sh
qr=scripts/development/check_pharmacy_qr.py
out=$(mktemp -d)
python3 "$qr" page --format rx --codes 1 --out "$out/paper"
python3 "$qr" page --format rx --codes 1 --cell-mm 0.25 --out "$out/paper-small"
python3 "$qr" page --codes 6 --out "$out/book"
python3 "$qr" page --profile r09 --scenario multi_page_append --out "$out/join"
python3 "$qr" page --profile r09 --scenario split_separate --out "$out/rounds"
python3 "$qr" page --profile r09 --scenario correction_and_book --out "$out/pair"
python3 "$qr" page --profile complex --out "$out/complex"
```

手帳は `--codes` に 1、3、6 を指定できる。どの見本でも `--cell-mm` を省くと大判になる。
0.25 mm は小さな印字を試す値で、導入先の実寸は別に測る。各ページで100 mmの線と、四方の白い余白4セルを除く各QR本体の幅を測り、印刷倍率と余白欠けも記録する。

### 2.2 見本ごとに照合する

写真と同じ見本の `expected.json` を指定する。下のファイル名は合成写真の保存先に置き換える。

```sh
python3 "$qr" read paper.png --expect "$out/paper/expected.json"
python3 "$qr" read book.png --expect "$out/book/expected.json"
python3 "$qr" read page2.png --next-page page1.png --expect "$out/join/expected.json"
```

連接（`multi_page_append`）は1文書を2ページに分け、文字の途中で切った2片を復元する。紙面の連接番号は1から、読取結果の位置は0から数える。
分割調剤（`split_separate`）は3回中の初回と2回目を別紙にした2文書で、どちらも今回10日、総数30日。こちらも `--next-page` で2枚を渡す。
用紙のページ、連接位置、見本内の文書番号、調剤回、登録後の処方IDを別欄に記す。旧見本の連接情報は復号時に補わず、上の手順で作り直す。

| `--scenario` の指定 | 診断で照合する内容 | 受付時の期待結果 |
| --- | --- | --- |
| `multi_independent` | 2機関の各1明細 | 2処方の入力候補。処方元を混ぜない |
| `multi_page_append` | 2片、1処方、1 RP、2明細。順逆とも一致 | 先頭や続きが欠けたら待機。足りない紙を撮り直す |
| `split_separate` | 別の調剤回で連接なし | 同じ回としてまとめない |
| `duplicate_paper` | 同じ2個を読んで1文書。1個不足・1個余分ならバイト不一致 | 再送しても処方1件、作業1件 |
| `mixed_versions`、`unsupported_10_82` | 前者は正常1件と非対応10、後者は非対応10と処方のない82 | 混在時は撮影全体を止める。82だけでも登録0件 |
| `mixed_paper_book`、`correction_and_book` | 紙と手帳が各1文書。紙だけにある指示を保持 | 紙を登録して手帳を照合。第4.4節の件数と照らす |
| `paper_quantities`、`conflicting_portions` | 各6 RP・7明細。後者だけ日量と内訳が矛盾 | 第4.4節の用量・対象行を照合。矛盾の解消前は保存0件 |

結果の `checks` でバイト列（`raw_bytes`）、構造（`structured_append`・`split_911`・2枚の場合は `pages`）、解析結果（`parsed`）、件数（`counts`）、明細（`details`）を別々に記す。
拒否例では所定のエラーと一致しても診断は成功する。未判定の `null` を合格に含めない。画面の表示、保存と再表示は第4節で別に判定する。

## 3. 30 試行層別記録様式（通常印刷条件）

通常印刷で試す主な条件を先に決め、各条件30試行を目安にする。機種、ブラウザー、QRの規格が異なる結果は合算しない。
30試行に満たない条件には分母と「未達（安全性保証なし）」を明記する。

### 3.1 形式ごとの判定票（R10・Q21）

条件IDに第2節の記録を結び付ける。A4の配置（1・3・6個、近接）、分割方式、文字種（漢字・8ビット・混在）、患者欄の有無を区別する。
開始した試行は失敗・中断を含めて分母に残す。初回は予定した全ページを1回ずつ撮り終えた時点で判定する。予定した続紙と失敗後の再撮影を別々に数える。

#### 紙の判定票（R10）

| 条件ID・印刷元・端末 | 版・ページ・連接位置・文書・調剤回 | 初回一致 / 再撮影込み一致 | 続紙 / 再撮影の回数 | 原本と一致した明細 / 全明細 | 正しく登録・再表示 / 開始数 | 判定・停止理由・復帰先 |
| --- | --- | --- | --- | --- | --- | --- |
| P-01・条件別に記入 | 未測定 | 未測定 | 未測定 | 未測定 | 未測定 | 未確認 |
| 記入例（仮定）・合成紙・Mac | 11・1枚・なし・1文書・初回 | 27/30・29/30 | 0・3 | 209/210 | 29/30 | 1明細の無警告脱落で中止。原本を見て手入力 |

#### 手帳の判定票（Q21）

| 条件ID・印刷元・端末 | 版・配置・連接・911・患者欄 | 初回一致 / 再撮影込み一致 | 続紙 / 再撮影の回数 | 保留 / 既存照合 / 新規の件数 | 正しく完了・再表示 / 開始数 | 判定・停止理由・復帰先 |
| --- | --- | --- | --- | --- | --- | --- |
| T-01・条件別に記入 | 未測定 | 未測定 | 未測定 | 未測定 | 未測定 | 未確認 |
| 記入例（仮定）・合成手帳・iPhone Safari | 08・1個・なし・なし・あり | 27/30・29/30 | 0・3 | 0・29・0 | 29/30 | 読取不能1件は既存処方に戻る。安全上の誤り0件でこの条件の仮目標に到達 |

記入例は判定の練習用で、実測値はすべて未記入。手帳は単独、3個の911分割、6個の連接と911の併用、近接配置、患者欄省略も分けて試す。
標準の `--codes 6` は911分割を含む。構造的連接との併用は別の試験条件で、出力できなければ未測定とする。
両票に次の内訳を付ける。誤りは別々に数え、該当する欄すべてに計上する。

| 条件ID | バイト / 構造 / 画面表示 / DB保存 / 再表示の一致数と分母 | 誤患者 / 誤候補 / 脱落 / 誤量 / 二重登録 | 権限外の照合 / 外部送信の試行 | 補正時間 / 手入力復帰数 | 再試験したSHA・再開可否 |
| --- | --- | --- | --- | --- | --- |
| 紙・手帳別に記入 | 未測定 | 未測定 | 未測定 | 未測定 | 未確認 |

通常条件ごとに初回27/30以上、1回再撮影込み29/30以上が試行導入の仮目標。第5節の中止条件を優先する。
全30件が一致しても安全性の統計的な保証にはならない。読めた件数と正しく保存できた件数を取り違えない。

### 3.2 悪条件・安全停止と復帰の別表（通常成績に合算しない）

薄印字・折れ・反射・余白欠け・FAX 相当・無関係 QR・カメラ権限拒否について、誤登録なく安全に停止し、撮り直し・写真選択・手入力／前回 Do・広い端末案内へ復帰できることを確認する。

| 悪条件 | 試行回数 | 期待する安全停止表示 | 誤登録・部分保存 | 復帰導線（撮り直し / 写真選択 / 手入力 / 途中取消） | 結果 |
| --- | --- | --- | --- | --- | --- |
| 薄印字・かすれ | | 読取不能メッセージ＋再撮影案内 | 0件 | 撮り直し／写真選択／手入力へ切替可 | |
| 紙の折れ・たわみ | | 読取不能または不足片案内 | 0件 | 撮り直し可 | |
| 照明反射 | | 反射回避の案内 | 0件 | 撮り直し可 | |
| QR 余白（クワイエットゾーン）欠け | | 検出不可＋余白確保案内 | 0件 | 撮り直し可 | |
| FAX 相当の低品質印字 | | 安全停止＋手入力案内 | 0件 | 手入力切替可 | |
| 無関係 QR（URL 等） | | 対象外案内（開かない・保存しない） | 0件 | 続行・取消可 | |
| 独立QRと不完全な連接の混在 | | 欠けた片を案内し、完成分も登録せず待機 | 0件 | 続紙を撮るか全体を取り消して原本へ | |
| カメラ拒否（NotAllowedError） | | 権限再要求ループせず写真選択・手入力へ誘導 | 0件 | 写真選択／手入力可 | |

### 3.3 操作負担比較表（順序入れ替え計測・U12 比較票準拠）

同じ実施者が同程度の合成処方を使い、実ブラウザーで5経路の順序を入れ替える。iPhone Safari、iPhone Chrome、Mac、タブレットの結果を分ける。
処方の入力方法を選び始めてから、正しい保存・照合が画面で確認できるまでを測る。中断したらその時点までの時間と理由を記す。
撮り直し、待ち、訂正、手入力への切替も含める。狭い画面で手入力できない場合は広い端末への案内を確認する。

| 経路 | 端末・順序 | 正しく完了 / 全試行 | 訂正欄数 / 打鍵 / タップ | 撮り直し / 中断 / 復帰 | 待ち / 補正（秒） | 全経過（秒）の中央値 / P90 |
| --- | --- | --- | --- | --- | --- | --- |
| 空欄から手入力 | | | | | | |
| 前回Do | | | | | | |
| 紙から新規 | | | | | | |
| 手帳から新規 | | | | | | |
| 既存処方に照合 | | | | | | |

正常例の追加承認と紙の交付日再入力は各0回、手帳の同日指定は1操作以内。既存照合は交付日・処方薬・正式用法の再入力が各0件であることを確かめる。
第4.4節の2欄訂正と、連接がそろわず手入力に戻る例も測る。手入力や前回Doの方が早い例を残す。
[U12の集計](../../scripts/development/score_rx_entry.py)に合わせ、失敗と成功を分け、少数なら個別値を記す。P90は所要時間の90パーセンタイルを示す。
操作記録には患者・職員のID、時刻、自由文、画像を含めない。DOM試験や成功例だけから実務の短縮率を求めない。

## 4. X16 6 系統チェックリスト（複雑処方・調製・注射）

対象 6 系統それぞれに **明示値・省略値・調剤変更** の合成手帳を用意する。手帳に記載がない項目が「正しく未確定」と表示されれば期待どおりとし、**全明細の復号成功** と **自動入力可能率** を別々に集計する。導入先レセコンで出力不能な形式は「未試験」と記録する。

| 系統 | 試験パターン（明示値 / 省略値 / 調剤変更） | 復号成功 | 自動入力可否（別集計） | 必須安全不変条件の確認 | 結果（合格 / 不合格 / 未試験） |
| --- | --- | --- | --- | --- | --- |
| 1. 粉砕 | 明示値・省略値・調剤変更 | | | 原本未確認の粉砕可否を自動で実行可能にしない | |
| 2. 一包化 | 明示値・省略値・包外変更 | | | 包外理由・一包化対象行が欠落・無断統合されない | |
| 3. 軟膏混合 | 明示値・比率省略・混合変更 | | | 混合順・比率・全量が無断変換されない | |
| 4. 散剤混合 | 明示値・省略値・変更 | | | 秤量・力価区分（製剤/力価）が無警告で置き換わらない | |
| 5. 一般注射 | 明示値・経路省略・変更 | | | 投与経路・投与方法・単位（管/mL 等）が欠落しない | |
| 6. 麻薬持続注射 | 明示値・流量省略・変更 | | | **手帳の全量が速度・1 回量へ無断転用されない。** 原本未確認の調製を実行可能にしない | |

### 4.1 K01〜K15 の症例と担当テスト（Q20）

[X01 の合成症例表](../../tests/fixtures/rx_complex_cases.json)で症例 ID を選ぶ。症例の `book` には手帳の補足、対応する `profiles` の `book` には薬品と用法がある。照会後に人が入力する値は `manual`、薬品行ごとの正解は `expected` と `expected_potency` で照合する。`check` では「不明」「未記載」「明示的になし」「対象外」を区別し、理由を確かめる。

表の K 番号から試験ファイルを開ける。症例 ID は通し試験との対応を示す。個別試験では各項目の正常な結果と、保存の拒否・工程の停止・再確認のうち該当する動作を確かめる。

| 受入 | 症例 ID と確認する内容 | 正常系 | 停止・保留系 |
| --- | --- | --- | --- |
| [K01](../../tests/homecare/test_pharmacy_rx_complex_cases.py) | 全25症例。紙・手帳・照会後の入力を区別 | `test_three_origins` | `test_review_and_history` |
| [K02](../../tests/homecare/test_pharmacy_instructions.py) | `crush_mix_pack`、`two_sites` の対象行と指示の変更履歴 | `test_create_update_reorder_remove_and_content_digest_follow_instruction_versions` | `test_copy_requires_instructions_and_validates_origin_patient_and_version` |
| [K03](../../tests/homecare/test_pharmacy_instructions.py) | `alternate_days`、`weekdays`、`pause`、`alternating`、`increase_then_taper`、`unequal`、`prn` の服用日・段階・条件 | `test_x03_weekdays_specific_dates_cycle_alternating_titration_and_prn` | `test_x03_schedule_rejects_inconsistent_days_overlaps_and_prn_contradictions` |
| [K04](../../tests/homecare/test_pharmacy_instructions.py) | `one_pack`、`separate` の時点・対象・包外理由 | `test_x04_packing_by_timing_date_cross_rp_and_coexistence_with_crush` | `test_x04_packing_rejects_conflicts_and_invalid_exclusion_reasons` |
| [K05](../../tests/homecare/test_pharmacy_instructions.py) | `crush`、`half`、`decapsulate`、`tube` の加工指示と薬剤師の確認 | `test_x05_processing_separates_instruction_from_pharmacist_confirmation` | `test_x05_processing_rejects_clerk_confirmation_and_missing_evidence` |
| [K06](../../tests/homecare/test_pharmacy_instructions_complex.py) | `crush_mix_pack` の構成薬・対象 RP・仕上がり量 | `test_x06_mixing_components_finish_quantity_and_scopes` | `test_x06_mixing_rejects_sum_mismatch_ratio_conflict_and_cross_rp_split` |
| [K07](../../tests/homecare/test_pharmacy_instructions_complex.py) | `ointment`、`two_sites` の部位別の配合・容器数 | `test_x07_topical_mix_components_base_site_and_containers` | `test_x07_topical_mix_rejects_container_mismatch_and_unit_confusion` |
| [K08](../../tests/homecare/test_pharmacy_instructions_complex.py) | `powder`、`liquid` の製剤量・原薬量・賦形量・分包数 | `test_x08_powder_liquid_mix_separates_product_ingredient_excipient_and_packets` | `test_x08_powder_liquid_mix_rejects_basis_confusion_and_double_counting` |
| [K09](../../tests/homecare/test_pharmacy_instructions_complex.py) | `self_injection`、`intermittent` の交付本数・1回量・経路・間隔 | `test_x09_injection_separates_dispensed_units_dose_route_technique_and_interval` | `test_x09_injection_rejects_non_injection_line_route_conflicts_and_unit_mismatch` |
| [K10](../../tests/homecare/test_pharmacy_instructions_complex.py) | `infusion`、`home_nutrition` の混注内容・希釈液・バッグごとの量 | `test_x10_injection_mix_bags_diluent_components_and_single_fill` | `test_x10_injection_mix_rejects_volume_mismatch_invalid_role_and_double_count` |
| [K11](../../tests/homecare/test_pharmacy_instructions_complex.py) | `continuous_rescue` の流量・濃度・時間単位 | `test_x11_continuous_infusion_exact_checks_and_preserves_leading_zero` | `test_x11_continuous_infusion_forbids_implicit_unit_conversion_and_tenfold_error` |
| [K12](../../tests/homecare/test_pharmacy_instructions_complex.py) | `continuous`、`pca`、`continuous_rescue` の持続投与・PCA・別薬の頓用 | `test_x12_narcotic_pca_separates_basal_pca_delivery_form_and_pharmacist_confirmation` | `test_x12_narcotic_pca_rejects_clerk_direct_ampoule_and_pca_contradictions` |
| [K13](../../tests/homecare/test_pharmacy_instructions_x13_x17.py) | `two_sites`、`continuous_rescue` の変更箇所と未記載欄 | `test_x13_detects_decimal_10x_timing_site_and_pca_single_axis_diffs` | `test_x13_never_equates_unconfirmed_or_omitted_items` |
| [K14](../../tests/homecare/test_pharmacy_instructions_x13_x17.py) | 通常処方と複合例で開く詳細欄、前回Doの再確認 | `test_x14_simple_rx_opens_zero_sections` | `test_x14_complex_rx_opens_only_required_sections_and_flags_reconfirm_fields` |
| [K15](../../tests/homecare/test_pharmacy_x16_acceptance.py) | `two_sites` の右脚だけを別接続で訂正 | `test_x16_second_connection_corrects_only_the_selected_site[registered]` | `test_x16_second_connection_corrects_only_the_selected_site[before_start]`、同試験の `[audited]`、`[ready]`、`[provided]` |

### 4.2 Q20 へ渡す自動試験の結果（K16）

各項目の個別試験に加え、[X16 の通し試験](../../tests/homecare/test_pharmacy_x16_acceptance.py)の `test_x16_manual_book_and_previous_do[症例ID]` で全25症例を照合する。画像の復号結果と薬品情報には合成データを使う。次の表は操作後に一時 DB に残る件数の期待値を示す。実測値は実行時に記入する。

| 操作 | 処方 / 調剤資料 / 調剤作業 | 確認する内容 |
| --- | --- | --- |
| 手入力で1件登録し、手帳を読み取って保留前に確認 | 1 / 0 / 1 | 手帳の201の全量や281・311の補足から、流量・1回量・加工の適否を決めない |
| 手帳を保留し、元の処方に関連付け | 1 / 1 / 1 | 保留と関連付けの両時点で同じ件数。元の処方と工程を変更しない |
| 前回Doで別日に登録し、別接続から同じ要求を再送 | 2 / 1 / 2 | 資料の対応は元の処方のまま。工程の入力完了と処方登録の監査記録は各2件。用法の学習と入力統計の追加は各0件 |

複合例では、粉砕・PCA が未確認のときに包装が止まることと、訂正前の指示や提供済み報告が残ることも確かめる。注射の比較は `test_x16_injection_changes_one_axis` で単位・量の意味・経路を1項目ずつ変える。`test_x16_volume_never_supplies_a_rate_and_omitted_does_not_mean_none` では全量と流量、未記載と「なし」を区別する。

関連する試験結果も同じ SHA で記入する。各試験の件数は上の表と分ける。

- [Q20](../../tests/homecare/test_pharmacy_q20_e2e.py) の `test_q20_all_paths_counts_matrix_and_complex_comparisons` で手帳からの新規登録と調剤変更、`test_q20_full_techo_lifecycle_counts_permissions_and_history_after_disable` で関連付けの解除・取消・復元を確認する。
- [移行試験](../../tests/homecare/test_pharmacy_migration_acceptance.py)の `test_instruction_migration_rolls_back_and_keeps_existing_sources_on_retry` で移行失敗後の再実行を、[復元試験](../../tests/ops/test_mcs_backup_homecare.py)の `test_dispensing_source_and_historical_positions_survive_grouped_restore` で調剤資料と旧版の行の対応を確認する。

| 対象 SHA / 環境 | K番号 / 症例 ID / テスト名 | 正常系 / 停止系 | 実測件数・不一致の理由 | 独立レビューの指摘と対応 |
| --- | --- | --- | --- | --- |
| 集約候補 / Linux | K01〜K16の該当行ごとに記入 | 未実行 / 未実行 | 未集計 | 未確認 |

誤対象・誤単位・無警告の欠落・手帳から根拠なく確定した指示・二重登録を別々に数える。いずれも0件が必要で、未実行を0件と記録しない。自動試験と画面試験の結果を分け、未試験の症例は有効化しない。

### 4.3 Q21 へ渡す手帳の実機試験票

次の表は X01 の合成手帳にある補足と、原本で人が確認する項目を示す。明示値・省略値・調剤変更ごとに、実際に出力できた項目と未確定のまま残す項目を先に記入する。

| 系統 / 症例 ID | 合成手帳の補足 | 人が確認する項目 |
| --- | --- | --- |
| 粉砕 / `crush` | 粉砕 | この製品を粉砕できるか |
| 一包化 / `one_pack` | 一包化 | 対象の服用時点 |
| 軟膏混合 / `ointment` | 混合 | 混合後の安定性 |
| 散剤混合 / `powder` | 賦形あり | 包数。日数だけでは決めない |
| 一般注射 / `self_injection` | ペン型 | 1回量と投与経路。交付本数や容器から推定しない |
| 麻薬持続注射 / `continuous`、`pca` | 持続 | 流量・交付形態・PCA の有無。追加なしは別紙で確認し、追加があれば1回量・ロックアウト時間・上限の対象時間を確認する |

下の行は症例・パターンごとに複製し、iPhone Safari、iPhone Chrome、Mac、該当するタブレットに分けて記録する。第2節に機種・OS・復号経路を記し、第3節の条件 ID で印刷条件、撮り直しと操作負担の記録に結び付ける。

| 条件 ID / 症例 ID / 端末 / パターン | 手帳にある値 / 原本で人が補う欄 | 開始数 | 全明細の復号 / 自動入力可能 | 正しく停止 / 補正後に一致 | 秒数 / 中断・復帰 | 判定・理由 |
| --- | --- | --- | --- | --- | --- | --- |
| 端末・条件別に記入 | `book` と `check` を参照 | 未測定 | 未測定 / 未測定 | 未測定 / 未測定 | 未測定 | 未確認 |

各結果に分子と分母を記す。原本で確認するまで未確定にした欄を、自動入力の成功に含めない。自局で出力できない形式は未試験とする。[印刷器](../../scripts/development/check_pharmacy_qr.py)の `--profile complex` は紙の院外処方箋用で、Q21の手帳の成績には含めない。未測定の条件から試行可・公開可とは判定しない。

### 4.4 紙の原指示と訂正後の正解（R09）

解析後の全欄は[印刷用の正解](../../scripts/development/pharmacy_qr_answers.py)と照合する。
登録の正解は[一時DBの通し試験](../../tests/homecare/test_pharmacy_qr_field_trial.py)に別に記す。読み取った値で正解を作り直さない。
空の一時DBから始め、各操作後の総数を「処方 / 調剤資料 / 調剤作業」の順に記す。QRの個数や履歴の版数は数えない。

| 操作 | 期待件数 | 再取得して照らす内容 |
| --- | --- | --- |
| 撮影、入力開始、補正、保存前の確認、取消 | 0 / 0 / 0 | 用法記憶、登録の監査記録、入力統計も増えない |
| 紙を先に登録 | 1 / 0 / 1 | 紙の交付日を使い、調剤日は空欄 |
| 手帳を先に保留 | 0 / 1 / 0 | 調剤資料だけが保留中。交付日は作らない |
| 先に処理した一方に他方を関連付ける、または同時撮影して登録・照合する | 1 / 1 / 1 | 同時撮影は正順・逆順とも同じ。別接続で保存し、応答喪失後に再送しても処方登録の監査は1件 |
| セット完了・報告提供後に2欄を訂正 | 1 / 1 / 1 | 作業は再確認、手帳は旧版参照。過去の工程と提供済み報告を保持 |
| 薬剤師が訂正版に再照合 | 1 / 1 / 1 | 1行目同士を結び、銘柄と日量の差を表示。事務職員と対象範囲外からの照合は0件 |

`correction_and_book` は同じ架空患者、同じ処方元の内科、朝夕食後の1日2回。次の3行を別々に照合する。

| 対象 | 日付 | 薬品と規格 | 日量 / 日数 | 補足 |
| --- | --- | --- | --- | --- |
| 紙の原指示 | 交付 2026-12-17 | 先発品5 mg | 2錠 / 14日 | 含量規格変更不可 |
| 登録した処方 | 交付 2026-12-17 | 同じ先発品5 mg | 当初2錠 / 14日、訂正後3錠 / 10日 | 制限は同じ行に残す |
| 手帳の調剤結果 | 調剤 2026-12-18 | 後発品5 mg | 2錠 / 10日 | 紙の制限を手帳に転記しない |

`paper_quantities` は3回中の初回。内服は総数42日のうち今回14日。3〜5行目の用法は原本で確認して補う。登録後は1 / 0 / 1。

| 行 | 原指示 | 登録後の正解 |
| --- | --- | --- |
| 1 | 日量2錠、221の内訳1.5錠と0.5錠 | 内訳の順と、この行だけの後発品変更不可を保持 |
| 2 | 241の1回量1/2錠、1日2回 | 日量1錠。分数を残す |
| 3・4 | 10 gを今回2本、20 gを今回1本 | 各20 g。原指示の1本量・本数を区別 |
| 5 | 3容器、211の換算係数250 | 表示は3容器、換算先の単位はmL。係数を用量にしない |
| 6・7 | 同じ薬の朝2錠、夕1錠 | 各1日1回。別のRPと元行を保持 |

`conflicting_portions` は1行目の内訳だけが1.5錠と1.5錠。日量2錠を入力し直しただけでは保存できない。
原本を確認し、内訳を1.5錠と0.5錠に補正する。再表示で原指示の矛盾と補正値を見分けられることを確認する。

### 4.5 親の受入項目ごとの試験と復帰先

番号は親課題 #1424 と共通仕様 #1429 に従う。個々のテスト名にある作業番号とは区別する。
下表は自動試験の参照先と、現地で確かめる項目を示す。実行結果は第8節に記録する。件数の順は第4.4節と同じ。

| 受入 | 試験名 | 期待結果と、失敗時に戻る先 |
| --- | --- | --- |
| R01 | [`test_r01_version_and_legacy_record_rejection`](../../tests/homecare/test_pharmacy_jahis_rx_extended.py)・[`test_11_and_51_and_the_two_dates_have_different_meanings`](../../tests/homecare/test_pharmacy_rx_origin_cases.py) | 紙の51は交付日、手帳の51は処方元。必須欄・順序・終端・版の不正は0 / 0 / 0。原本を確認して再撮影 |
| R02 | [`test_r02_split_dispensing_and_structural_errors`](../../tests/homecare/test_pharmacy_jahis_rx_extended.py)・[`test_r09_each_split_amount_and_target_survives_registration`](../../tests/homecare/test_pharmacy_qr_field_trial.py) | 今回14日、外用は各20 g。今回量や剤形が不明なら該当欄を空にし、原本へ戻る |
| R03 | [`test_r04_portions_and_single_dose`](../../tests/homecare/test_pharmacy_jahis_rx_extended.py)・[`test_r02_r03_r04_server_verify_rejects_ui_cleared_unresolved_fields`](../../tests/homecare/test_pharmacy_paper_r06_r09.py) | 第4.4節の221・241・211を再表示。混在・矛盾・換算先不明なら保存せず用量欄へ |
| R04 | [`test_r07_paper_read_key_v2_distinguishes_52_62_63_64_and_normalizes_decimal`](../../tests/homecare/test_pharmacy_paper_r06_r09.py)・[`test_r05_prep_scopes_are_not_merged_and_81_does_not_expand_across_multiple_rps`](../../tests/homecare/test_pharmacy_jahis_rx_extended.py)・[`test_r04_three_refills_keep_one_prescription_and_one_order`](../../tests/homecare/test_pharmacy_paper_trace.py) | 期限、残薬指示、リフィル回数と補足の対象を区別。リフィル総使用3回でも処方と調剤作業は各1件。現地では、既定と矛盾したときに調製指示を再確認できるか確かめる |
| R05 | [`test_r01_expiry_refill_residual_split_and_82_validation`](../../tests/homecare/test_pharmacy_jahis_rx_extended.py)・[`test_r09_no_partial_acceptance_then_reread_one_copy`](../../tests/homecare/test_pharmacy_qr_field_trial.py) | 82の有無で媒体を決めない。82単独は0 / 0 / 0。処方内容のある原本へ |
| R06 | [`test_0047_active_voided_and_manual_rows_survive_upgrade`](../../tests/homecare/test_pharmacy_rx_origin_cases.py)・[`test_r01_r07_same_scan_different_52_64_keeps_both_with_selection_conflict`](../../tests/homecare/test_pharmacy_paper_r06_r09.py) | 移行した有効処方の再読は増分0。52・64だけ違う場合も既存候補に戻って選ぶ |
| R07 | [`test_r09_no_partial_acceptance_then_reread_one_copy`](../../tests/homecare/test_pharmacy_qr_field_trial.py) | 62区分2の10は版エラー。11だけを再読すると減量後の情報提供を表示。照会・残薬・服用実績の自動生成は各0件 |
| R08 | [`test_r09_correct_after_set_and_report_then_reconcile_again`](../../tests/homecare/test_pharmacy_qr_field_trial.py)・[`test_r08_generic_one_line_to_two_strengths_dispensed`](../../tests/homecare/test_pharmacy_paper_r06_r09.py) | 第4.4節の順序・件数と3層を照合。部分調剤や2規格の対応が不明なら資料を保留 |
| R09 | [`test_legacy_work_compares_each_order_to_its_own_paper_edition`](../../tests/homecare/test_pharmacy_work_instructions.py)・[`test_old_split_edit_needs_a_new_review_without_rewriting_the_sealed_history`](../../tests/homecare/test_pharmacy_paper_links.py) | 移行・受取・資料追加だけでは再監査なし。訂正・取消時は参照版を見直し、実変更があれば作業の再確認へ |
| C01 | [`test_discard_and_sign_out_drop_parts_and_reads`](../../tests/homecare/test_pharmacy_read_session.py)・[`test_one_normal_review_per_prescription_and_saved_history`](../../tests/homecare/test_pharmacy_rx_origin_cases.py) | 保存前は0 / 0 / 0。新規登録で処方・作業が各1件増える。取消後は前の薬や日付を持ち越さず次の入力へ |
| C02 | [`test_a_patient_mismatch_blocks_every_draft_and_keeps_nothing`](../../tests/homecare/test_pharmacy_read_session.py)・[`test_partial_birth_is_not_a_mismatch_or_a_match`](../../tests/homecare/test_pharmacy_jahis_rx.py) | 別患者を含めば全件停止。生年月の部分一致は未照合。本人と原本の確認に戻る |
| C03 | [`test_append_pages_encode_headers_and_read_in_reverse`](../../tests/ops/test_pharmacy_qr_print.py)・[`test_nested_qr_append_in_a_911_notebook_and_an_unrelated_paper_wait_together`](../../tests/homecare/test_pharmacy_rx_origin_cases.py) | 連接と911を別々に復元。欠落・同番号の矛盾・パリティ異常・破損時は保存0件。続紙撮影か全体取消へ |
| C04 | [`test_a_paper_receipt_code_must_agree_with_name_strength_unit_and_form`](../../tests/homecare/test_pharmacy_jahis_rx.py)・[`test_a_mapping_changed_by_someone_else_is_kept_and_does_not_stop_the_registration`](../../tests/homecare/test_pharmacy_read_register.py) | 成分・規格・単位・回数が違えば元行に戻って選び直す。用法対応の無断上書き0件 |
| C05 | [`test_concurrent_connections_register_one_copy_of_the_same_read`](../../tests/homecare/test_pharmacy_read_register.py)・[`test_a_voided_read_can_be_registered_again_but_not_restored_beside_it`](../../tests/homecare/test_pharmacy_read_register.py)・[`checkReadRows`](../../tests/views/local_chat_dom/suites/rx_read_review.js) | 競合・取消後の再登録でも有効処方は1件。復元前に既存処方を開き、行移動と削除後の対応を確認 |
| C06 | [`test_r09_correct_after_set_and_report_then_reconcile_again`](../../tests/homecare/test_pharmacy_qr_field_trial.py)・[`test_q20_all_paths_counts_matrix_and_complex_comparisons`](../../tests/homecare/test_pharmacy_q20_e2e.py) | 12月17日交付と18日調剤を区別。既存を開けば増分0。別処方と明示したときだけ新規へ |
| C07 | [`test_q20_lost_reply_staff_deactivation_setting_change_and_restart`](../../tests/homecare/test_pharmacy_q20_e2e.py)・[`test_a_change_after_the_scan_needs_a_new_scan`](../../tests/homecare/test_pharmacy_read_register.py) | 権限・設定・患者情報・用法マスターの変更後は、古い受付からの保存0件。再読前に保存済みか確認。現地でも合成資料を使い、画像・本文・保険番号・引換番号の漏出と外部送信が0件か確かめる |
| C08 | [`test_child_limits_use_fixed_errors_and_release_the_single_decoder`](../../tests/ops/test_local_chat_pharmacy_read.py)・[`test_r09_missing_head_discard_disable_and_enter_from_paper`](../../tests/homecare/test_pharmacy_qr_field_trial.py) | 12 MiB・5,000万画素・24個・64片・60明細の境界と超過を別に試す。超過時は部分保存せず枠を解放。読取停止中は手入力へ |
| C09 | [`checkScanQueueHistory`](../../tests/views/local_chat_dom/suites/rx_scan.js)・[`checkPrescriptionCode`](../../tests/views/local_chat_dom/suites/rx_read_review.js) | 保留中でも次を選べる。保存後は残りの元行から再開し、第3.3節の入力回数を確かめる |
| C10 | [`test_q20_two_connections_racing_on_same_pending_source_allow_only_one_winner`](../../tests/homecare/test_pharmacy_q20_e2e.py)・[`test_failure_at_each_stage_rolls_back_all_writes_and_keeps_reads_unconsumed`](../../tests/homecare/test_pharmacy_combined_register.py) | 2接続の同じ受付で有効処方・作業各1件。照合のみなら両方の増分0。失敗時は書込み前に戻し、再送時の監査・用法記憶・統計の増分0 |
| C11 | [`test_both_orders_preserve_every_case_without_creating_a_timed_baseline`](../../tests/homecare/test_rx_entry_comparison.py) | 第3.3節で5経路を比較。正答までの所要時間を測れなければ未測定。手入力・前回Doも選べる状態を保つ |

K17では第4.1節の全25症例を `test_three_origins` と `test_review_and_history` で再確認する。
[`test_x17_extracts_explicit_paper_records_and_never_fabricates_free_text`](../../tests/homecare/test_pharmacy_instructions_x13_x17.py)で紙の明示値と自由文を区別する。
粉砕・別包・混合の対象行、左右の部位、製剤量と原薬量、交付量と流量、持続投与とPCAは1項目ずつ変え、K06〜K13の該当試験で差が出ることを確かめる。未確認なら工程を止めて原指示に戻る。

## 5. 中止条件（1 件でも発生したら即中止）

次のいずれかが起きたら、その条件の試験を直ちに中止し、発生した段階と理由を記録する。

1. 患者（氏名・生年月日・別患者の混入）、薬品名・薬品コード、規格、数量、単位、処方元・自局の判定、調製・投与指示に誤りがあっても警告が出ない。
2. QRにあるRP・薬品行・補足や、未確認の項目を知らせる警告が欠けたまま確定できる。
3. 連打・応答喪失・再送・競合で処方、調剤作業、調剤資料のいずれかが重複する。
4. 照合・保留・参照だけで処方や調剤作業が増える。新規受付で期待件数とずれる。
5. 事務職員が関連付け・解除・取消・復元・一括関連付けを確定できる。患者を照合できなくても本人確認なしで保存できる。読み取りを停止しても新たに取り込める。
6. 許可された範囲を超えて照合できる、または外部送信を試みる。

## 6. 異常時の復帰・後始末手順

1. 試験用の事業所設定で `pharmacy.read.enabled` を `false` にする。紙と手帳で共通のため、両方の新規読み取りが止まることを確かめる。
2. 紙で止まったら、連接の待機を取り消し、既に処方が保存されていないか確認する。未保存なら原本から手入力する。保存済みならその処方を開き、訂正後は調剤作業の再確認と手帳の再照合が必要か確かめる。
3. 手帳で止まったら、新規登録を繰り返さず、既存処方と保留資料の履歴を確認する。誤った関連付けの解除・取消・復元は薬剤師が行う。停止中も履歴閲覧、通常の手入力・訂正・調剤作業を続けられることを試す。
4. 復号、構造、入力、保存、再表示のどこで差が出たかを特定する。一時DBの `pharmacy_prescriptions`、`pharmacy_dispensing_sources`、`pharmacy_dispensing_orders`、`audit_events` と照らす。画像とQR本文をログに残さない。
5. 修正後は隔離環境で両形式の回帰試験と中止した条件を再試験する。設定を戻しても古い読取結果は使わず、読み直す。両票に結果と再開の可否を記入する。一方でも未解決なら共通の読み取りを有効にしない。
6. 試験後に架空患者の印刷物を廃棄し、試験用の写真、DB、一時ファイルを削除する。

## 7. 実機試験前の自動回帰確認コマンド

変更を集約したら隔離環境で次を実行する。最初のコマンドには第4節の homecare の試験と Q20 共通試験が含まれる。稼働中の Mac では pytest を実行しない。

```sh
sh scripts/run_tests.sh tests/homecare/ tests/ops/test_local_chat_qr.py tests/ops/test_pharmacy_qr_print.py \
  tests/ops/test_local_chat_pharmacy_read.py tests/ops/test_mcs_backup_homecare.py
node tests/views/local_chat_dom_checks.js --suite=rx_scan,rx_read_matches,rx_read_review,rx_paper,rx_prep,rx_saving,dispensing
```

## 8. 集約時の記録と実端末試験への引き渡し

対象の完全なSHAと実行環境を記入し、試験ごとに対象、結果、未実施の条件と理由を残す。下表は記入前のひな型。

| 対象 | SHA・環境 | 結果と未確認範囲 | 独立レビューの指摘・対応・再検証 |
| --- | --- | --- | --- |
| 合成印刷・連接・独立正解 | | 未実行 | 未確認 |
| homecare全体・Q20・R09 | | 未実行 | 未確認 |
| 写真受付API・権限外照合・送信試行 | | 未実行 | 未確認 |
| DOM・操作回数 | | 未実行 | 未確認 |
| 実ブラウザー・第3.3節の5経路 | | 未測定 | 未確認 |
| 旧DB移行・復旧 | | 未実行 | 未確認 |
| 版の静的検査 | | 未実行 | 未確認 |
| 紙の実端末試験（R10） | | 未測定 | 未確認 |
| 手帳の実端末試験（Q21） | | 未測定 | 未確認 |

両票の条件ごとに分母、初回・再撮影込み・正しく完了した割合、中止理由と「試行可 / 見送り / 未確認」を記す。
結果を親課題の T05・T06、R10、C11・C12 に反映する。この記録で本番配備を承認したことにはならない。
