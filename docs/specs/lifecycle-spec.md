# MCS ライフサイクル統合仕様書

初期導入、定期処理、更新、バックアップ、復旧の各段階で守る条件を定める。
操作は[導入ガイド](../guides/INSTALLATION.md)、[更新ガイド](../guides/UPGRADE_AGENT.md)、[バックアップ・復元ガイド](../guides/BACKUP.md)に従う。

## 1. 対象範囲と非目標

対象: `~/.mcs`（git checkout 兼 runtime）+ `~/.hermes`（plugin
link・scripts・profile config・.env）+ launchd + hermes cron が構成する
**このマシンの稼働系**の、導入から更新・障害復旧までの全局面。

`runtime_mode: "standalone"`（[STANDALONE.md](../guides/STANDALONE.md)）では `~/.hermes` を
使わない。`ai.mcs.standalone`の単一hostが既定の8定期ジョブ（wrapperは`~/.mcs/scripts`、
3600秒上限）・cmd/cmd_int取込・抽出worker3本を所有する。インタプリタは`~/.mcs/venv`。
更新marker中は背景処理を停止し、updater以外の子処理が完了したことをheartbeatで確認する。
更新後のhost再起動はgeneration付き要求を発行し、updaterを含む処理の完了後に行う。
承認済みの外部バックアップを有効にすると定期ジョブが1件加わる。
復旧ツールは同venvでservicesを再同期し通知を`mcs_standalone send`で送る。
`deployment/requirements-standalone.txt`かそのハッシュ付き一覧`requirements-standalone.lock`が変わるタグは自動適用しない
（`standalone_requirements_changed`）。venvが使えない場合は
`standalone_interpreter_unavailable`、独立入口を持たないタグへの更新・ロールバックは
`standalone_runtime_missing_in_target`で止まる。旧worktree版のcalendar agentの
自己再読込helperは互換用途で保持する。

非目標: hermes-agent 自体の更新（install.sh pin は手動）、brew 等の
依存物の自動更新、他マシンへの展開、MCS サーバ側への書き込み操作。

## 2. 不変条件（全フェーズ共通の安全原則）

| # | 原則 | 具体化 |
|---|---|---|
| I1 | stdlib-only コア | 新規外部依存を足さない（GitHub API も urllib） |
| I2 | 冪等 | install.sh/services/init は再実行で収束。差分のみ適用 |
| I3 | atomic write | 状態ファイルは tmp+`os.replace`、DB backup は検証後 publish |
| I4 | flock 排他 | 収集は `run.lock` で多重起動を防ぐ。更新時に両方を取る順序は `update.lock` → `run.lock` |
| I5 | 人承認ゲート | MCS 書込み・要求操作・破壊的復元は人経路のみ |
| I6 | fail-closed | 検証不能な入力は受理しない（ops スキーマ・tag 形式・receipt 冪等） |
| I7 | 静かな健全性 | 正常時は出力しない（watchdog 慣例: stdout は失敗警報のみ） |
| I8 | データ消失禁止 | 既読化は snapshot 検証後、削除通知・復元上書きの罠を避ける |
| I9 | 秘密の分離 | MCSのパスワードはKeychainか私有の `.env` に保存する。独立モードのトークンの保存先は [独立モードのガイド](../guides/STANDALONE.md) に従う |

## 3. コンポーネントとストアの地図

```
GitHub Releases (tag) ──検出──> mcs_update.py
                                     │
./install.sh → brew/hermes/plugin/llm/services/recovery   [導入]
mcs_setup.py init → config.json / Keychain / .env / hermes plugin settings
mcs_setup.py services → ~/Library/LaunchAgents/* + ~/.hermes/scripts/* + cron
mcs_setup.py check → 検証ゲート
                                     │
~/.mcs/data/                         [runtime・gitignore]
  ledger.db            収集した投稿と通知状態を保存するSQLite原本
  homecare.db          まちそいの専用DB（作成済みの場合）
  backups/             ledger-YYYYMMDD.db・homecare-YYYYMMDD.db（各3世代）と更新前コピー
  snapshots/           読取専用 snapshot（plugin が読む）
  run.lock / update.lock           flock 排他
  health.json          サブシステム健全状態（F20 契約）
  cmd/ cmd_int/ cmd_results/         コマンド inbox・結果
  discord_render/ discord_state/     カード manifest・state
  update_state.json  stages ジャーナル・試行履歴・rollback 情報
  update_in_progress.marker  quiesce 中の補助 launcher 沈黙フラグ
  service_manifest.json services が管理した script/agent/cron の配置・登録内容
~/.mcs/config.json                   施設の設定。提供元ごとの設定は provider_settings 内
~/.mcs/.env                          ローカルの秘密値
~/.mcs-recovery/mcs_recover.py     repo 外の凍結復旧プログラム（+.prev。復旧対象 checkout は同 dir の repo_path）
~/.hermes/.env                       DISCORD_BOT_TOKEN 等
Keychain 'mcs-adapter'               MCS パスワード
```

