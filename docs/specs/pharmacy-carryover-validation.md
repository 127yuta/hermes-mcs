# 前回から引き継ぐ調剤方法と服用期間の照合（#1857）

[検証モジュール](../../mcs/homecare/pharmacy/pharmacy_carryover_validation.py)は今回の処方に採用した欄ごとに、参照した処方のID、版番号、行番号を確かめる。
前回の処方版が変わらなくても、確認後に中止や残薬の再計数があれば、影響する対象と理由を返す。

ここで扱うのは呼出元が渡す入力と根拠だけで、DBの読取り、日付の計算、処方の保存、服用期間の確定は行わない。
通常登録、手帳との同時登録（`dispensing_link`）、訂正、`confirm_periods_tx` への組込みは #1858 で行う。現行のAPIに送れる項目は変わらない。

## 今回採用する欄

`review(body, snapshot)` に渡す `body` では `values` と同じ階層に `carryover` を置く。次の合成例は `carryover` の内容を示す。処方IDが23の第4版を参照し、前回の2行目が今回の1行目に対応する。開始日は提案どおり、終了日は手入力とする。

```json
{
  "patient_id": 11,
  "source_key": "source:7",
  "prescription_id": 23,
  "version": 4,
  "targets": [
    {
      "target": {"scope": "line", "number": 1},
      "source": {"scope": "line", "number": 2},
      "on": "2026-12-01",
      "through": "2026-12-14",
      "fields": ["started_on", "ended_on"],
      "manual": ["ended_on"]
    }
  ]
}
```

`target` は今回、`source` は前回の対象を表す。どちらも各版の表示順で1から数える。同じ種類の対象を指定し、今回の対象を重複させない。調剤グループに含まれる薬品行はすべて前回と今回で対応している必要がある。混合では配合比が指す薬の順序も保つ。

| 対象 | `fields` に指定できる欄 |
| --- | --- |
| 薬品行 `line` | `started_on`、`ended_on`、`days`、`timings`、`one_pack`、`mixing`、`pack_exclusion`、`pack_exclusion_note`、`comment` |
| 調剤グループ `group` | `kind`、`timings`、`label`、`note` |
| 混合 `mix` | `ratio_text`、`note` |

`review` は採用した対象ごとに行の対応を `rows` に返す。`fields` のうち提案と今回の入力が一致した欄だけをその対象の `values` に残す。同じ値を手入力した欄も `manual` に挙げれば由来を外す。手修正した値は今回の処方に残る。
採用する欄がなくなった対象は除く。`carryover` を省いた場合と全欄を手で直した場合は、従来の `digest` だけを返す。`carryover: null` や空の `targets` は受け付けない。

患者既定を適用した対象には `default` で `revision` と `effective_on` を指定する。処方日までに有効になった最後の版を使い、同日なら版番号が最も大きいものを使う。
補正を使う対象には `adjustment` で `adjustment_id` と `version` を指定する。採用した欄から由来が外れたら、その欄だけに使った既定や補正も外す。

## 確認時と保存時に渡す根拠

`snapshot` は呼出元が閲覧権限を確認し、同じ時点で読み取った資料から作る。ブラウザーの申告をそのまま使わない。確認時と保存時で同じ形式を使う。

