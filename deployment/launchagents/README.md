# スケジューリング構成

`runtime_mode=standalone`では`ai.mcs.standalone`の単一hostが下表と同じ8定期ジョブ、
cmd/cmd_int取込、抽出worker3本と接続を所有する。Hermes cronや個別MCS LaunchAgentは
併用しない。LLMとrepo外復旧watchdogは別のnative serviceを維持する。
導入・切替は[独立モードの手順](../../docs/guides/STANDALONE.md)を参照。
以下のHermes cron構成と配置先は`runtime_mode=hermes`（未指定の既存設定）のもの。

収集・常駐構成は **hermes cron（標準スケジューラ）8件 + services 所有の launchd 7件**（`sdc.enabled=false` なら6件。ほかに `install.sh` 所有の `org.mcs.recovery` と `mcs setup remote` 実行時の `ai.mcs.local-chat`）の
ハイブリッド。別途、LLM サーバ常駐用の `ai.mcs.llamaserver.plist`
（KeepAlive サーバであってジョブではない。install.sh 所有・stage 4 で
配置。`llama-server --help` で `2: warning` と `3: info` の両方を確認できる版では `-lv 2` を付与する。判定は `install.sh` 実行時のみ行われるため、後から Homebrew 等で `llama.cpp` を入れ替えても plist は自動で変わらない）が同ディレクトリにある。

下表がジョブ一覧の唯一の表（`docs/guides/INSTALLATION.md` §6 はここを参照する）。
正本はコード — hermes cronは `mcs/core/scheduled_jobs.py` の `CRON_JOBS`、
services所有のlaunchdは `mcs/ops/services/service_contract.py` の `AGENT_LABELS`。変更時は両方を合わせる。

| ジョブ | スケジュール | 実行系 |
|---|---|---|
| 未読チェック `run_check.py --json --download-files --mark-read` | `*/10 * * * *`（24時間） | hermes cron (`mcs_check.sh`) |
| 保存済み添付のOCR・ローカル解析 `mcs_ocr.py --run` | `* * * * *` | hermes cron (`mcs_ocr.sh`) |
| ヘルス監視 `health_watch.py` | `*/5 * * * *` | hermes cron (`mcs_health.sh`) |
| durable-job drain `run_check.py --json --jobs-only` | `10,40 * * * *` | hermes cron (`mcs_deep.sh`) |
| 失敗ジョブの bounded retry 登録 | `0 */6 * * *`（解析は常駐worker） | hermes cron (`mcs_llm_catchup.sh`) |
| llama-server 再起動（idle待ち・最大15分） | `0 4 * * *` | hermes cron (`llamacpp_restart_if_idle.sh`) |
| 更新チェック `mcs_update.py check` | `10 5 * * *` | hermes cron (`mcs_update.sh`) |
| v3自動更新owner tick `mcs_update.py auto-tick --jitter 120` | `*/10 * * * *` | hermes cron (`mcs_release_auto.sh`) |
| 更新中断の復旧 `mcs_recover.py --if-stale` | 15分間隔 | launchd `org.mcs.recovery`（独立・install.sh 所有） |
| コマンド取込 `run_check.py --json --download-files --mark-read` | `data/cmd/` WatchPaths（イベント駆動） | launchd `local.mcs-cmd` |
| 対話カードコマンド `run_check.py --json --commands-only` | `data/cmd_int/` WatchPathsに加え、StartInterval/ThrottleIntervalを5秒に設定（通常のサービス再配置で反映） | launchd `local.mcs-int` |
| ヘルス監視の予備 `health_watch.py` | 300秒間隔（hermes cron が詰まっても警報する。flock・重複抑止は cron 側と共有） | launchd `local.mcs-health` |
| 抽出・semantic/QC 常駐drainer（レーン2） | KeepAlive・24時間・待機5〜30秒（次回実行時刻も考慮） | launchd `ai.mcs.extract-drainer` |
| 抽出・semantic/QC 常駐drainer（レーン3） | KeepAlive・24時間・待機5〜30秒（次回実行時刻も考慮） | launchd `ai.mcs.extract-drainer-2` |
| 抽出・semantic/QC 夜間drainer（レーン1） | KeepAlive（昼間はローカルLLMを使う新しい処理を始めない） | launchd `ai.mcs.extract-drainer-night` |
| CSDC 自己監視 `sdc_tick.py`（`sdc.enabled=false` で停止） | 300秒間隔 | launchd `local.mcs-sdc` |
| まちそいの常駐（`mcs setup remote` を実行した Mac だけ・両方の接続方法） `mcs_local_chat.py --resident` | KeepAlive（設定は config.json の `remote_access`） | launchd `ai.mcs.local-chat` |

