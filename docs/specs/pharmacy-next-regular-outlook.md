# 次回定期の見通し4区分と持ち越し禁止境界（#1870 / 59-1）

[判定モジュール](../../mcs/homecare/pharmacy/pharmacy_next_regular_outlook.py)は今回の案と有効履歴から次回定期の見通しを試算する。DB・外部通信・現在時刻を使わず、入力を変更せず、未来日付を生成しない。時点別の表示内容は[表示用の処理](../../mcs/homecare/pharmacy/pharmacy_next_regular_disclosure.py)で組み立てる。試算では今回の包装を変更せず、次回の処方も登録しない。

## 4区分と独立軸
- 区分は次の4種に限る：`candidate_if_same_composition`（同構成なら次回候補）、`ends_this_time`（今回限り終了・次回追加なし）、`needs_recheck_next`（次回要再確認）、`insufficient_basis`（根拠不足）。
- 各行に独立した4軸を根拠付きで返す：`packaging`（包装）、`period_basis`（期間根拠）、`onetime_adjustment`（今回限り調整）、`approval_and_actuals`（承認・実績・照会結果・減数の複製禁止）。
- `disabled=True` または `recovery=True` の復旧停止フラグが立っていれば、`status="disabled"` を返して算出と復元案を止める。`history=None` 等の不正履歴は `status="failed"` とし、未登録の独自エラーコード文字列を `ValueError` で送出しない。

## 入力契約と今回限り包装・通常変更の対比
- `medication_changes` は [pharmacy_medication_changes](pharmacy-medication-changes.md) の正規形式（`role="temporary"`/`"bridge"`、`position` なしで `previous={"position": n}` を指す `relation="stop"`/`"hold"`、切替元を指す `relation="switch"`）を直接照合する。併用する簡易キー（行の `role`/`temporary`/`stopped`、保存済み確定実績 `confirmed_period_saved`）も同じ境界で扱う。
- [pharmacy_onetime_packaging](pharmacy-onetime-packaging.md) に従い、「通常→夕だけ今回別包→次回同構成」は `packaging.action="restore"`、印のない通常変更別包は `packaging.action="carry"`（旧指示へ復帰しない）として対で判定する。
- 連続2回の今回限り指定、患者既定の後着（`latest_defaults_revision` と `defaults_revision` イベントの `revision`/`defaults_revision` の最大値）、通常版の取消（`voided_at`/`voided`/`void_kind="wrong_patient"`。渡した `normal` 自身と最新版の両方を見る）・中止（`stopped=True`）・版更新、同名異規格、同包薬からの一薬離脱、明示原本指定、安全除外、変更済み同包薬では復元案を出さず `unset`（または `failed`）とする。今回処方自身の版更新・中止で `unset` にするのは今回限りの印がある案に限り、印のない案は `carry` のままとする（中止した行は `ends_this_time`、今回処方の取消は `failed`）。
- 印のない案では、履歴に今回処方の新しい版があっても、区分と包装は渡された案の内容で決める。新しい版から反映するのは中止（`ends_this_time`）と取消（`failed`）だけで、薬や用法の差は照合しない。呼び出し側は最新版を案として渡す。
- 閲覧権限のない `normal`（`authorized=False`）は、通常版がないものとして扱い、復元しない。
- `medication_changes` に dict でない要素や読めない `previous` があれば `status="failed"`・`reason="invalid_medication_changes"` とする。

## 転院（#1871・#1784）

薬剤師が転院を示した薬の行だけを `needs_recheck_next` にし、理由 `care_transfer` と発効日 `transfer_on`、出典 `transfer_evidence: "pharmacist"` を付ける。表示用の処理は、発効日と出典を詳細（`details`）にだけ出す。職員の番号は返さない。中止・終了・減薬にはせず、薬名と包装、ほかの薬、同包の薬は変えない。前回非交付の振替とは関係がない。

- 今回の指定は `medication_changes` の `{"relation": "care_transfer", "position": 今回の行番号, "starts_on": "YYYY-MM-DD", "timings": [], "confirmation": "confirmed", "evidence": "pharmacist"}` とする。`role`・`previous`・`ends_on`・服用時点の限定は持たない。行番号は1から数え、今回の行を指さない指定はどの薬にも反映しない。保存済みの処方に追加するときはその処方を訂正し、取り消すときは変更の撤回を使う。保存と職員の権限の確認は、この試算の範囲外である。
- 過去の根拠による転院は、呼び出し側が検証した行の `care_transfer_on`（`YYYY-MM-DD`）で受け取る。同じ行に今回の指定があれば今回の指定だけで判断する。
- 手入力で前回の服用日を採用したときは、登録前にも採用元の転院を照合する。日付の採用を検証できた行のうち、前回と今回の両方で薬と用法・用量を一つに特定できる行に限る。同じ日付を手で入力しても、日付の一致だけで転院を引き継がない。
- `next_issued_on`（次回の処方日）を渡し、それが発効日より前なら適用しない。渡さないときは発効日を示して要確認にする。日付の形式が違えば `status="failed"`・`reason="invalid_next_issued_on"` とする。
- 条件のそろわない `care_transfer`（未確定、根拠が薬剤師でない、日付がない、余分な項目があるなど）、同じ行への複数の指定、読めない `care_transfer_on` は転院とみなさない。発効日を出さず、その行にだけ `medication_change_recheck` を付ける。どの場合も、ほかの薬と包装の判定は変えない。
- 同じ行に明示の中止があれば中止を優先し、`care_transfer` と `transfer_on` は出さない。
- 旧い `transfer`（`latest_events` の `kind` と `medication_changes` の `relation`）は転院の根拠にせず、区分も包装も変えない。閲覧権限のないイベントがあって全体を確認できない場合の扱いは、これとは別に下の節のとおりとする。

