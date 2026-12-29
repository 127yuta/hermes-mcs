# 次回定期の見通し4区分と持ち越し禁止境界（#1870 / 59-1）

今回の未保存案と有効履歴から、次回定期の見通し4区分と独立軸を純粋読取で算出する[判定モジュール](../../mcs/homecare/pharmacy/pharmacy_next_regular_outlook.py)。DB・外部通信・現在時刻を使わず、入力を変更せず、未来日付を1件も生成しない。画面・API・保存処理への接続は後続作業で扱う。

## 4区分と独立軸
- 区分は次の4種に限る：`candidate_if_same_composition`（同構成なら次回候補）、`ends_this_time`（今回限り終了・次回追加なし）、`needs_recheck_next`（次回要再確認）、`insufficient_basis`（根拠不足）。
- 各行に独立した4軸を根拠付きで返す：`packaging`（包装）、`period_basis`（期間根拠）、`onetime_adjustment`（今回限り調整）、`approval_and_actuals`（承認・実績・照会結果・減数の複製禁止）。
- `disabled=True` または `recovery=True` の復旧停止フラグが立っていれば、`status="disabled"` を返して算出と復元案を止める。未登録の独自エラーコード文字列を `ValueError` で送出しない。

## 今回限り包装と通常変更の対比
- [pharmacy_onetime_packaging](pharmacy-onetime-packaging.md) に従い、「通常→夕だけ今回別包→次回同構成」は `packaging.action="restore"`、印のない通常変更別包は `packaging.action="carry"`（旧指示へ復帰しない）として対で判定する。
- 連続2回の今回限り指定、患者既定の後着（`latest_defaults_revision` / `defaults_revision` イベント）、通常版の旧版取消・版更新、同名異規格、同包薬からの一薬離脱、明示原本指定、安全除外（包外・混合・薬剤師確認・粉砕制限）、変更済み同包薬では復元案を出さず `unset` とする。

## 混在例と持ち越し禁止境界
- 残薬充当（例：A 残薬7日充当）は包装だけ残せる場合でも `scope="packaging_only"` に留め、数量・日数・減数を持ち越さない。
- 通常変更（例：B 夕変更）は現行指示を維持し旧指示へ戻さない。臨時追加（例：C）は `ends_this_time` とし次回新規追加0。
- 期間未確定（例：D）は[開始日と期間確定の検査](pharmacy-period-confirmation-guard.md)で開始日候補と確定欄チェックを照合し、`needs_recheck_next` かつ開始日生成0とする。
- 前回非交付で今回行なし（例：F）は[前回非交付の確認候補](pharmacy-zero-dispense-followups.md)で照合し、`confirmation_only=True`・`next_addition_allowed=False` の確認限定として返す（次回新規追加0）。
- 粉砕可否および麻薬持続皮下注の濃度・速度・機器・レスキュー判断は持ち越し禁止（`needs_recheck_next`）。承認・実績・照会結果・減数は複製しない（`duplicated=False`）。
- 後からの中止・転院・規格変更は最新照合（`latest_events` と最新版履歴）を優先し、中止・転院は `ends_this_time`、規格変更は `needs_recheck_next` とし同包の誤復元を防ぐ。
