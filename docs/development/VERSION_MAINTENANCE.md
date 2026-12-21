# 版の開始前の整備

所有者の指示（2026-12-20）: **各版の実装を始める前に、コードのリファクタリング・デッドコードの削除・不要なテストの削除を必ず行う。**
この文書はその標準の手順です。版ごとの整備の issue はこの手順を参照して進め、手順に不足が見つかったらこの文書を直します。
手順と削除の判定の決まりは #1197 で確定しました。

## 基準の数字を取る

整備の前後で比べる数字は、次の1コマンドで取ります。

```bash
python3 scripts/development/maintenance_baseline.py            # 全部（ruff・gates・mine_gates は1分ほどかかる）
python3 scripts/development/maintenance_baseline.py --without-checks   # 数字だけ早く見る
python3 scripts/development/maintenance_baseline.py --json             # issue に貼る機械可読の形
```

出るもの:

- 未使用の候補の数（本番から参照なし／テストからだけ参照。`scripts/development/find_unused_code.py` の候補）
- テストの本数（`test_` で始まる関数・メソッドの静的な数え上げ。パラメータ化は1件と数える）・ファイル数・skip/skipif/xfail の印の数
- テストの所要時間の合計と上位20本（`ci/pytest_durations.linux.json` の記録値。計測し直しではない）
- 行数の大きいファイルの上位20（分割の判断の材料であり、行数だけで分割しない）
- ruff・`ci/gates.py`・`ci/mine_gates.py --check` の結果

このコマンドは原本DB・実データ・ネットワークに触れません。pytest は実行せず、テストの数は構文木からの静的な数え上げ、所要時間は記録済みの値です。
ruff は PATH になければ uv の offline モードを試し、使えなければネットワークに出ずに not-run と報告します。

## 標準の手順

### 0. 始める前

- 整備は**機能を足さない**。利用者に見える挙動を変えない。挙動が変わる直しが見つかったら、整備から外して別の issue にする。
- 整備は `group/prep-<版>` の1グループにし、1週間以内に main へ入れる。領域ごとに PR を分け、同じファイルを並行で触らない。
- 基準の数字を取り、issue に貼る。

### 1. 挙動を固定する

