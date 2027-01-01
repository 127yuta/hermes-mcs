# 残薬による非交付の明示記録（#2004）

前々回にあった薬を、残薬のため前回交付しなかった、または前回の処方から外した事実を、薬剤師の明示どおりに保存する。記録は前回の調整先処方と元の処方版・元行へ結び付く。残薬の実測、活用、手帳行の欠落、単なる行削除、自由記載からは事実を推定しない。

## 保存する事実

`pharmacy_zero_dispense_adjustments` は患者、調整IDと版、調整先処方 `prescription_id`・`prescription_version`、元処方 `source_prescription_id`・`source_prescription_version`・その版の表示位置 `source_position`、元行の照合値 `source_digest`、残薬理由 `reason`、対象範囲 `scope`、扱い `outcome`、継続予定 `role`、記録者・時刻、取消者・時刻・理由を保持する。

- `outcome` は `not_dispensed`（行はあるが交付しなかった）または `removed`（処方から外した）。
- `role` は `continue`・`temporary`・`bridge`・`not_continue`。`not_continue` は継続しないことの明示で、未確認や中止の推定ではない。
- 現在の保存APIが確定できる対象範囲は元行全体の `linked` のみ。用法や時点の一部だけを指定する入力は、薬全体へ広げず保存しない。
- 元行の位置は保存行番号ではなく、その版の表示順で先頭を1とする。`source_digest` は同じ版の監査記録にある元行そのものから、既存の処方行照合と同じ正準形で計算する。同名別規格や行番号に欠番があっても、表示位置と保存行番号を混同しない。
- 照会に基づく場合は、送信時の処方ID・版と元処方ID・版の一致を確かめる。`inquiry_id`・`inquiry_version`・反映先版 `inquiry_reflected_version`・反映範囲 `inquiry_scope` を保持する。部分反映の範囲は既存の照会反映読取りと同じ規則で元の処方行へ照合し、範囲外の行は保存しない。`pos:` は保存行番号として解釈する。

## 書込み

公開APIは `pharmacy/zero-dispense.save`・`pharmacy/zero-dispense.cancel`・読取りの `pharmacy/zero-dispense-adjustments`。保存と取消はログインした薬剤師の `clinical_confirm` 操作で、患者・職員権限と launch scope を既存の共通経路で確認する。

保存時は調整先・元処方が同じ患者で有効であり、指定版が現在版と一致し、元処方・調整先の発行順と処方元系列が一致することを確かめる。手帳だけの記録や読めない原本には結び付けない。`not_dispensed` は調整先に同じ製品と薬名の行が一つある場合、`removed` は同じ製品の行がない場合に限る。調整先に対応付けた手帳に対象薬の交付記録があれば、保存を止めて照合を求める。別の製品を交付した場合も、薬剤師が対象の処方行に対応付けた明細を照合する。元処方は改変しない。調整先に元行や0日分を新たに作らず、残薬実測・活用・調剤・受取・服用・中止も更新しない。

`prescription.create`・`prescription.update` の `zero_dispense_adjustments`、または `inquiry.resolve` の `zero_dispense_adjustments` に同じ項目を渡すと、処方保存や照会反映確定と同じ取引で保存する。不正な明示記録がある場合は処方や照会反映も残らない。照会反映では調整先・照会ID・版を取引内の確定結果から補う。新規登録でこの項目を使う場合は処方登録の `request_key` が必要。処方の訂正や照会反映と一緒に保存する場合も、日付付きの `request_key` を指定できる。同じ受付で再送すると、初回の結果に `replayed=true` を付けて返す。

独立した `zero-dispense.save`・`zero-dispense.cancel` は日付付き `request_key` を必須とする。同じ受付の再送は再実行せず最初の応答に `replayed=true` を付けて返し、新規保存の `replayed=false` と区別する。同じ調整先・元処方版・表示位置に有効な記録があれば、照会の有無や入口が違っても二件目を作らない。

取消は期待版一致時だけ行い、行と保存時の根拠を残して版を進める。取消後の訂正は新しい明示記録として保存し、取消済み履歴は消さない。取消や訂正で実測値・使用量・受取・服用を自動で戻さない。

## 読取りと後続判定

`zero-dispense-adjustments` は患者の保存済み履歴を取消済みも含めて返す。`id` で1件、`prescription` で調整先・元処方・関連照会のいずれかに結び付く記録を読める。既存データの移行では推定で補わず、表は空のまま開始する。バックアップ対象であり、患者別・元行別の参照索引を持つ。`valid` は取消の有無と、現在の処方・照会の版および反映範囲との一致を示す。今回の確認候補は[登録済みの処方を照合するAPI（#1856）](pharmacy-zero-dispense-followups.md)で判定する。

`evaluation_input` は保存行を #1855 の純粋判定へ渡す形に変換する。`continue`・`temporary`・`bridge` は従来どおり継続予定の判定材料。`not_continue` は同じ元行の以前の候補を閉じる。取り消した調整は候補から除き、取消後に古い確認が復活しないよう、取消版を照合に使う。照会や処方が後から訂正された場合は旧版を有効とみなさず、版照合で保留する。