| 項目 | 呼出元が用意する内容 |
| --- | --- |
| `digest` | 既存の処方確認、または手帳との同時登録で確定したダイジェスト。登録済みの服用期間を確認するときは、確認した処方内容のダイジェスト |
| `current` | 検査済みの今回の処方。新規の処方IDと版番号は未採番。訂正案では訂正元の版番号を `current_version`、保存済みの処方ではその版番号を `version` に入れる |
| `source` | 有効な前回の処方。`prescription` の `positions=True` と `include_instruction_state=True` を使い、保存行番号と追加指示の状態を残す |
| `references` | [元行の照合結果](pharmacy-regular-history.md)と同じ形式。患者、今回の処方ID・版番号、`matches`、`unresolved` を含む。履歴から選んだ場合は、その処方版と今回の行を照合した結果を渡す |
| `residual` | [残薬と見込みの照合](pharmacy-prescription-entry.md#残薬と見込みの照合)で使う `pharmacy_residual_evidence.read` の結果。患者・前回処方ID・版を照合する |
| `has_unresolved_paper` | 原指示に未解決の点があれば `true`。解決済み、または該当しないと確認できたときだけ `false` |
| `windows` | 次節の対象別の提案と根拠 |
| `defaults` | 既定を適用した場合に患者IDを添えた既定の版番号と適用日を渡す |
| `patient_version`、`dispensing_sources` | 患者版を指定した場合はその照合先、調剤資料に由来する追加指示がある場合は権限を確認した資料の患者ID・資料ID・版・状態 |

前回と今回の両方に、統合後の処方元IDを `effective_source_id` として付ける。診療科も照合する。`matches` の `source.position` は前回の表示順で、`stored_position` はその行の保存行番号。例えば保存行番号が3、8の2行なら、表示順の2行目は保存行番号8に対応する。

訂正時の `copy_row_ids` は訂正直前の行番号を指す。複製した処方の追加指示も、作成時から各版をたどった `matches` で元行を確かめる。例えば前回の行を `[2, 1]` の順に写し、訂正時に順序を変えず `[1, 2]` を指定した場合、今回の2行目の追加指示は前回の1行目と照合する。

確認時に `body.expected_patient_version` を指定した場合は、照合した患者版を確認ダイジェストに含める。保存時に指定を省いた場合も、患者版が変わった場合も保存を止める。初めから指定していない場合は、患者版の更新だけで引継ぎを失効させない。

今回の `entry_method` は登録経路の検査結果か保存済みの記録から渡す。前回Doと履歴は `copy` とし、`copied_from` と `copy_origin.source_version` を前回の処方ID・版に合わせる。`copy_origin.kind` はそれぞれ `previous_do` と `history` を使う。
紙QRと手帳QRは `read` とし、検証済みの `read_source_kind`（`rx` または `techo`）と規格版 `read_source_version` を渡す。手入力は `manual` とする。読取原文を今回の調剤案に写さない。

出所を前回の処方として記録できないQRと手入力では、前回の追加指示の番号を `reference_only` に返す。未確認の指示に `value` は付けられない。複製では対象と出所を再照合し、前回の薬剤師の承認や適用実績の流用を拒む。
前回の追加指示を取得できなければ採用を止める。初めから指示がなかった `empty` と、取り消して空になった `cleared` も区別する。

## 対象ごとの根拠と失効

`windows` の各要素には患者ID、前回の処方ID・版、`target`、`source`、`on`、`through` を指定する。両端を含む区間ごとに、計算済みの提案を `values` に、患者既定や補正を使った欄名をそれぞれ `default_fields` と `adjustment_fields` に入れる。

補正を使った場合は、計算に使った補正の種別、ID、版を同じ要素の `adjustment` に入れる。例えば薬切れ日の補正なら `{"kind": "runout", "adjustment_id": 61, "version": 2}` とする。次回処方日の種別は `next`。確認時と保存時のどちらも、採用した欄について、要求のID・版と計算に使った補正、残薬の根拠にある有効な補正が一致することを確かめる。同じ処方で別の補正が有効でも代用できない。

呼出元は元行、調剤グループ、服用時点に該当する記録を次の8種類に分けて `events` に入れる。各記録には該当資料のIDを `id`、版番号を `version` として付ける。照会の反映先とその版番号、反映した範囲、関連の解除、訂正や取消などの内容も残す。

| キー | 照合する記録 |
| --- | --- |
| `inquiries`、`temporary`、`stops` | 照会の反映、臨時処方、中止 |
| `admissions`、`discharges` | 入院と退院 |
| `receipts`、`papers`、`periods` | 受取との関連、別紙、服用期間 |

該当する記録が0件なら空配列を渡す。項目の欠落や `null` は未取得として拒む。区間の外や別の患者・処方元・診療科の記録は除く。
残薬は候補行、使用先の処方とその版番号、再計数、使用取消、現物の対象を照合する。数量0と未入力を区別し、観察日が空欄なら日付だけで除外しない。補正を使うときは同じ交付日の処方版、補正の有効性と元の観察も照合する。

`review` の `digest` を採用時の `body.expected_digest` として渡す。`recheck(body, reviewed, latest)` は確認時の資料 `reviewed` から同じ値を再計算し、最新の資料 `latest` と比べる。差があれば対象 `target` と理由 `reasons` だけを配列で返す。例えば今回の1行目だけに中止が加われば、理由は `stops` になる。行の対応も失われた場合は `rows` も返す。
空配列のときだけ次の検査に進む。対象が不完全な場合や版、権限、確認内容が一致しない場合も保存を止める。既存の権限検査や確定の条件は別に満たす必要がある。

## 訂正と再送

`preserve_correction(before, patch)` は引継ぎ情報を送らない旧画面からメモを訂正しても、その画面で扱えない項目を保存時のまま残す。対象行、処方元、定期・臨時の区分などを変える訂正は `stale_client` で止める。`copy_row_ids` を送る場合は全行が訂正直前の同じ位置に対応する必要がある。明細が同じでも、行を手入力に戻す `null` が含まれていれば止める。

新規登録の再送は再照合の前に `check_replay(body, receipt, current, staff_id=...)` で判定する。`body` には検査済みの `actor` を含める。`receipt` は元の受付番号 `request_key`、受付時の `digest`、登録結果の `record` を含み、`current` はその処方の最新の有効版とする。

元の受付記録と処方がともにない初回は `False`、同じ番号・同じ本体かつ登録時と同じ患者・処方・版なら `True` を返す。版が進んだ場合や取消後は `version_conflict` とし、別の番号で作り直さない。受付番号の有効期限、職員と閲覧範囲の検査、保存処理は従来どおり呼出元が担う。