- その版で触る予定のモジュールについて、いまの挙動を固定する検査（同じ入力で新旧を比べる検査）が足りているかを先に確かめ、足りなければ整備の最初に足す。検査が無いところは整理しない。
- 準備のリファクタリングは「これから入れる変更を入れやすくする」ためのものに限る（Kent Beck の「まず変更を容易にし、それから容易な変更をする」。[Martin Fowler の解説](https://www.martinfowler.com/articles/preparatory-refactoring-example.html)）。その版で触らない場所の整理は行わない。

### 2. 準備のリファクタリング

- 対象は、その版の実行計画（#926 の表）にある「基盤」の issue と、同じファイルを多くの issue が触る場所。
- 挙動を変えない PR と、機能を足す PR を分ける。
- 重複した分岐と経路は、既存の共通経路へ寄せる（`AGENTS.md`「処理経路の整理」）。
- `ledger.py`・`mcs_adapter.py`・`semantic_drain.py` を行数だけで分割しない（`AGENTS.md`）。
- flat import と `ci/gates.py` の repo_layout・docstring_summary を守る。

### 3. デッドコードの削除

- `find_unused_code.py` の候補を、(a) 本番からもテストからも参照なし、(b) テストからだけ参照、(c) 動的に参照される（名前の文字列・登録の dict・plist・CLI の入口・flat import）、に分ける。静的な解析は動的な参照を見落とし、暗黙に呼ばれるものを未使用と出すことがある（[Vulture の説明](https://github.com/jendrikseipp/vulture)も同じ限界を挙げている）ので、(c) の確認を必ず人の目で行う。
- **意味解析の候補指紋に注意する。** `mcs/semantic/semantic_candidate.py` は対象モジュールの大文字の定数をすべて指紋に入れる（#899）。未使用の定数を消すだけで指紋が動き、canonical の環境の承認が無効になる。対象モジュールの定数は、#899 の対応が入るまで消さないか、指紋が変わることを変更記録に書いて所有者に確かめる。
- 公開の契約（文書化した CLI・JSON・設定のキー・通知の操作）に当たるものは、消す前に非推奨として案内する（[RELEASE_NOTES.md](RELEASE_NOTES.md)「バージョン番号の方針」）。
- migration は消さない・まとめない（一方通行で、旧版からの更新経路が読む）。
- 消したら道具をもう一度回す。消したことで新しく未使用になるものが出る。
- 実行時のパスを変える削除には `changes/<識別子>.json` が要る（`changed` とし、動作が変わらないことを書く。`changes/README.md`）。

### 4. 不要なテストの削除

消してよいのは次だけ。消す PR に、テストごとに理由を1行書く。

- 消したコードだけを試していたテスト。
- 同じ入力・同じ確認の完全な重複（片方を残す）。
- 恒久的に `skip` されていて、戻す予定の無いテスト。
- 仕様から外れた挙動を固定していて、その仕様の変更が記録（issue・変更記録）にあるテスト。

消してはいけないもの。

- `ci/gates-coverage.json` で過去の不具合を覆っているテスト（`python3 ci/mine_gates.py --check` が通ることを消した後に確かめる）。
- 安全ゲート・人の承認・外部送信・既読化・データ保護に関わるテスト。
- 旧版からの更新経路（`tests/fixtures/schema_upgrade/`）と、移行の検査。
- 落ちたり通ったりするテスト。消さずに原因を直す。直せないものは隔離して issue にする（不安定なテストは、失敗に意味が無いと学習させてしまうので放置しない）。

重複かどうかの確かめ方: 対象のコードを一時的に壊し、残すテストが落ちることを見てから消す（変異を使った確かめ方の手作業版）。遅いテストは、消すのではなく、同じことを小さい入力で確かめられないかを先に見る。

### 5. 派生する整備

- 合成の fixture・評価の資料・画面例（SVG・PNG）のうち、どこからも読まれないものを消す。
- 文書を現状に合わせる（`docs/development/REPOSITORY_STRUCTURE.md`、手引き）。生成部分（`README.md` の `GENERATED:release`、`DEVELOPMENT.md` の生成表）は手で直さない。
- 固定している外部の版と同梱物を確かめる（`scripts/development/check_pinned_sdks.sh`、`check_drug_master_bundle.py`、クラウド料金表の再確認期限）。
- 開いたままの issue を main と照合して閉じる（#1167 と同じ手順）。前の版のラベルで残った issue を、次へ回すか閉じる。
- マージ済みのブランチと worktree を片付ける。
- `ci/pytest_durations.linux.json` を取り直し、CI の shard の偏りを見る。
- ラベルの定義と実際の一致（`scripts/development/check_labels_sync.py`）。
- `SECURITY.md`・`docs/guides/COMPLIANCE.md` の記載と、外へ出る通信の実装が一致しているかを確かめる。

### 6. 終わりの確認

- `ci.yml` の6つの必須 lane が通る。`python3 ci/gates.py`、`python3 ci/mine_gates.py --check`、`make lint` が通る。
- 利用者に見える挙動の差が無い（整備の PR の変更記録がすべて「動作は変わらない」）。
- 基準の数字を取り直し、前後を issue に書く。残した候補には理由を書く。
- この確認が済むまで、その版の機能の PR を main に入れない。

## 版の実行計画への組み込み

各版の実行計画の issue（#926 の表に並ぶもの）を作るときは、入口の条件にその版の整備の issue を入れます。
v1.6.0 は実装が進行中のため、照合（#1167）と公開前確認（#1165）で代えます（#1168 の記録）。
