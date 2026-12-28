# 薬局QR 実機試験手順書（Q21 電子お薬手帳・R10 参照用）

本手順書は、電子お薬手帳 QR（JAHIS 24-104）の読み取り・保留・既存処方照合・新規受付を、自局の実際の帳票レイアウトと実端末（iPhone・Mac・該当タブレット）で試行可否判定するための手順・記録様式・中止条件・復帰手順を定める（Issue #1620 / Q21、および後続 R10 の共通基準）。

## 1. 絶対前提と安全境界

- **完全合成データのみを使用する。** 実患者の氏名・生年月日・処方・調剤記録・実帳票の匿名化データは一切使用しない。
- **隔離環境のみで実施する。** 稼働中の本番台帳（`~/.mcs/data/`）、本番設定、実 MCS・Slack・Discord・LINE WORKS へ接続しない。
- **人工見本と実帳票出力を混同しない。** `scripts/development/check_pharmacy_qr.py` の合成紙と、導入先レセコンから架空患者で印刷した帳票は別集計とする。導入先レセコンで架空患者を印刷できない場合は「未測定」と記録し、人工見本を実帳票の代替合格にしない。
- **紙処方箋に手帳の成績を流用しない。** 本手順書で得る成績は電子お薬手帳 QR 固有であり、紙処方箋の判定は R10 で別途実施する。
- **画像・QR 本文・個人情報・実機ログをリポジトリや Issue に掲載しない。** 成果物は手順・合成正解・匿名集計表・採否判定のみとする。
- **自動回帰と実機判定を区別する。** 実機前の自動回帰確認（`sh scripts/run_tests.sh tests/homecare/test_pharmacy_techo.py tests/ops/test_local_chat_qr.py` や DOM 試験）の合格は、実機試験の合格に含めない。

## 2. 事前決定チェックリスト（実施前に必ず確定する）

実施前に以下を記録し、所有者の承認範囲（環境・対象・期間）を確認する。

| 項目 | 記録欄（実施時に記入） |
| --- | --- |
| 対象 Git SHA | （例：`ef9f54904` 等の完全なコミット SHA） |
| 実行先・隔離 DB パス | （例：検証専用の一時ディレクトリ配下の隔離 DB） |
| 導入先 Mac 機種・macOS・復号経路 | （Vision / 併用復号器の有無・バージョン） |
| 撮影端末（iPhone 機種・iOS・Safari / Chrome・タブレット） | （機種・OS・ブラウザー別に分けて記録） |
| 印刷環境（印刷機・倍率・用紙サイズ・印字濃度） | （A4 / 縮小印刷の有無・実測倍率） |
| QR 実寸・セル幅（mm） | （定規またはマイクロスコープでの実測値） |
| 手帳 QR 仕様（版・出力区分・コード種別・患者欄有無） | （例：JAHISTC08 / 区分1 / 漢字・8bit 混在） |
| 手帳同一形式ファイル出力可否（`#632` 判断材料） | （可 / 不可 / 未確認。※ファイル取込は実施しない） |
| 合成印刷物・一時 DB の廃棄方法 | （シュレッダー廃棄・一時ディレクトリ削除・責任者） |

## 3. 30 試行層別記録様式（通常印刷条件）

通常印刷の主要条件を事前に層別し、**各条件 30 試行**を初期目安とする。機種・ブラウザー・版をまたいで合算しない。30 試行未満の条件は分母と「未達（安全性保証なし）」を明記する。

### 3.1 層別条件マトリクス

- 配置：A4 1 個 / 3 個 / 6 個 / 近接配置
- 分割方式：単独 / 構造的連接 / 911 レコード分割 / 連接＋911 併用
- 文字種別：漢字モード / 8 ビットモード / 混在
- 患者情報：患者レコードあり（照合一致） / 患者情報省略（未照合・原本本人確認）

| 条件 ID | 端末・ブラウザー | 印刷元（レセコン架空 / 合成紙） | 配置・分割・文字種・患者欄 | 開始数 `N` | 初回全件一致 (`n/N`) | 1回再撮影込み一致 (`n/N`) | 意図的な続紙撮影回数 | 失敗後再撮影回数 | 最終明細一致・正保存 (`n/N`) | 無警告誤り・脱落・二重登録 | 判定（試行可 / 見送り / 未確認） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T-01 | iPhone Safari | レセコン架空 | A4・1個・単独・漢字・患者あり | 30 | /30 | /30 | | | /30 | 0件必須 | |
| T-02 | iPhone Safari | レセコン架空 | A4・3個・911分割・混在・患者あり | 30 | /30 | /30 | | | /30 | 0件必須 | |
| T-03 | iPhone Safari | レセコン架空 | A4・6個・連接+911・混在・患者あり | 30 | /30 | /30 | | | /30 | 0件必須 | |
| T-04 | iPhone Chrome | レセコン架空 | A4・3個・近接・患者省略 | 30 | /30 | /30 | | | /30 | 0件必須 | |
| T-05 | Mac / タブレット | 合成紙 | 対照条件（機種・版別） | 30 | /30 | /30 | | | /30 | 0件必須 | |