Hermesモードの主な常駐サービスは `local.mcs-cmd`（cmd drain）・`local.mcs-int`（card drain）・
`ai.mcs.extract-drainer`・`ai.mcs.extract-drainer-2`・`ai.mcs.extract-drainer-night`・`local.mcs-health`（hermes cron 非依存のヘルス監視）・`ai.mcs.llamaserver`・`ai.hermes.gateway`・
`org.mcs.recovery`（更新 watchdog・install.sh 所有・gateway 非依存）。
定期 cron ジョブの正確な一覧とスケジュールは `mcs/core/scheduled_jobs.py` の `CRON_JOBS` が正本とする（外部バックアップ有効時は `mcs_offsite` が加わる）。この文書は複写を持たない。

MCSの未読収集は10分間隔で実行する。
履歴の定期取得も10分の区切りにそろえる。

## 4. 初期インストール仕様

入口は `./install.sh` 1本（冪等・再実行安全）。`--preflight`
（別名 `--check-only`）は読取り専用の前提チェック（正常/注意/要対処 +
`対処:`、要対処があれば exit 1）、`--dry-run` はそれに各段の計画表示を
加える（どちらも書込みなし）。root 実行は拒否、未知オプションは
exit 2、別 checkout からの既存導入（`~/.mcs-recovery/repo_path`・
plugin symlink）への上書きは `--force-repo` 指定時のみ。

いずれかの段が失敗すると install 全体が非 0 で停止し、後続段は
実行しない。再実行で完了済みは skip、中断分（clone/checkout・venv・
pip install・モデル DL の `.part`）は続きから収束する。

| 段 | 内容 | 失敗時 |
|---|---|---|
| brew | git/python@3.14/uv/llama.cpp/Chrome(cask) | 停止（brew 不在・導入失敗） |
| hermes | pin commit clone + venv（`hermes` が PATH にあっても作成）+ `~/.local/bin/hermes` shim | 停止 |
| plugin | `~/.hermes/plugins/` symlink + `plugins enable` | 停止 |
| LLM | `:8080` 応答済 or hermes管理 plist 既存なら skip（hermes 管理 agent が未ロードなら warn で bootstrap 案内）。else 固定revisionのモデル DL（再開可・既定SHA256照合。`MCS_MODEL_SHA256` は `MCS_ALLOW_MODEL_SHA_OVERRIDE=1` を併せて指定したときだけ指定値で照合し、警告を出す。フラグなしの指定は警告して無視）+ `ai.mcs.llamaserver` bootstrap。plist 変更時は応答中なら warn で再読込を保留 | 停止 |
| services | `~/.mcs/data{,/cmd,/cmd_int}` 作成 + `mcs_setup.py services` へ委譲 | 停止 |
| recovery | `mcs_recover.py` → `~/.mcs-recovery/`（旧版は `.prev`）+ `repo_path` に checkout を記録 + `org.mcs.recovery` launchd watchdog bootstrap（変更時・未ロード時のみ） | 停止 |

新規作成物は `umask 077`（所有者のみ）。ソフト準備完了時に日本語の準備結果
と次のコマンド（venv インタプリタのフルパス付き）を表示する。
導入前の対話中止は終了コード130。準備後に初期設定を後回しにする場合は0だが、
初期設定・接続確認まで完了したことは意味しない。開始した初期設定の失敗・中断は
その終了コードを返し、ソフトの再導入ではなく設定の再開を案内する。

初期設定 `mcs_setup.py init`（導入直後に続けるか、後から再開する対話ウィザード）:

- 必須項目と対象・権限範囲を確認する推奨コース、全設定を確認する詳細コースを選択。
  推奨コースでは高度な項目の既存値を保持し、未設定の項目に既定値を使う。
  詳細コースは、選んだ機能の設定項目を順に表示する。
  Enterで現状・既定値を採用し、`-` で任意キー削除・`--set KEY=JSON` で非対話も可。
- `interactive=discord|slack` 選択時は公開 CLI のみで: plugin settings を
  `hermes -p <profile> config set`（serving profile・allowlist は質問）、
  Discord または Slack の token を profile .env へ（env または getpass）
- Keychain `mcs-adapter` 登録 + `.env` フォールバック併記
- `data/`・`data/cmd`・`chrome-profile/` を作成
- 対話通知の gateway 同期と、終了時の `check` を自動実行。
  初回は `services`・`check` の手動再実行は不要（未登録・drift の復旧時は別）

サービス構成は選んだ実行モードで決まる。`mcs_setup.py services` は必要なwrapperとlaunchd設定を配置し、管理対象をサービスmanifestに記録する。Hermesではcron、独立モードでは単一hostが定期ジョブを起動する。登録対象と時刻は `mcs/core/scheduled_jobs.py` の `configured_cron_jobs` で確認できる。

