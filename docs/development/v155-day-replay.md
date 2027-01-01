# v1.5.5 受付から翌訂正までの再生手順（#2040）

夕方の完成状態から開始せず、受付直前→午前訪問→昼の割込み→午後再訪→帰局・2宛先→翌始業→
翌11時訂正の順に、業務の時計と受信済み資料を進める通し再生の手順。本番から隔離した
テスト専用で、合成データだけを使う。

## 仕様と検査コマンド

- 再生仕様: `evaluation/v155_day_replay_spec.json`（症例版・段階の固定順・各段階の事業所時計と期待件数）
- 仕様の健全性検査:

  ```bash
  python3 scripts/development/replay_v155_day.py --check evaluation/v155_day_replay_spec.json
  ```

- 試行の記録との突合:

  ```bash
  python3 scripts/development/replay_v155_day.py --record <記録JSON> --spec evaluation/v155_day_replay_spec.json
  ```

- 純粋部分の回帰: `scripts/run_tests.sh tests/homecare/test_v155_day_replay.py`

## 記録の一組

1回の試行は 比較元SHA・候補SHA・症例版・業務日・試行ID・役割 を一組で記録する
（`replay_v155_day.trial_record` が検査する）。旧版にない操作は未対応と記す。
役割は `desk_clerk` `auditor` `phone_visit` `returning_pc` `next_morning_other` の既存の分類。

## 段階の要件

- 段階は固定順で、事業所の時計は前進だけを許す。日付フィルターの変更だけで翌朝へ進めない
  （翌始業・翌11時は翌暦日を要求する）。
- 原本の発行日・交付・残薬・確定・提供時点は別に保持する。
- 試行開始時に独立DBを用意し、途中の職員・端末交代では同じサーバー側の記録を使う。
- 期待結果を観測から作らない。観測のない段階は未完遂で、完了に数えない。

## 未実施の範囲（2027-01-01 時点）

- 実画面（PC受付・iPhone訪問・帰局PC）を通した再生の自動化は未実装。
  実機接続条件・匿名データの初期化と廃棄の手順化・外部配信と印刷先の隔離配線は未実施。
- 初回/再訪・同院/別院・残薬補正・非交付・権限外の症例データの整備は基準症例
  （tests/fixtures/v155_baseline_cases.json）の範囲に留まる。