MCSの未読収集は10分間隔。
ヘルス監視はローカルの保管状態を確認するため5分間隔を維持する。
添付OCRの毎分ジョブも保存済み資料だけを読み、MCSサーバーへ取りに行かない。
実行中のOCRジョブがあれば重ねず、次回に処理を引き継ぐ。

`runtime_mode: "standalone"`では、単一のhostが上表の8ジョブを同じ予定時刻で管理する。
未読収集と履歴取得が重なると、片方の起動を保留するため、実際の開始が予定より遅れることがある。
wrapperは`~/.mcs/scripts/`、Pythonは`~/.mcs/venv/bin/python3`になる。
通知接続の有無にかかわらず`ai.mcs.standalone`を配置し、個別のcalendar agentは登録しない。
モード変更時はmanifestの所有ジョブを照合する。Hermesへ戻す際は新cronの検証後に
以前の独立サービスを退役させる。詳細は[独立モードの手順](../../docs/guides/STANDALONE.md)。

wrapperスクリプトの正本は `deployment/scripts/`（`__PYTHON__`/`__REPO__`/`__DATA__`/`__RUN_LOG_HELPER__`
プレースホルダ付き）。実機の `~/.hermes/scripts/` へは下記の生成処理で
生成する — 直接編集すると repo との drift になる。

## セットアップ

**Hermes連携での自動設定**: `~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py services` が下記の
手順をすべて実行する（冪等・`--dry-run` で確認可）。launchd 7件（`sdc.enabled=false` なら6件）の
bootstrap と hermes cron 8件の登録は既存分をスキップする。plist 本文・
cron スケジュールの差分は reconcile する（loaded でも内容が違えば
bootout→bootstrap、schedule 差分は `hermes cron edit`、desired 外の
所有 agent/cron は削除）。実績は `data/service_manifest.json` に記録
され、更新・ロールバックの reconcile 正本になる。
`./install.sh` からも自動で呼ばれる（stage 5）。services は全 wrapper・
plist を `~/.hermes/hermes-agent/venv/bin/python` で起動するよう描画する
ため、このインタプリタが無ければ何も描画せず exit 1 で止まる
（`./install.sh` の再実行で stage 2 が venv を作り直す）。
描画される `__REPO__` は checkout の絶対パスなので、checkout を移動したら
新しい場所で `./install.sh` を再実行する（`docs/guides/INSTALLATION.md` §A-7）。
配置・ロード状態の確認は `mcs_setup.py check`（drift・未ロードを
エラー表示）/ `doctor --probe services`（サービス診断の状態とエラー・警告件数）。
`doctor`単独ではLLM・サービス・認証情報・データを調べず、未確認の範囲は
`not_checked`と表示する。

独立モードの`services`は`~/.mcs/venv/bin/python3`・`~/.mcs/scripts/`で描画し、
単一host serviceを登録する。稼働中はnative hostを強制停止せず、処理完了後の
再起動を要求する。mode切替は旧manifest所有のMCS cron/agentだけを停止し、
停止を検証できなければ新serviceを起動しない。手動登録や共有gatewayは対象外。