`check`（exit 1 で失敗）: 実行基盤（services 用インタプリタ・
launchd PATH での `hermes` 解決・`org.mcs.recovery` の導入/drift/
`repo_path`/ロード・llama-server agent のロード）→ config 型検証 →
Keychain・Chrome・LLM・トークン解決・管理対象のlaunchd・gateway
supervised（discord/slack 時）→ wrapper drift の順に検証し、末尾に
`動作を妨げる問題がN件あります。次の順で修正してください:` を出す。

`doctor` は読取り専用で診断し、`check` を実行せず、Keychain にアクセスしない。設定、選択したPythonとSQLite、配置状況、復旧用の実行環境、保存済みの運用記録を表示する。通知処理の起動時刻が記録されていない場合は、同じプロセスかを診断時に照合し、起動記録には書き込まない。`not_checked` は正常扱いしない。

追加診断は指定した範囲に限る。`--probe llm` でローカルAIへの接続を、`--probe services` で常駐処理を確認する。通常の `doctor` が原本DBを読み取るのは `--probe data` を指定した場合に限る。処理の進み具合を調べる `doctor pipelines` は原本DBとログを読取り専用で参照する。

`init` は壊れた config.json では停止し、
`--yes` 時は、本人所有で内容を確認できる1 MiB以下の通常ファイルまたはシンボリックリンクを、
`config.json.corrupt-<ts>` へ排他的にコピーしてから設定を保存する。シンボリックリンクは
リンク自体をコピーし、リンク先は変更しない。開始時に1 MiB超、
読取不能、FIFO、複数のハードリンクがある通常ファイルの場合は退避せず停止する。
コピーや保存に失敗した場合は表示された案内に従って状態を確認する。親フォルダーのmodeで本人以外に書き込みが許可される場合も停止し、
シンボリックリンクではmodeで本人以外のアクセスが許可される場合も停止する。ACLは検査しない。

## 5. 更新仕様

更新時は[更新ガイド](../guides/UPGRADE_AGENT.md)に従う。以前の復旧監視が構成されている環境では、設定を移す前に同ガイドの §3-A で監視を停止する。

- **検出**: 日次 `mcs_update` cron が `git ls-remote --tags` の tag を新しい順に
  GitHub API へ問い合わせ、公開済みの Release がある最初の版を選ぶ。tag だけの版と
  下書きは除き、先行版は `update.include_prerelease` のときだけ含める。GitHub に
  確認できない日は知らせず、次の確認で調べ直す。origin が github.com 以外の
  導入先では公開を確認できないため、知らせない。端末の `mcs update` も同じ判定で
  最新版を選び、確認できなければ `--to` の指定を求める
  → 更新先 commit の `CHANGELOG.md` から、飛ばす版を含む版ごとの要約・更新前の確認・
  新機能・改善・不具合修正・更新時の注意を取り出す
  → `update_notice` outbox → `notify_system_target` へ（tag 単位 dedup）
- **画面向けの書出し**: 検出の結果と `plan()` の判定を `data/update_offer.json` に
  書く。読む側は git も通信も使わず、3日より古い・形式が違う・現在の commit と
  合わない内容を使わない。「改善」の項目がない以前の形式も読み取る。`update.mode=off` では削除する
- **適用**（stages ジャーナル駆動 — local_checks→remote_verify→
  fetch→tag_checks→backup→lock→applying→quiesce→merge→
  post_merge(services→restart→postcheck→applied)→gateway_restart→done
  を逐段記録・fsync 永続化。**`applying` は quiesce より前に書く**
  — 停止操作より先に中断マーカーを永続化）:
  ローカルチェック（clean・semver・現行 validate_config・容量・hermes）→
  `ls-remote` で remote 真値と記録 sha を照合（付替え検出）→ fetch →
  tag 検査（**保護パス非含有をルールベースで**（check-ignore+固定集合+
  casefold/NFC）・mode 検査（symlink/gitlink 拒否）・untracked 衝突・
  **スキーマ互換**・ls-tree+cat-file の一式 preflight・install.sh 差分）→
  `preupdate-*` backup+manifest 退避 → update.lock→run.lock（両保持・
  lock 下で clean+state+base_sha 再検証）→ `applying` 記録 →
  **quiesce**（`update_in_progress.marker`→drainer bootout+停止検証+
  stray sweep→まちそい停止）→ 在宅台帳のコピー → `merge --ff-only` → **post-merge は新コードの
  subprocess で実行**（services reconcile・drainer 再起動+稼働版確認・
  事後チェック・`applied` 記録・通知）→ gateway restart は
  fire-and-forget（自己待機回避）