## 本人や家族の希望で今回だけ包外にした場合（#1753・#1867）

試算には保存済みの印（`onetime`）を使う。印がない未保存案では、包外にした薬の行番号を `onetime_exclusion_positions`、一包化・別包の群番号を `onetime_group_nos` に渡す。両方を指定してもよい。行番号は今回の表示順に1から数える。

- 例えば、普段は同包の2行目を「本人や家族の希望」で全時点とも包外にし、`onetime_exclusion_positions: [2]` を渡す。次回も同じ構成と仮定し、[前回Doと共通の判定](pharmacy-onetime-packaging.md)で通常の組に戻せる場合、`summary.packaging_plan` に `action: "restore"`、`prep_groups`、`one_pack`、`clear_exclusion_positions: [2]` が入る。解除対象は次回の明細に残る希望による行の包外（`preference`、`source=line`）だけである。
- 追加指示による包外（`source=instruction`）は試算でも解除しない。通常の組に戻す薬の同じ時点にこの指示が残る場合は、包装を未設定にする。解除できる行番号（`clear_exclusion_positions`）には、本人や家族の希望で行ごとに外した薬だけを含める。
- 印を付けた薬に加え、包外を戻すと同包になる薬も照合する。原本の指定、薬剤師の確認、遮光・吸湿などの包外と競合する場合や、有効な履歴で対象薬が中止・休薬・切替元と分かる場合は通常案を出さない。試算が参照できるのは渡された明細・履歴・指示などに限られる。

包装案が `restore` でも服用の継続は決まらない。例えば期間が未確認なら、包装を戻せる行でも区分は「次回要再確認」になる。印を外した通常変更では以前の組へ戻さない。全体の包装案が `carry` でも、包外が残る行では包装が `unset`、今回で終了する行では `none` になる。

## 混在例と持ち越し禁止境界
- 残薬充当（例：A 残薬7日充当）は包装だけ残せる場合でも `scope="packaging_only"` に留め、数量・日数・減数を持ち越さない。通常変更（例：B 夕変更）は現行指示を維持し、臨時追加（例：C）は `ends_this_time` とし次回新規追加0。
- 期間根拠（例：D）は[開始日と期間確定の検査](pharmacy-period-confirmation-guard.md)で照合する。`period_checked=True` は未保存の `confirm_checked` 扱いに留め、`period_origins` 欠落は `origin="unknown_draft"`・`status="unknown"` の不明扱いとし、`confirmed_period_saved=True` の保存済み確定実績がある場合のみ `confirmed=True`・`status="confirmed"` とする（開始日生成0）。
- 前回非交付で今回行なし（例：F）は[前回非交付の確認候補](pharmacy-zero-dispense-followups.md)で照合し、`confirmation_only=True`・`next_addition_allowed=False` の確認限定として返す（次回新規追加0）。`zero_dispense_inputs` の各一覧は取得失敗と0件を区別し、取得できないときは `None` を渡す。既存の処方を訂正中のときは、入力に残ったDBの同じ処方IDの旧版ではなく正規化済みの編集案を今回の評価対象に使う。編集案より新しい保存版や矛盾した同版が入力に見える場合は `failed` とし、古い編集案で安全側の0件へ置き換えない。
- 粉砕可否および麻薬持続皮下注の濃度・速度・機器・レスキュー判断は持ち越し禁止（`needs_recheck_next`）。承認・実績・照会結果・減数は複製しない（`duplicated=False`）。
- 別の処方IDを指す中止・保留（`previous`）とイベントは、同じ薬（コードか薬名の一致）の今回行を `needs_recheck_next` にする。行番号（`position`・`source_position`）だけなら `history`・`normal`・`previous` から薬を引き、引けなければ全行を `needs_recheck_next` にする。`source_position` は `source_prescription_id` と対で読む。`position` は今回処方の行番号なので、`position` を持ち `prescription_id` のないイベントは `source_prescription_id` を別処方の指定にしない。一致する今回行がなければ影響させない。
- `scope="patient"` の中止は、処方IDが違っても全行に適用する。空白だけのコードや薬名は指定なしとする。転院の扱いは[転院の節](#転院18711784)による。
- 閲覧権限のない患者全体の中止・転院（対象を指定しない転院を含む）と、`prescription_id` のない取消（`kind="void"`）は、全行を `needs_recheck_next` にする。権限のないイベントの内容は出力に含めない。
- 後からの中止・規格変更は最新照合（`latest_events` と最新版履歴）を優先し、患者全体中止は `ends_this_time`、対象未指定・`code_system` 欠落・範囲外 `position` の中止イベントは安全側の `needs_recheck_next`（包装 `unset`）へ倒す。
- 登録確認用の試算では、訂正前と写し元の処方を調べる。訂正する薬について別の処方が「変更後の総量」を指定している場合は、処方日と服用時点にその指定が及ぶかを確かめる。要確認の薬がある場合も、対象外と分かる薬はそのままにする。印のない案で、中止・休薬・切替が確定した薬が今回の案から外れていても、次の条件をすべて満たす別の薬は、その変更だけでは保留しない。
  - 旧処方と今回の案の双方で、製品も薬名も重複しない。薬名は全角・半角、英字の大小、空白の違いを除いて比べる。
  - 用法・用量・服用時点を含む行キーが一致し、旧処方の対応する行が変更の対象外と分かる。
  - 参照先の版と行を確認できる。期間を限った置換や未確認の変更には、この扱いを適用しない。
- 同包薬が外れ、印のある薬を通常の包装に戻せない場合は、同包薬の変更と復元を保留した理由を両方返す。
