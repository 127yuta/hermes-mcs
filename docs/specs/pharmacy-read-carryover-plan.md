# 処方せんQR・電子お薬手帳QR・手入力の前回調剤構成照合と未解決81/181/281保護（#1873 / #1752-1）

`mcs/homecare/pharmacy/pharmacy_read_carryover_plan.py` は、`#1752` の第 1 段として、処方せんQR・電子お薬手帳QR・手入力・前回 Do の未指示の自局調剤案に対し、確実に対応した安定した包装・包外・加工候補だけを DB・時計・外部通信なしの純粋関数で算出する。読取セッションとの照合は #1874 で追加した。

## 公開関数

- `plan_read_carryover(current, previous, *, entry_route, protected=None, line_matches=None, disabled=False, read=None)`:
  - `entry_route` は `previous_do`・`manual`・`paper_qr`・`techo_qr` のいずれか。入力オブジェクトを一切書き換えず、別構造 `proposals`（`prep_groups`・`pack_exclusions`・`processing_candidates`）、`comparisons`、`conflicts`、`holds`、`unresolved_checks`、`resolved_records`、`day_reconciliations`、`continuation` を返す。列挙値・対象番号の不正型（`bool` を含む）、範囲外入力、非文字列の `institution`/`department` は `InvalidFields` で拒否する。
  - `disabled=True` で自動案の算出だけを停止し、`previous` を参照せずに原本・手入力・未解決検査を保持する。

## 保護・非縮拡・対象外・未解決保持の規則

1. **原本・職員編集・未読・ヘッダー保護**: `protected`（`original`・`manual`・`cleared`）と前回案が衝突する場合は統一スキーマの `conflicts` に双方の出所を並記し、人・原本側を優先保持する。時点別指定は `packing` だけが有効時点を鍵にした dict を許し、`processing`/`pack_exclusion` の dict と無効時点は `InvalidFields` とする。QR 欠落や用量・用法欠損は前回値で補完・一致させず `unread_or_unknown` に保留する。手帳の `dispensed_on` を `issued_on` へ流用せず、空欄の `prescription_kind` を自動で `regular` に変換しない。定期処方内でも臨時薬（`temporary`/`bridge`）・同成分頓用（`prn`）は定期継続から除外し、前回側の除外行と定期行が混在しても定期行の照合を壊さない。
2. **厳密照合と非縮拡**: 一包化群で一部欠落（`A+B → A のみ`）、同一時点への新規薬追加（`A+B → A+B+C`）、または同包メンバー間の日数不一致（`group_days_mismatch`）がある場合は縮小・拡大・自動同包せず `comparisons` へ回し、独立した別時点群（夕など）は継続する。屋号・表記揺れを吸収した同名別規格（`same_name_different_strength`）・用量変更（`dosage_changed`）・用法変更（`usage_changed`）は自動反映しない。`DUMMY_CODE` は正式用法コードとして照合せず、用法文字列・正規化時点・剤形・回数・間隔・補足まで比較する。用量は `portions`/`single`/`standard_unit`/`conversion` を含めて比較し、0 以下や不正な量は有効用量にしない。行/RP 指定の期間限定包装指示がある前回行の包外は提案せず `onetime_or_period_limited_excluded` で保留し、前回 `prep_groups` の包装セル重複・加工群重複・包外行の包装群所属は `InvalidFields` で拒否する。粉砕・分割等は `requires_existing_approval=True, approved=False` の候補のみ残す。混合比・`#1866` 期間限定（`onetime`・`expired` 含む、および `instructions` の `group`/`line`/`rp`/`prescription` 期間限定）・注射/PCA は自動反映から除外する。`#1866` の最新判定は印なしにも適用し、`instruction_state` 欠落は指定なし、明示的な読取不能・不整合は失効として扱い、失効時は包装・包外・加工の自動案を作らない。
3. **未解決レコード保護と日数照合**: 未解決の紙 81（対象不明）・181（包外競合含む、有効かつ両方の `patient_id` が正整数で一致し、`pharmacy_regular_history.series_key` と同じ処方元系列（紐付け済みは診療科ごと）の前回のみ照合）・281（薬ごと）、手帳 281/311、分割調剤の今回量不明、`#1765` 分離後の元行対応不能は自動反映を止め、`cleared_by_carryover=False` のまま `unresolved_checks` に保持する。`source_key` を持たず医療機関表記もない処方元同士は一致とみなさず `source_unknown` で停止する。`resolved=True` でも `resolution_kind` と `resolved_by` が揃った照会確定・職員解決済み（`resolved_records`）以外は未解決扱いとする。「紙 28 日→照会で 21 日→手帳 21 日後着」（`inquiry_adjusted_days`）と「紙 28 日→交付のみ 21 日→手帳 21 日後着」（`dispense_only_shortened`）を区別し、交付結果だけで処方日数を書き換えない。

## 時点欄が空のときの照合（#1793 / #1874）

前回か今回の服用時点が空でも、用法マスタの現行版で用法コード・名称・剤形を照合し、回数と矛盾せず時点が特定できれば、開始日と包装の比較にその時点を使う。処方に記載された時点、原本、手で消した包装はそのまま残す。時刻だけの用法や独自の用法から朝・夕などを推定しない。用法コードが同じでも、用法マスタの版が違う場合は包装を引き継がない。

前回は別包だった薬が今回の同じ時点に2行あり、どちらが前回の薬か区別できない場合、両方を別包とはみなさない。たとえば、朝にAとBを一包化し、Cを別包にしていた場合、今回の朝にCが2行あればAとBの一包化も保留する。

全時点の一包化を前回から引き継ぐときは、同じ組の全薬に共通する時点だけを提案する。例えば朝夕の薬と朝の薬なら朝だけを提案し、登録時に夕まで広げた指定は受け付けない。加わった薬の時点を判定できない場合は、同じ包に入る可能性がある組の採用を保留する。

## 読取セッションとの照合（#1874）

紙・手帳の確認と登録では、その取引で `pharmacy_read_session.verify` が返した `read` を渡す。手入力は `None` とする。患者・職員・起動範囲・有効期限・版・元行の採否は既存の検査を通す。案の再利用を防ぐため、呼出側は読取 ID、`terms.read_key`、`terms.row_ids` を案の照合に含める。

読取時に保存する一時情報はレコード番号、元行、調剤の種別に限る。紙181と手帳311は元の剤に属する各行、紙・手帳281は対象薬、範囲の明確な紙81は該当する内服剤を保護する。対象不明の紙81や、件数だけが残る手帳281は処方全体の前回案を保留する。紙81のうち、本文を取り込まない「備考」と、剤形が不明の薬を含む処方への一包化・粉砕の指示も対象不明として扱う。今回の明示入力の条件は変えない。分割調剤で今回量が不明な行も保留する。手帳421を残薬量として使わない。

`verify` は採用した元行を現在位置に写し、`read["terms"]["unresolved_records"]` に入れる。画面で行や剤を並べ替えても保護対象は元行を追う。原本の明示値を含むこの一覧は自動案の除外にだけ使う。職員が入力した今回の群は既存の登録検査に従う。

前回案の採用時は、呼出側が同じ取引で候補と採用内容の一致を確かめ、`pharmacy_read_session.verify_carryover(read, groups, exclusions=())` に採用する群と包外だけを渡す。保護対象を一つでも含む群は丸ごと拒否する。紙81の対象が不明なときは、前回案で今回の明示指定を代用できない。この検査自体は処方や調剤案を書き換えない。