- **モード**: `update.mode` = `off|notify`（未設定と保存済みの `auto` は notify、`update` がブロックでなければ off。#1312）。承認できるのは
  画面とチャットでは `update.developers` の登録者だけで、受付時と実行直前（run.lock の取得後）に照合する（#1306）。
  `ops.restore_approve` の受付票には承認元（`origin`）を記録する。旧版の受付票でこの項目がない場合は、
  `actor` の接頭辞で画面・チャットと端末を区別する。承認元と承認者が矛盾する受付票は使わない。
  本体と独立復旧ツールは、コピーの前と DB の置換直前に開発者（`developer`）の登録を照合する。
  登録日時（`registered_at`）が受付時刻（`processed_at`）より後なら承認を使わない。
  登録を解除する前に受付が済んだ承認は、再登録後も使えない。職員と結び付けた登録は本体だけが照合する。
  設定や在宅台帳が読めず登録を確認できないときは、承認を残し、置換を保留する。端末の承認（`terminal`）には登録を求めない。
  DB を置き換えた後の照合を再開するときは再承認を求めない。更新の承認は
  `ops.update_apply` — **receipt commit が承認確定の境界**（receipt
  駆動キュー、`command_id` 単位の実行管理、`{tag,target_sha,base_sha}`
  ピン・`human_confirmed`/`actor`/`reason` 必須・projectless）。
  plugin の `_CONTROL_FIELDS`/`_confirm`/projectless 認可と
  `mcs_requests.validate()` は `update_apply`/`update_rollback` の
  preview/confirm・検証済みコマンドに対応済み。任意の `cmd` や
  人承認情報のない要求を受理するものではない。
- **まちそいからの承認**（#1309）: `ops.update_schedule` と `ops.update_cancel`。`ops.update_apply` に
  時刻を足さないのは、旧版が未知の項目を無視し、ロールバック後に予約をすぐ実行するため。
  未知の命令なら旧版は何もしない。承認は `{tag,target_sha,base_sha,start,not_before,not_after}` を
  確認画面を作るときに固定する。`start=now` はその時点から1時間、`start=morning` は次の5:00〜7:00（JST）だけ実行対象になる。
  morning は毎朝5:10の確認が拾う。取消しの受付は run.lock 下で行われ、更新は run.lock を取った後に
  取消しと期限をもう一度読むため、その後に取消しが成立することはない。期限切れ・取消し・開始前の拒否は
  `executed` に記録し、`run_lock_timeout` や origin への接続失敗でも承認を持ち越さない。
  未完了の承認があるときは次の予約を受け付けない。
  ロールバックが完了すると、それより前に受け付けた更新の承認は、どの経路で戻しても `vetoed` で終わる
  （端末の `rollback()` は承認記録を残さないため、`attempts` の `rolled_back`・`returned_at` の時刻で判定する）。
  依頼を取り込むときに設定を読めなければ、受付票は作らない。依頼を残して後続を処理し、次の取込みで開発者の登録を確かめ直す。
  職員と結び付けた登録は、在宅台帳を読めない間、新たな承認には使えない。
  受付済みの承認の一覧を読むときに、`config.json` や提供元の設定、職員の台帳を読めず承認者の登録を確かめられなければ、承認は保留する。
  実行直前に登録を確かめられない場合は `developer_unverified`、`update.mode` が `off` なら `update_disabled` で止める。
  どちらの場合もまちそいの承認はそこで終わり、チャットの承認は次の確認まで残る。`off` でも取消しは受け付ける。
  更新・ロールバックの開始前に、提供元設定の保存が終わっていない、または読取り中に設定が変わったと分かった場合も、
  チャットの承認を残す。設定ファイルの欠損だけでは保存中と判断しない。設定の移行を始めた後の失敗や、
  巻戻し先が現在の設定に対応していない場合は、この扱いの対象外とする。
- **まちそいからのロールバック**（#1310）: `ops.update_undo`。`ops.update_rollback` と分けるのは、
  残った承認を旧版が実行して2つ前の版へ戻るのを防ぐため。項目は `ops.update_schedule` と同じで、
  `base_sha` は使用中の版、`target_sha` は `applied` の最後の `prev_sha`、`start` は `now` だけ。
  受付時と run.lock 取得後の両方で固定値を照合し、最後に完了した操作がロールバックなら受け付けない。
  更新もロールバックも、update.lock を取り直した後に `executed` を読み直し、処理済みの承認を再実行しない。
  原本DBの復元で書き込みを止めている間は、端末を含むどの経路でも、新しい更新やロールバックを始めない。
  `schema_bump` のある更新は対象外（損失報告と `ops.restore_approve` が要るため）。戻せるかどうかは
  `rollback()` と同じ検査で調べ、更新完了時と毎朝の確認で `data/update_undo.json` に書く。復旧ツールの一致だけは、入れ直した結果がすぐ反映されるよう画面を読むたびに調べる。画面は
  ジャーナルと HEAD が一致するときだけ使う。どの経路の `rollback()` でも、停止を始める前に
  保存済みの `update.mode=auto` を `notify` に書き換える。書き換えられなければ戻さない
