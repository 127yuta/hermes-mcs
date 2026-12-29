# 紙QR・手帳QR・手入力の前回調剤構成照合と未解決81/181/281保護（#1873 / #1752-1）

`mcs/homecare/pharmacy/pharmacy_read_carryover_plan.py` は、`#1752` の第 1 段として、紙 QR・手帳 QR・手入力・前回 Do の未指示の自局調剤案に対し、確実に対応した安定した包装・包外・加工候補だけを DB・時計・外部通信なしの純粋関数で算出する。読取セッションや画面・DB 取引内再検証との接続は後続（`#1874`）が担う。

## 公開関数

- `plan_read_carryover(current, previous, *, entry_route, protected=None, line_matches=None, disabled=False)`:
  - `entry_route` は `previous_do`・`manual`・`paper_qr`・`techo_qr` のいずれか。入力オブジェクトを一切書き換えず、別構造 `proposals`（`prep_groups`・`pack_exclusions`・`processing_candidates`）、`comparisons`、`conflicts`、`holds`、`unresolved_checks`、`resolved_records`、`day_reconciliations`、`continuation` を返す。
  - `disabled=True` で自動案の算出だけを停止し、原本・手入力・未解決検査を保持する。

## 保護・非縮拡・対象外・未解決保持の規則

1. **原本・職員編集・未読・ヘッダー保護**: `protected`（`original`・`manual`・`cleared`、包装は時点別指定可）と前回案が衝突する場合は `conflicts` に双方の出所を並記し、人・原本側を優先保持する。QR 欠落は前回値で補完せず `unread_or_unknown` に保留する。手帳の `dispensed_on` を `issued_on` へ流用せず、空欄の `prescription_kind` を自動で `regular` に変換しない。定期処方内でも臨時薬（`temporary`/`bridge`）・同成分頓用（`prn`）は定期継続から除外する。
2. **厳密照合と非縮拡**: 一包化群で一部欠落（`A+B → A のみ`）や同一時点への新規薬追加（`A+B → A+B+C`）がある場合は勝手に縮小も拡大もせず `comparisons` へ回し、独立した別時点群（夕など）は継続する。同名別規格（`same_name_different_strength`）・用量変更（`dosage_changed`）・用法変更（`usage_changed`）は自動反映しない。粉砕・分割等は `requires_existing_approval=True, approved=False` の候補のみ残す。混合比・`#1866` 期間限定（`onetime`）・注射/PCA は自動反映から除外する。
3. **未解決レコード保護と日数照合**: 未解決の紙 81（対象不明）・181（包外競合含む）・281（薬ごと）、手帳 281/311、分割調剤の今回量不明、`#1765` 分離後の元行対応不能は自動反映を止め、`cleared_by_carryover=False` のまま `unresolved_checks` に保持する。照会確定済みの訂正レコード（`resolved_records`）と混同しない。「紙 28 日→照会で 21 日→手帳 21 日後着」（`inquiry_adjusted_days`）と「紙 28 日→交付のみ 21 日→手帳 21 日後着」（`dispense_only_shortened`）を区別し、交付結果だけで処方日数を書き換えない。