**復旧 watchdog（install.sh が別系統で所有）**: `org.mcs.recovery`
は hermes cron に乗らない独立 launchd agent（StartInterval 900、
選択した独立Pythonと検証済みのログhelperを通して `~/.mcs-recovery/mcs_recover.py --if-stale` を起動）。
既定（`/opt/homebrew/bin/python3.14`・`/usr/local/bin/python3.14`・`/usr/bin/python3.14`の順で最初に実行できるもの）も含め、Python 3.14以上とSQLiteのWAL修正を
事前に検証する。必要なら`install.sh --recovery-python /absolute/path/to/python`
または`mcs setup init --recovery-python /absolute/path/to/python`で
`recovery_python`を明示する。更新対象のcheckoutやvenvに依存するPythonは使えない。
gateway死亡・新版破損でも動くことが目的のため、通常のmanifest所有対象とは別系統にする。
`services`は未配置のwatchdogを有効化しない。明示選択と配置済みPythonが異なる場合だけ、
所有・停止状態・ロックを検証して配置を修正する。稼働中や所有を検証できない場合は修正せず終了する。
手動の状態確認は公式wrapperの `mcs recover --status` を使う。
配置済みplistから独立Pythonと、ログhelperを使う場合の配置・保存先を検証し、
確認できなければ停止する。復旧対象の checkout は install.sh が
`~/.mcs-recovery/repo_path` に記録する（無ければ `~/.mcs`）。

配置内容を確認してから適用する場合:

```bash
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py services --dry-run
~/.hermes/hermes-agent/venv/bin/python mcs/ops/mcs_setup.py services
```

（mcs_setup の実行は Python ≥3.14 必須。`/usr/bin/python3` は 3.9 系で動かない —
install.sh が作る venv インタプリタを使う）

配置先パスは shell・XML ごとにエスケープしてテンプレートへ埋め込むため、
空白や記号を含むパスでも上記の生成処理を使う。

残る2件は install.sh が初回配置し、置換規則も異なる:

- `org.mcs.recovery` — `__RECOVERY_PYTHON__`/`__RECOVERY__`/`__DATA__`/`__RUN_LOG_HELPER__` を置換
  （install.sh stage 6、明示したPython選択の差分だけは上記の条件でservicesが修正）
- `ai.mcs.llamaserver` — `__LLAMA_BIN__`/`__MODEL__`/`__HERMES_HOME__`/`__PYTHON__`/`__RUN_LOG_HELPER__`/`__DATA__` を
  置換（install.sh stage 4。実機で hermes 管理の `ai.hermes.llamacpp`
  が既存なら導入自体を skip）

この2件の配置は `install.sh` の該当 stage を使用する（XML エスケープを含む）。

| プレースホルダ | 置換者 | 例 |
|---|---|---|
| `__PYTHON__` | `mcs_setup.py services`・install.sh（LLM） | `/Users/you/.hermes/hermes-agent/venv/bin/python` |
| `__REPO__` | `mcs_setup.py services` | このリポジトリの checkout パス（例 `/Users/you/hermes-mcs`） |
| `__DATA__` | `mcs_setup.py services`・install.sh（LLM/recovery） | データ dir（例 `/Users/you/.mcs/data`） |
| `__RUN_LOG_HELPER__` | `mcs_setup.py services`・install.sh | 復旧ツール dir内の独立ログhelperの絶対パス（計画時は配置予定、実配置時は配置・hashを検証） |
| `__RECOVERY__` | install.sh・mcs_setup services（配置済み監視の修正時） | 復旧ツール dir（`~/.mcs-recovery`） |
| `__RECOVERY_PYTHON__` | install.sh・mcs_setup services | 更新対象から独立した、検証済みPythonの絶対パス |
| `__LLAMA_BIN__` | install.sh | llama-server バイナリ（例 `/opt/homebrew/bin/llama-server`） |
| `__MODEL__` | install.sh | モデル gguf（例 `~/.hermes/models/Qwen3.5-9B-Q4_K_M.gguf`。分割GGUFは先頭ファイル） |
| `__MODEL_NAME__` | install.sh | OpenAI互換APIで公開するモデル别名。量子化を含む承認指纹と一致させる |
| `__MODEL_EXTRA_ARGS__` | install.sh | モデル種別ごとの追加引数。Qwen4ではengramのSSD読出し・内蔵MTP・非thinking向け設定 |
| `__SPEC_TYPE_ARGS__` | install.sh | Qwen4以外は `--spec-type ngram-simple`。Qwen4は `__MODEL_EXTRA_ARGS__` の draft-mtp を使うため行ごと削除 |
| `__HERMES_HOME__` | install.sh | runtime home（Hermesは`~/.hermes`、standaloneは`~/.mcs`） |