- **在宅台帳の退避と復元**（#1311）: quiesce は最後に `ai.mcs.local-chat` を止める。その後、merge の前に
  `homecare-preupdate-*.db` を作って `applying.homecare_backup` に path・SHA-256・移行番号を記録し、`applied` に
  引き継ぐ。まちそいの起動は `applied` の記録後で、それまで `MCS_UPDATE_HOLDS_CARE_BOARD` が services 段階の
  起動も止める。原本DBの復元承認待ちなどで収集を保留する場合も、まちそいは起動する。
  コピーの記録を持たない旧版の更新処理から移るときは、post-merge が停止とコピーを行う。
  `rollback()` は戻り先が今の台帳を開けないときだけコピーを使い、失われる操作の件数を示して了承
  （`--accept-homecare-loss` か `ops.update_undo` の `homecare_loss=true`）を求める。了承がない・コピーが使えないときは
  停止の前に拒否する。復元は `reset --hard` の直前に行い、置き換える台帳は `homecare-rollback-*.db` に残して
  `applying.homecare_set_aside` に記録する。この場合、手動の `rollback()` は台帳の復元に失敗すると旧版のプログラムに切り替えない。
  HEAD が新版のまま終わったときは、その場の処理か次の復旧（独立復旧ツールを含む）が別名の台帳を戻す。
  使用済みかどうかは、台帳の最後の操作記録（`audit_events`）が復元したコピーと同じかで決める（起動時の移行だけなら未使用）。
  未使用なら、更新後の操作が0件でも別名の台帳を戻す（端末の承認や開発者のセッションは操作記録に残らないため）。
  使用済みなら置き換えずに場所を知らせる。戻しが済むまで、まちそいは起動時に自分で止まり、launchd が30秒ごとに起動し直す。
  端末から標準の台帳を指定した起動も拒否する。別の場所へ復元したコピーは開ける。
  了承は、戻し始めるまでに入力した分をすべて含む。台帳を戻すのは、失われる操作が、まちそいを止めた直後に数え直した件数（`homecare_loss`。人の了承がなければ0）以下のときだけ。
  台帳を戻すロールバックは、導入済みの独立復旧ツールが配布版と違うと `recovery_tool_outdated` で停止前に拒否する。
  自動巻戻しと中断復旧では、コピーの不備や了承の範囲を超える操作があれば、更新後の在宅台帳を残してプログラムの復旧を続ける。
  ただし、現在の在宅台帳や復元に使うコピーの登録が復元先と一致することを確認できない場合は、自動でも `restore_tenant_unverified` で旧版への切替前に停止する。
- **スキーマ互換**: 候補の `SCHEMA_VERSION` > 現行 DB の
  `user_version` なら、旧コードが migrated DB を拒否するため
  code-only rollback はできない。DB 復元で失われる内容を明示し、人の承認を待つ（保存済みの `auto` も通知だけ）
- **ロールバック**では、手動の `rollback()` と、適用中の失敗や検証の不合格・`unverifiable`（検証不能）による自動巻戻しが `_rollback_tree` を共用する。
  両ロックを保持して処理を止め、`reset --hard prev_sha` で追跡済みファイルを復旧する。未追跡ファイルは追加削除しない。
  `schema_bump` があり原本DBの置換が必要な場合だけ、損失報告と対象のバックアップに結び付けた人の承認（`ops.restore_approve`）を得て `preupdate-*` から復元する。
  Hermes連携では `service_management.retire_to_snapshot` が更新前の `manifest_snapshot` と照合して不要な管理対象の定期ジョブと常駐処理を取り除く。
  MCS単独ではこの削除を行わない。どちらも旧版の `mcs_setup.py services` でサービス設定を同期する。
  手動の `rollback()` は収集を再開し、巻戻し結果を保存して通知を登録した後、構成に応じて `restart_services` で再起動を要求する。
  巻戻しの開始記録や復元の保留状態を照合できない場合は、結果を確定せず復旧に引き継ぐ。
  適用失敗時に `_rollback_merged` で元に戻せた場合は、`_settle_abort` が収集を再開し、更新の失敗を記録して通知する。通知後に `restart_services` は呼び出さない。
  **中断復旧はジャーナル+実測（HEAD/porcelain/stale .git lock）で判定**
  （HEAD 単独では混在ツリーと区別不能 — 再現指摘済み）。
  失敗 tag は自動再試行しない。ただし、変更を始める前の段階（local_checks・remote_verify・fetch）で origin に接続できなかった場合（git_timeout・git_spawn_failed・ls-remote の失敗）は失敗に数えず、承認を保留したまま次の確認で再試行する