**仮目標（試行導入判定の目安）**
- 主要な通常条件ごとに **初回 27/30 以上**、**1 回再撮影込み 29/30 以上**。
- 意図的な続紙撮影と、読み取り失敗後の撮り直しは必ず別列で集計する。
- 手帳の同日交付日指定は **1 操作以内**、既存処方照合の必須再入力と追加承認は **0 回** を確認する。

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
| カメラ拒否（NotAllowedError） | | 権限再要求ループせず写真選択・手入力へ誘導 | 0件 | 写真選択／手入力可 | |

### 3.3 操作負担比較表（順序入れ替え計測・U12 比較票準拠）

同じ実施者・同程度の合成処方で **手入力 / 前回 Do / 手帳新規 / 既存処方照合** の順を入れ替えて実施し、端末（iPhone Safari / Chrome、Mac、タブレット）を区別して記録する。狭幅で手入力未対応の条件では従来の広い端末案内へ戻る挙動を確認する。

| 順序パターン | 経路 | 端末 | 正答数 | 訂正回数 | 操作数（押下・入力） | 所要時間（秒） | 待ち時間（秒） | 中断・復帰 | 備考 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 手入力 | | | | | | | | |
| B | 前回 Do | | | | | | | | |
| C | 手帳新規（一括関連付け含む） | | | | | | | | |
| D | 既存処方照合・保留 | | | | | | | | |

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

## 5. 中止条件（1 件でも発生したら即中止）

以下のいずれかが **1 件でも** 発生した場合は、その時点で該当条件の実機試験を即座に中止し、不合格・中止理由を記録する。全試行の件数と誤りの有無は別判定とし、成功率が高くても誤りが 1 件あれば合格としない。

1. **無警告誤り**：患者（氏名・生年月日・別患者混入）、薬品名・薬品コード、規格、数量、単位、所属（処方元・自局判定）、調製・投与指示のいずれかに無警告の誤りがある。
2. **明細脱落**：QR に含まれる RP・薬品行・補足・未確認警告が欠落したまま確定できる。
3. **二重登録**：連打・応答喪失・再送・競合により処方または調剤作業または調剤資料が重複作成される。
4. **件数不整合**：照合・保留・参照だけで処方や調剤作業が増える、または新規受付で期待件数とずれる。
5. **安全ゲート突破**：事務職員による臨床確定（関連付け・解除・取消・復元・一括関連付け）、患者未照合のままの無確認保存、読取停止中の新規取込が通る。

## 6. 異常時の復帰・後始末手順

1. **読取機能の停止**：事業所設定の `pharmacy.read.enabled` を `false` に切り替え、新規読み取りを停止する。
2. **継続性の確認**：読取停止後も、保存済み調剤資料の履歴閲覧・誤関連解除・取消・復元、および通常の手入力・処方訂正・調剤作業が問題なく継続できることを確認する。
3. **合成台帳の調査**：隔離した一時 DB の該当範囲（`pharmacy_prescriptions`, `pharmacy_dispensing_sources`, `pharmacy_dispensing_orders`, `audit_events`）を確認し、原因を特定する。実データや画像はログに残さない。
4. **是正と再試験**：原因箇所をコード修正・自動テスト追加後に、不合格となった条件を再試験し、採否表を更新する。未解決のまま試行導入へ進めない。
5. **合成出力の廃棄**：試験終了後、印刷した架空患者帳票・合成 QR シートを廃棄し、隔離環境の一時 DB・一時ファイルを削除する。

## 7. 実機試験前の自動回帰確認コマンド

隔離環境での事前確認（実機の合否判定には含めない）：

```sh
sh scripts/run_tests.sh tests/homecare/test_pharmacy_techo.py tests/ops/test_local_chat_qr.py
sh scripts/run_tests.sh tests/homecare/test_pharmacy_combined_register.py tests/homecare/test_pharmacy_q20_e2e.py
sh scripts/run_tests.sh tests/homecare/test_pharmacy_rx_complex_cases.py tests/homecare/test_pharmacy_instructions.py \
  tests/homecare/test_pharmacy_instructions_complex.py tests/homecare/test_pharmacy_instructions_x13_x17.py \
  tests/homecare/test_pharmacy_x16_acceptance.py tests/homecare/test_pharmacy_mixture_quantities.py \
  tests/homecare/test_pharmacy_read_register.py tests/homecare/test_pharmacy_create_once.py \
  tests/homecare/test_pharmacy_workday.py tests/homecare/test_pharmacy_migration_acceptance.py \
  tests/ops/test_mcs_backup_homecare.py
node tests/views/local_chat_dom_checks.js --suite=rx_scan,rx_read_matches,rx_read_review,rx_prep,rx_saving,dispensing
```

## 8. 完了時の記録と R10 への引き渡し

- 環境・対象 SHA・条件別分母・初回／再撮影込み／最終一致率・未試験条件・中止理由を匿名集計として記録する。
- 条件別に **試行可 / 見送り / 未確認** と根拠を明記し、親 Issue の T05/T06、C11/C12 へ反映する。
- 合否記録と配備承認は必ず別管理とし、本手順書の完了記録のみで本番配備を行わない。