> パスを変更した場合は、plist の ProgramArguments と cron wrapper の両方を更新する。
> Hermes モードの定期収集の実行記録は `hermes cron runs` で確認する。

## 3レーン構成

llama-server は `-c 49152 -np 3`（各枠16384 tokens）。`id_slot` は0〜2の
物理枠を示す。JST 08:00〜20:00は新着用に1枠を空け、バックグラウンド処理は
残り2枠を使う。20:00〜08:00は3枠をバックグラウンド処理に使える。
夜間に新着が待ち始めたら、次に空いた枠を優先して割り当てる。実行中の処理は
中断せず、新着の処理中も残り2枠ではバックグラウンド処理を継続する。
全枠でGPUを共有するため、3枠は3倍の処理速度を意味しない。

- `ai.mcs.extract-drainer`: `--all --workers 1 --lane 2 --semantic`
- `ai.mcs.extract-drainer-2`: `--all --workers 1 --lane 3 --semantic`
- `ai.mcs.extract-drainer-night`: `--all --workers 1 --lane 1 --semantic`

前の2本は24時間動き、夜間用workerは昼間にローカルLLMを使う新しい処理を始めない。
意味解析が有効で、要約（`summary_mode`）とループ（`loop_mode`）がともに `off` の間は、
意味解析ジョブを実行しない。抽出結果の品質確認（`extract_qc=annotate`）を有効にすると、
通常は各workerがローカル抽出より先に最大8件の品質確認を始める。
レーン2で抽出を優先する回は、対象の投稿を先に抽出する。
新しく品質確認を始められるのは約300秒間で、開始済みのジョブは各自の予算内で続く。
夜間用workerも昼間はこの品質確認を行える。
バックグラウンドの品質確認がJevの日次上限に達した場合は、得た回答を保存し、次の枠で残りを問い合わせる。
要約かループが有効な場合、通常は抽出後に意味解析か品質確認を1件処理する。
両方が待っている場合は、4件につき1件の割合で品質確認を選ぶ。
抽出を優先するレーン2でも、抽出結果を保存できず、書き込み待ちも残っていないときは別の解析を進める。
ローカルで古い投稿を優先する回は、患者ごとの最終投稿時刻にかかわらず、各区分の中で古い投稿から選ぶ。
意味解析で抽出に枠を譲らずに処理を2回試みると、次はアクティブ患者とアーカイブ済み患者を交互に選ぶ既存の順番を使う。
過去の要約で再評価だけが残り、モデルの呼び出しも処理の進展もなかった場合は、別の処理に枠を譲り、1時間後から再評価の可否を確認する。
空のキューは5秒から最大30秒まで待機間隔を延ばし、既存の再試行予定時刻が近ければ短縮する。処理できる項目があればこの待機を入れない。
クラウドによる患者コンテキスト作成はレーン2が所有する別の子プロセスで進める。
クラウドの応答待ちはローカル枠を占有しない。クラウドがoffのときの患者コンテキスト
作成はレーン3で継続し、対象判定は`patient_context_refresh.run_due`に従う。
クラウドがonのときもレーン3はクラウドの対象でない患者をローカルで処理し、
子プロセスがいない状態をレーンが900秒続けて確認した間はクラウドの対象の患者も引き継ぐ
（クラウドの途中の作業がある資料は待機する）。夜間はレーン1も自分の枠で患者コンテキストを先に処理し、08:00で
打ち切る。同じ患者を2つのworkerが同時に処理しないよう、患者ごとのロックを使う。