- **独立復旧経路**: `~/.mcs-recovery/mcs_recover.py`（install 時配置・
  repo 外・stdlib+git のみ — 新版コードが壊れていても git 復旧+
  manifest snapshot reconcile が実行可能）。**検出は独立 launchd
  agent `org.mcs.recovery` が担う**（StartInterval・gateway 非依存 —
  hermes cron は `~/.hermes/scripts/` 外を指せず gateway 内 scheduler
  は gateway 死亡で止まるため不適）。wrapper 自体は `exec` のみで
  fallback を持たない

## 6. バックアップ仕様

| 対象 | 方式 | 保持 | 状態 |
|---|---|---|---|
| ledger.db（日次） | `daily_backup`: sqlite `.backup`→tmp→`valid_mcs_db` 検証→atomic rename | 3件（`BACKUP_KEEP`） | ✅ |
| homecare.db（日次、ファイルがあれば） | 専用DBを検証して `homecare-YYYYMMDD.db` を保存 | 3件 | ✅ |
| homecare.db（更新前） | 常駐のまちそいと抽出処理を止めてから `homecare-preupdate-<ts>.db` に保存。path・SHA-256・移行番号を `applying`→`applied` に記録 | 新しい3件＋直前の更新が参照する1件 | ✅ |
| homecare.db（巻戻しで置き換える直前） | `homecare-rollback-<ts>.db` に検証して保存 | 自動削除なし | ✅ |
| ledger.db（暗号化 offsite） | `mcs_backup.py offsite`: 静的日次 DB→gzip→固定 OS OpenSSL→encrypt-then-MAC→復号検証→公開・SHA照合 | 承認済み `max_snapshots` の容量上限。自動 prune なし | 有効化には保存先と定期実行の明示指定が必要（[ガイド](../guides/BACKUP.md#9-定期登録の実装と実機での確認)） |
| ledger.db（更新前） | `preupdate-<ts>.db` 同パターン・別 prefix で日次ローテーションと分離 | **参照ベース**（actionable rollback 点が参照する限り保持） | ✅ |
| snapshot | `publish_snapshot`: backup→tmp→DELETE journal→verify→atomic rename。plugin/CCO の読取専用コピー | 単一 latest | ✅ |
| 添付ファイル | `prune_attachments` が古い実体を削除（行は state='pruned' で name/bytes/sha256/url 残留→再DL可） | 週ポリシー | ✅ |
| config/.env | git 外・暗号化なし。**バックアップ対象外** — 再生成は `init` | — | ✅（仕様） |
| ログ | `run_log.rotate`: 既定5MiB超で退避。旧writerの停止を確認するまでは延期し、稼働ログのcopytruncateは行わない | `data/mcs-log-backups/` に別名で保持（1世代への上書きなし） | ✅ |

原則: バックアップは**検証しないと publish しない**（broken file は
fresh backup を塞がない・Oracle B24）。原本への復元上書きは人手のみ
（新しい原文を失う復旧は禁止）。

暗号化 offsite の入力 policy、全必須フィールド、鍵と独立 SHA receipt の
保管、端末喪失手順は [バックアップ・復元ガイド](../guides/BACKUP.md)を正本とする。
ローカル日次 DB と offsite の保持・外部保存承認は別であり、予定時刻や
grace をこの仕様から補わない。`status` は私有ローカル記録を読むだけで、
バックアップ成功を DB 整合監査・取得完全性・医療上の対応の証明にしない。

`mcs_backup.py verify` は Keychain の鍵による検証、`drill` は人が外部 escrow
から鍵を回復して検証する運用に分ける。訓練の保持コピーは平文・同意待ちであり、
終了後の cleanup とクラッシュ残留の処理はオーナーの承認方針に従う。
新しい v3 のバックアップには収集台帳と検証済みの添付本体を含める。対象は現行保存形式の添付に限る。
在宅台帳を使う場合は同日分の在宅台帳も含める。旧形式の v1 は収集台帳のみ。両形式とも台帳には添付の DB 行と保存済みのハッシュが残る。
どちらにも設定ファイル、`.env`、Keychain、配送 journal、`data/homecare_files` は含めない。
詳しい対象と復元時の制約は[バックアップガイド](../guides/BACKUP.md)を参照する。件数・hash・時刻・所要時間以外の
患者情報や秘密値を共有証拠へ入れない。

## 7. 復旧仕様（故障クラス別）

| 故障 | 検出 | 回復経路 | 自動性 |
|---|---|---|---|
| セッション失効 | run exit 2 | `auto_login`（Keychain→.env 順）・失効通知 dedup | ✅自動再試行 |
| Keychain locked | `keychain_locked` status・check | .env フォールバックで継続・GUI 解除で自然治癒 | ✅（fallback） |
| 認証情報喪失 | `manual_required` | `mcs_setup init` で再登録 | 人手 |
| 収集run 重複/クラッシュ | run.lock / 次回 tick | 次回 run が差分継続（cursor/attempts は durable） | ✅自己治癒 |
| 通知配送失敗 | outbox state | `next_try` リトライ（3600s）・永久不可は `outbox_hold` | ✅ |
| カード配送クラッシュ | claim 残存 | `notify_transport` の claim 回収・`ops.card_resolve` | ✅/人手 |
| apply 中断 | `applying`/`stages` 残存 or watchdog stale 検出 | stages+HEAD+porcelain+stale `.git` lock のジャーナル判定 → 追跡済みファイルのreset（未追跡ファイルの追加削除なし） / 段階追走 / merge --abort / 人へ。repo 外の `mcs_recover.py` が新版破損時も起動可能 | ✅+人手 |
| apply 不合格・検証不能 | 事後差分 check / `unverifiable` | rollback（追跡済みファイルのreset+（schema_bump 時）束縛された人承認後のDB 復元+snapshot reconcile+restart）→ 通知 | ✅ |
| 提供元設定を `config.json` に集約した後の巻戻し | 巻戻し先が集約形式を読めると確認できない（`provider_rollback_target_unverified`） | コードの切替前に停止する。設定と更新記録を保持し、集約形式に対応した版の `mcs_update.py recover` で状態を確認する。[更新ガイド §3-A](../guides/UPGRADE_AGENT.md#3-a-提供元設定の保存形式が変わるときの復旧監視)に従う | 人手 |
| DB 破損 | `valid_mcs_db` 失敗 | backups/ から人が復元（原本上書き禁止・別配置で検証後） | 人手のみ |
| 端末喪失・暗号化 offsite からの回復 | 独立 SHA receipt・MAC・schema/件数・鮮度の検証 | 外部 escrow 鍵を明示 FD で入力→`drill`→`restore`。新規私有配置限定、DBより先に `awaiting_consent` を保持 | 人手。配置後も稼働再開しない |
| schema_bump 更新 | 事前互換判定 | 人の承認後だけ適用する（保存済みの `auto` も通知だけ）。rollback は DB 復元（消失を明示し、別の承認が要る） | 人手 |
| updater 自身の破損 | watchdog 定期検出（launchd `org.mcs.recovery`）/ repo import probe 失敗 | `~/.mcs-recovery/mcs_recover.py` が git 復旧+manifest snapshot reconcile+旧コード services を実行 | ✅ |
| quiesce 中 crash | `applying` 残存（停止操作前に記録済み） | recover が判定表で復帰 — drainer 恒久停止を防ぐ | ✅ |

上表の `.env` fallback は既存ログイン認証の経路であり、backup の専用
`mcs-backup` service には適用しない。新端末 restore は
サービス起動・配送照合・通知・原本置換を実行しない。
`awaiting_consent` は通常の reconcile でも解除しない。
既存 `ops.restore_approve` の人承認・reason・receipt は更新/rollback の
損失報告に束縛され、offsite の配置後 hold の汎用解除ではない。
新端末の採用・承認・照合は別の確定した契約が必要で、
[ガイドの停止点](../guides/BACKUP.md#consent)までは hold を維持する。
失われた journal の配送証拠を暗号化 DB で補えたとは主張しない。

## 8. エラー時自動メンテナンス仕様

`health.json` がサブシステム状態を公開（`collection`/`notify`/
`semantic`/`extract_qc`/`cards`…）。各状態の自動応答:

`health_watch.py` は24時間同じ `health.tick_interval_s`（既定600秒）と
`health.max_missed_runs`（既定2回）から古い `health.json` を判定する。
判定基準時刻は未読収集が最後に完了した
`unread_at`（無い旧形式では `at`）で、未読収集をしない `--jobs-only` の deep
実行が `at` を更新しても停止した未読チェックを隠さない。

| 状態 | 自動応答 | 実装 |
|---|---|---|
| collection=incomplete | 次回 tick で再試行 + `health_watch.py` が degraded 遷移・新しい理由を system 通知（mcs_check.sh の stdout 行はログのみ） | ✅ |
| health.json stale/missing/corrupt/failed・disk_low | `health_watch.py` が dedup 済みの警報を stdout とともに `notify_system_target`へ直接送信。患者情報にSlackを使う場合は患者情報先へ戻さず、運用先が未確定なら保留。それ以外は未設定時に`notify_target`を使用 | ✅ |
| `health.heartbeat_url` 設定時の外部死活監視 | 未読収集の snapshot を取れた tick で本文なし GET を1回送る。失敗は固定理由 `heartbeat_failed` を health.json へ残し、収集を止めない | ✅ |
| notify pending/failed | outbox リトライ + 閾値超過で hold・system 通知 | ✅ |
| extract drainer 滞留 | 昼間2枠・夜間3枠の常駐 drain、新着の次空き枠優先、6時間ごとの bounded retry 登録 | ✅ |
| llama-server 停滞/異常 | `llamacpp daily restart` 04:00・最大15分 idle を待ち、busy 継続時も再起動 | ✅ |
| コマンド inbox 滞留 | `local.mcs-cmd`/`local.mcs-int` WatchPaths 常駐 + receipt 冪等で再送安全 | ✅ |
| apply_failed | tag 単位で記録・自動再試行せず人の再承認待ち | ✅ |
| 更新 available | `update_notice` 通知（dedup）+ `status` で詳細 | ✅ |

原則: **自動応答は「安全側の再試行・隔離・通知」に限定**。破壊的な
自己修復（DB 上書き・強制 checkout・MCS 書込み）は自動化しない。

## 9. 通知・可観測性

| チャンネル | 用途 |
|---|---|
| `notify_target`（テキスト）・有効な`notify.<transport>.channel_id`（カード） | 患者情報の原文・要約・添付・解析結果、シグナル・依頼 |
| `notify_system_target` | セッション失効・run 失敗・更新・独立モードの復旧。患者情報にSlackを使わなければ、未設定時は`notify_target`を使用 |
| `data/mcs.log` | 共通ログhelperが実行ログの記録とローテーションを管理。`run.log`・`extract_drain*.log`・`semantic_drain.log`等の旧名は移行元として扱う |
| `health.json` | 機械可読な健全状態（外部監視・警報判定の正本） |
| `update_state.json` | 更新機構の状態・試行履歴・rollback 情報 |
| `update_offer.json` | 毎朝の確認で見つけた新しい版の変更点と、この導入先への影響（画面表示用） |

患者情報の本文・有効な通知カードにSlackを使う場合、運用通知は各送り先との分離を確認できる
明示先だけへ送る。いずれかの送り先との分離を確認できなければ運用通知を保留する。
Slackカードとテキスト通知のどちらも、明示的な初期設定・更新時に不足するチャンネルを非公開で準備する。
患者情報用は`mcs`、運用情報用は`mcslog`とし、既存の送り先と明示済みの別の運用先を保持する。
`interactive=off`は維持する。同じ接続先の名前・スレッド指定や空欄は分離の証拠にしない。
送る内容は固定の診断項目・件数・時刻・対処方法に限定し、患者名・投稿本文・添付本文・OCR結果・
例外の自由文・生ログは含めない。送信結果が不明な記録は、チャンネルを分けても自動再送しない。
詳細と復旧用コピーの送信範囲は
[患者情報と運用通知の送り先](../guides/STANDALONE.md#患者情報と運用通知の送り先)を参照。

## 10. 責任分界

**自動でよい**: 検出・通知・冪等再配置・検証済 backup・再試行・
ff-only merge・検証済 rollback・ロック待ち・dedup・quiesce/再起動・
manifest reconcile・中断復旧の git 復旧部分（`mcs_recover.py`）。

**人承認が必須**: MCS への一切の書込み（既読化は snapshot 検証を
通る定期経路のみ）、要求の作成/更新（`--confirm-human`+receipt）、
ops コマンド経由の apply/rollback 指示、破壊的 DB 復元
（schema_bump 更新の rollback 含む）、
分類不能な repo 状態への介入。

**自動化しない**: GitHub への push/tag・リリース作成、hermes-agent
の pin 変更、秘密情報の repo への書き込み。

## 中断復旧の完了条件

復旧時に抽出処理の起動確認が失敗した場合、`recovery_incomplete` と非0を返し、中断journalと未完の承認receiptを保持する。起動確認に成功した場合だけ完了記録・通知を保存する。通常の再開では、同じjournal・HEADで起動済みの処理を停止し直さない。実行環境の移行を巻き戻す場合は、復元前に処理を再び停止することがある。独立watchdogの鮮度判定はロック取得後の最新journalを使う。更新の本体は完了前に post-merge の事後検証（postcheck）を行い、独立の復旧ツールはこの検証を行わない。復旧ツールが中断後の後処理を完了した分には `postcheck: pending` を残し、本体の日次の保守が適用から4時間以上たってから同じ検証を1回だけ行い、結果を `data/recovery_postcheck.json` に記録する。中断した適用そのものを再開して収束させた分には pending を残さず、この検証の対象にならない。失敗は health の `recovery_postcheck_failed` として出る。検証を起動できないときは記録せず次回へ持ち越す。

DB復元は既存の人承認を維持し、承認済みでも置換前に停止状態を永続化する。置換失敗時は送信と処理の停止を保持し、復旧で同じ復元を再検証する。更新起動役は明示した `refs/tags/<tag>` のblobだけを展開し、symlink・gitlinkを拒否する。