各要求は`data/llm_slot_0.lock`〜`llm_slot_2.lock`のうち1つを保持する。
新着の待機は`llm_realtime.lock`、短い割当処理は`llm_schedule.lock`で調整する。
枠を待っている新着は`llm_realtime_waiting.lock`を枠が決まるまで保持し、訪問録音の実行判定は実行中の新着と区別する。
判定は読取専用で、旧workerの排他保持、枠の占有、新着の待ちを分け、確認できない場合は音声処理を保留する。
既存の`llm_turn.lock`は共有保持し、旧workerの排他保持が終わるまで新方式を開始しない。
同じMCS rootを使う新方式の要求同士では、同一物理枠へ同時送信しない。
任意の外部クライアントや別rootまでこの排他で制御できるとはみなさない。

任意のadmission brokerは既定OFFのまま。ONにした場合の受付はAIサーバーの再起動後に
ヘルス監視が開ける（[受付の開閉](../../docs/development/LLM_RUNTIME.md#admissionの一生)）。
ONで有効なepochを持つ場合は、
要求の物理枠をpermitへ記録する。旧形式の枠未記録permitが残る間は全枠を保留し、
新形式の送信結果が不明なpermitはその枠を保留する。期限やPID消失だけでは解放しない。
brokerがOFFのときの通信失敗後の確認・終了判定は従来どおりで、backendに残った要求の
終了証明を新たに得る仕組みではない。実機容量と処理速度は各環境で確認する。

抽出は既存のclaim lease、semantic/QCはジョブ別flockで重複実行を防ぐ。
DB更新時はrun.lockを保持し、LLM・Jevの通信中だけ解放する。通信後はロックを
再取得し、世代・原資料・設定を再検証する。常駐workerの再取得待ちは3秒で、
間に合わない完了結果は次の周回へ持ち越して保存する。原文が変わった分と
claim leaseの残りが2分を切った分は解放して破棄する。長い推論中も10分取込みを継続する。
新着取込みは今回の投稿とarrival-seeded semantic jobを優先する。全抽出を新着扱いにはせず、
時間内に処理できない投稿は既存の保存済みキューへ残す。

`mcs_llm_catchup.sh` は6時間ごとに、失敗から6時間以上たった処理を再試行の対象に戻す。
投稿の編集などで古くなった結果を見直す通常の再処理とは別に、次の3種類を扱う。1回の登録上限は種類ごとに数える。

- 投稿抽出は30件まで。現行版の抽出で試行枠を使い切ったエラー（`attempts` が5以上）が対象。
- 意味解析は20件まで。要約（`summary_mode`）かループ（`loop_mode`）の少なくとも一方が有効な場合に限る。
- 抽出チェックは20件まで。`semantic.extract_qc` が `annotate` で、投稿時刻を確認でき、投稿から60日以内のものに限る。

意味解析と抽出チェックは設定に誤りがなく、`semantic.mode` が `off` 以外のときに限る。
対象は常駐処理が対応するバージョンの失敗ジョブ（`failed`）で、記録が読めないものは除く。
記録の不備（`semantic_payload_invalid`）や処理の打ち切り（`semantic_retired`）が理由のジョブも対象外。

同じ入力の再登録は原則5回まで。意味解析だけは上限に達していても、前回の再登録からモデルなどの
実行世代が変わると、もう1回登録する。実行世代の記録がない旧版の意味解析も初回に限り1回追加で登録する。
LLMの処理をこのcronで起動したりRTへ貸与したりしない。

`local_llm.SLOT_COUNT=3`、`ROLLBACK_SLOT_COUNT=2`。範囲外のid_slotを
送るとunpinned扱いになるため、既存の範囲チェックは維持する。
背景CLIは `--lane 1|2|3` を許可し、旧 `--slot` 指定のworkerは引数エラーで起動しない。サービス同期で旧
`ai.mcs.extract-drainer-rt` を停止・削除し、新ラベルへ置き換える。
サーバの正本は `ai.mcs.llamaserver.plist`。既存の実機ラベルが
`ai.hermes.llamacpp` の場合は、明示適用時にこのテンプレートのLabelを
既存ラベルへ置換して描画し、idleを確認して再ロードする。install.sh は
既存のHermes管理サーバを自動で置き換えない。

## llama-server 再起動ガード

`llamacpp_restart_if_idle.sh` は `/slots` の **`is_processing`** フィールド
を見る。空でないslot一覧と各要素のboolean値を検証し、空・欠落・不正応答は
idleとみなさない。10秒毎・最大15分、単調時計で区切ってidleを待つ。
busyまたは状態不明のまま期限を迎えた場合は、その日の再起動を見送る。
状態確認は`127.0.0.1`へ直接接続し、環境のプロキシ設定とリダイレクトを使わない。
1回の取得は5秒・64KiB以内に制限する。idle確認とkickstartは原子的な操作ではなく、
確認直後に新しい要求が到着する短い競合窓は残る。

`~/.mcs-llm-switch` がある Mac では、再起動の直前に `operation` のロックを取る。モデルの比較・切替・
更新が動いていて5秒待っても空かないとき、ロックを確認できないとき、`restore.json`（途中で止まった比較）か
`pending`（途中で止まった切替）が残っているときは、その日の再起動を見送り、ログに残して exit 0 で終わる。
比較中のサーバーを止めたり、別のモデルを起動したりしないため。見送りが働くのは、この確認を含む版から
描画したスクリプトだけ。wrapper に差分があるときは、比較の前に上の「セットアップ」の `services` で
描画し直す。

kickstart 対象のラベルは機で異なるため、スクリプトが loaded な方を
選ぶ: `ai.hermes.llamacpp`（hermes 管理・実機）を先に試し、
未ロードなら `ai.mcs.llamaserver`（repo テンプレート由来）に fallback。
どちらもロードされていなければ（`--no-llm`・自前サーバ運用）再起動を
skip してログに記録し exit 0 — 日次 cron の失敗にはしない。
`launchctl kickstart -k` が失敗した場合はその終了コードで非 0 終了し、
失敗行を出力する。

kickstart は読み込み済みの古い定義のまま再起動する。install.sh が稼働中の
`ai.mcs.llamaserver` を止めずに plist を更新した場合は `data/.llama-reload-pending`
（本人所有・単一リンク・他者書込み不可のものだけを信用する）が残る。この記録がある
ときは、idle を確認した後に kickstart の代わりに bootout と bootstrap で新しい定義を
読み込み、成功したら記録を消す。bootstrap は bootout したジョブが launchd から外れるのを
最大300秒待ってから行う。送った bootout は取り消せないため、300秒たっても外れなければ記録を残して
非 0 終了する。このとき launchd が後から取り外しを終えると、AI サーバーは古い定義で動き続けるのではなく
停止したままになり、次回の実行（または install.sh の再実行）で読み込まれるまで応答しない。
bootstrap に失敗した場合も記録を残して非 0 終了する。次回の実行でジョブが読み込まれて
いなければ、記録があるときに plist から bootstrap し直す。ただし `ai.hermes.llamacpp.plist` がある環境では行わない。
新しい plist の `--alias` が稼働中の `/v1/models` の id と一致しないとき（モデルが変わるとき、
または確認できないとき）は読み込み直さず、記録を残して従来どおり kickstart する。設定の
`local_llm.model` を稼働モデルにそろえるのは install.sh だけなので、モデルの変更は
install.sh の再実行で反映する。

## ollama（embedding）

`OLLAMA_KEEP_ALIVE=2m` を ollama の LaunchAgent plist に設定し、
embedding model の常駐を防ぐ。llama-server の decode 競合緩和。
