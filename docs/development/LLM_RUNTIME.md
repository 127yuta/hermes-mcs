# 推論経路と処理結果の所有者

この文書は開発候補のコードにある推論経路、状態と保存の境界を説明します。
実機の稼働状態や生成品質を保証する文書ではありません。情報の送信先と許可は
[SECURITY](../../SECURITY.md)、配置と起動引数は
[スケジューリング構成](../../deployment/launchagents/README.md#3レーン構成)、
評価の受入は[意味解析の評価](../specs/semantic-evaluation.md)と
[封印候補の昇格](../specs/SEALED_CANDIDATE_EVALUATION.md)が正本です。

## 呼出しから保存まで

| 処理 | 呼出し・入力の所有者 | 検証・保存の所有者 |
|---|---|---|
| 投稿の構造化抽出 | [extract_llm](../../mcs/extract/llm/extract_llm.py)の互換入口から[extract_llm_prepare](../../mcs/extract/llm/extract_llm_prepare.py)・[extract_llm_context](../../mcs/extract/llm/extract_llm_context.py)が原文、ルールのヒント、必要な参考文脈を構成 | [extract_validation](../../mcs/extract/llm/extract_validation.py)がschemaと原文根拠を検証し、[extract_quality](../../mcs/extract/llm/extract_quality.py)が修復・置換の可否を判断。claim・lease・失敗記録は[extract_llm_errors](../../mcs/extract/llm/extract_llm_errors.py)、carryは[extract_llm_carry](../../mcs/extract/llm/extract_llm_carry.py)、checkpoint・artifact保存は[extract_llm_store](../../mcs/extract/llm/extract_llm_store.py)で、[extract_llm_runner](../../mcs/extract/llm/extract_llm_runner.py)が1回の処理を統括 |
| 意味解析・修復 | [semantic_extraction](../../mcs/semantic/semantic_extraction.py)等が入力を構成し、[semantic_transport](../../mcs/semantic/semantic_transport.py)が形式probeと通信状態を所有 | [semantic_drain](../../mcs/semantic/semantic_drain.py)がjobのclaim・予算・保存・公開を統括。QCと候補承認は別の契約 |
| 患者コンテキスト作成 | [patient_context_refresh](../../mcs/patients/patient_context_refresh.py)が一患者の根拠と差分を選択 | 同moduleがsource/config/scanの現行性を保存直前に再確認し、患者単位のartifactを原子的に置換 |
| 推論版と全件再処理 | [inference_version](../../mcs/core/inference_version.py)が推論版を定義し、既存workerが保存済み対象を有限件ずつ列挙 | [semantic_drain](../../mcs/semantic/semantic_drain.py)が既存の予約・進捗で各段階の現行性を確認。原文消失や保留を成功へ変換しない |
| 時系列と現在状態の投影 | [patient_context_projection](../../mcs/patients/patient_context_projection.py)が根拠付きfactと依存喪失の記録を受け取る | 通信・DB書込みを行わない判断処理。保存と公開はcontext刷新・rollupの各所有者が行う |
| 根拠が失われた場合の保全 | [inference_dependency_loss](../../mcs/core/inference_dependency_loss.py)が原文・派生物の破棄前に依存を捕捉 | 呼出元の既存transactionで、本文・引用・用量を含まない記録を保存。読取りでは現在状態への誤昇格を防ぎ、削除された原典の代わりに使わない |
| 任意の意味チェック・抽出監査 | [semantic_jev](../../mcs/semantic/semantic_jev.py)が固定Jevモデルの通信・応答契約を定め、[semantic_local_jev](../../mcs/semantic/semantic_local_jev.py)が同じ設問と応答検証をローカルで扱う | drainのscope・予算・pause・回路と、各評価/QCの根拠検証を通して結果を保存。外部Jev固有の認証・日次予算・回路はTypeSafeへの送信にだけ適用する |

共通のローカル通信は[local_llm](../../mcs/llm/transport/local_llm.py)、
短命子プロセスによるHTTPの期限・kill/reap・環境隔離・応答上限は
[bounded_http](../../mcs/core/bounded_http.py)が所有します。
借用したDBを通信層がcloseしたり、推論成功だけで公開済みにしたりしません。

[推論v1.0のルールと再処理契約](../specs/inference-engine-v1.md)は独立した開発候補の仕様です。合成検証、実生成の評価、全対象の再処理、公開の受入を分けて管理します。

再処理の進捗は既存の`semantic_sched`に保存します。`source_epoch`は原典・権限、`analysis_epoch`は採用した解析・患者要約・集約の証拠、`job_state_epoch`は実際のjob状態遷移を追跡します。最後の値は待機の再確認に使い、推論の意味、試行回数、通知資格を変更する世代にはしません。状態変更と値の更新は同じtransactionで行います。

走査中は上限IDとcursorを保持し、新着や解析の採用ごとに先頭へ戻しません。後続の対象は次の有限範囲で処理します。同じ入力で評価済みのjobは、患者全体の完了証拠が不足するだけで再投入しません。入力と進捗が同じ待機中は全件を再走査せず、保留・停止・失敗・復元不能な根拠の不足を理由別に保持します。新着が無限に続く条件で全体完了を保証するものではありません。

## レーンとadmissionは別の契約

レーン1/2/3は`local_llm.LANES`のwire `id_slot` 0/1/2です。
背景レーン2/3は枠ごとのロック（`llm_slot_<番号>.lock`）を持ち、並行して動きます。1つのturn lockで交代するのは、`MCS_LLM_SCHEDULE_DIR`を使わず`MCS_LLM_TURN_LOCK`を設定した従来の呼出元だけです。処理順、plistとwrapperの正本は
[3レーン構成](../../deployment/launchagents/README.md#3レーン構成)を参照してください。

共有brokerは `config.json` の `local_llm.admission: true`（または従来の環境変数 `MCS_LLM_ADMISSION`）によるopt-inです。
既定は無効です。有効にした後の受付の開閉は[admissionの一生](#admissionの一生)のとおりです。
[llm_admission.DEFAULT_ROUTES](../../mcs/llm/admission/llm_admission.py)では、MCSのextract・semantic・患者コンテキスト・QC・benchは
`BACKLOG`、Hermes対話等は`RT`へ束縛されます。レーン1という名前からbrokerの`RT`や有効状態を推測しません。
送信後のtimeoutや`unknown`はbackendの終了証拠と区別し、permitを無条件に再利用しません。

### admissionの一生

受付の状態は、専用のSQLite（既定は`data/llm_admission.db`）に世代番号（epoch）と`open`・`closed`で保存します。`open`以外の間、admissionを使う呼出しはローカルLLMへ送らず、`epoch_closed`で待機します。

| 段階 | 起きること | 担当 |
|---|---|---|
| 作る | 最初にbrokerを開いたプロセスが、epoch 1を`closed`で作る | `llm_admission.Broker` |
| 開ける | 下の条件をすべて確かめてから`open`にする | [llm_admission_opener](../../mcs/llm/admission/llm_admission_opener.py)だけ |
| 引き継ぐ | ほかのプロセスがbrokerを開いている間に起動したプロセスは、同じepochに加わる。誰も開いておらず、未完了のpermitもなければ、`open`のまま次の起動へ引き継ぐ | `llm_admission.Broker` |
| 引き継がない | `open`でも、開けた後にpermitなしの送信があったとき、または開けた後に別の受付DBへ切り替えたとき（元に戻した場合を含む）は、epochを1つ進めて`closed`にする | `llm_admission.Broker` |
| 閉じる | 誰も開いていない状態からの起動で未完了のpermitが見つかったとき、または送信していない証拠のない`owner_dead`の記録が見つかったときに、epochを1つ進めて`closed`にする。古いepochのpermitは無効になる | `llm_admission.Broker` |

開ける主体はヘルス監視（`health_watch.py --send`、5分ごと）の1つだけです。Hermesのcronとlaunchdの両方から起動されますが、`data/health_watch.lock`を取れた1つだけが実行します。受付がすでに開いていれば何もしません。

`open_epoch`に渡す`verify_empty`は、次をすべて確かめます。1つでも確かめられなければ開けず、次の回に最初から確かめ直します。

1. 受付を閉じた時刻が記録されている。
2. 接続先がこの端末の中（loopback）にある。
3. 接続先のポートで待ち受けているプロセスを`lsof`で特定でき、そのすべての起動時刻が、受付を閉じた時刻より後である。閉じる前に受け付けられた要求は、以前のサーバーのプロセスと一緒に終わっている。
4. `/slots`で全枠が空いている。空きの観測だけでは、待ち行列に要求が残っていないことの証拠にならないため、3の代わりにはしない。

`lsof`がない環境では3を確かめられないため、受付は開きません（理由は`server_not_observed`）。

閉じた後も、以前の送信元が遅れて送る可能性がある場合は、3の比較に使う時刻を`LEASE_S`（1800秒）遅らせます。対象は無効にしたpermitの持ち主が動いている可能性がある場合と、admissionを有効にした直後（無効から戻した場合を含む）、受付DBを切り替えた直後です。有効にする前にpermitを取らずに行った送信が残っていることがあります。以前のバージョンが作った記録も、有効にした直後と同じに扱います。

無効だった間の送信は、受付DBではなく`data/`の固定のファイルで判断します。ヘルス監視が無効の期間を観測していなくても、独自の受付DB（`MCS_LLM_ADMISSION`のパス）が設定から見えなくなっていても使えます。

- `llm_direct_send.marker`: permitを取らない生成要求の直前に、`local_llm.chat`が更新時刻を記録します。admissionが無効でも記録します。時刻の読取りと書込みは、openerが確認の開始時刻を取る操作と同じファイルロックで順序を決めます。確認で見えなかった送信は、開始時刻より後の記録になります。
- `llm_admission_store.json`: 使用中の受付DBのパスと、使い始めた時刻です。openerが受付を確かめる前に、対象が変わったときと、記録か送信の印が欠けたときに書き換えます。使い始めた時刻はヘルス監視が記録した時刻なので、設定の変更から最大で監視1回分遅れます。

brokerは枠を渡す前に毎回この2つを確かめます。どちらかがない場合と読み取れない場合も引き継ぎません。openerが2つを作り直しますが、使い始めた時刻も新しくなるため、以前の`open`は引き継がれません。

受付DBを切り替えると、以前の受付DBはその時点で枠を渡さなくなります。以前の受付DBが渡したpermitの要求が残っている可能性があるので、新しい受付DBがすでに`closed`でも、使い始めた時刻から`LEASE_S`が過ぎた後にAIサーバーが起動し直されるまで開けません。

| 起きたこと | 扱い |
|---|---|
| 開け損ねた | `closed`のまま残り、理由のコードを`data/health_watch_status.json`の`llm_admission`へ記録する |
| 二重に開けようとした | 開いていれば確認もせず終わる。`open_epoch`を重ねて呼んでもpermitは消えないため、枠は増えない |
| 確認中にepochが変わった | 確認の結果を使わず、開けない |
| 開ける主体が途中で落ちた | 開ける更新は1つのtransactionなので、`open`か`closed`のどちらかになる。`closed`なら次の回に確かめ直す |

有効にした直後と、受付が閉じた後は、AIサーバーが起動し直されるまでローカルの推論が待機します。毎日4時の再起動（`llamacpp_restart_if_idle.sh`）が済めば、次のヘルス監視で開きます。openerはAIサーバーを再起動しません。`mcs_setup.py check`は、有効なのに受付が開いていないときだけエラーにします。この状態は稼働中に変わるため、更新後の確認では新しいエラーに数えません。

次の点は確かめられません。

- brokerを通さない呼出し（ほかのアプリなど）の要求。4で処理中のものは分かりますが、待ち行列は分かりません。
- 無効の間に始まった呼出しが、有効に戻した後で送るまでの間。送った時点で受付は閉じますが、その前に渡した枠とは重なることがあります。
- `llm_direct_send.marker`を書けなかった送信。記録の失敗では推論を止めません。
- 端末の時計を戻した場合の前後関係。サーバーの起動時刻が現在より未来なら開けませんが、それ以外の戻りは検出できません。時計が未来にずれた状態で記録した使い始めの時刻は、時計を直した後も残るため、その時刻と`LEASE_S`が過ぎるまで開けません。

環境変数`MCS_LLM_ADMISSION`だけで有効にする場合は、ヘルス監視のプロセスにも同じ値が必要です。`config.json`での設定なら全プロセスに効きます。

## 生成と再試行の上限

以下はコードの既定値であり、各呼出しはjob全体の残予算でも制限されます。

| 呼出し | timeout | 出力上限 | 正本 |
|---|---|---|---|
| 投稿抽出の単発 | 300秒 | 1600 tokens | `extract_llm.TIMEOUT / MAX_TOKENS` |
| semanticの通常呼出し | 600秒 | 4096 tokens | `semantic_transport.LLM_TIMEOUT / LLM_MAX_TOKENS` |
| 患者コンテキストの一呼出し | 300秒 | 1600 tokens | `patient_context_refresh.CALL_SECONDS`と呼出し引数 |

モデル・endpointは呼出元の設定と`local_llm.resolve()`から解決します。
`temperature=0`だけで実生成が完全に決定的になるとは扱いません。
長文は全区間をchunkで処理し、参考contextを原文evidenceへ付け替えません。

投稿抽出と患者コンテキストの形式probe・降格経路は`json_schema → json_object → plain`です。semanticは`json_object → plain`ですが、
要約の呼出しだけはprobeをせずに`json_schema`から始めます。形式を下げるのは、サーバーが形式を拒否したときだけです。
文脈長の超過（`context_overflow`）では形式を下げず、再送もしません。probeのbusyは形式拒否として記憶せず、
5xxを含むprobeの`plain`もその呼出しだけに使います。
投稿抽出の`--batch`既定は0（単発）です。明示した`--batch K`では条件を満たす入力をまとめますが、
各itemの原文照合を省かず、欠落や無効itemは既存の残予算内で単発処理します。
schemaの正本は[extract_schema](../../mcs/extract/llm/extract_schema.py)です。

修復・再抽出は品質判断と回数・残予算の上限を持ちます。原文が裏付ける否定や他者情報を
失う置換は`held_prior`で止めます。この保留は、抽出世代・患者コンテキスト版・推論エンジン版か、手で上げる `extract_llm_source_contract.HOLD_EPOCH` が変わると解除され、それ以外の更新では残ります。抽出結果を決める実装（`_HOLD_SOURCES`）を変更したときは、保留した投稿の結果が変わり得る場合だけ `HOLD_EPOCH` を上げます（`tests/extract/test_attachment_contract_generation.py` が変更ごとに判断を求めます）。保存ロック待ちの完成結果はclaimと世代へ束縛して保持し、
原文変更・lease喪失時は解放します。患者コンテキストは終日処理で、JST 00:00が作業日の境界です。日付をまたぐ処理も単位の期限内で継続します。

## Jevと評価の境界

通常の意味チェックと監査は、`semantic.mode` と対象範囲の条件を満たす場合に行います。`semantic.mode` と `semantic.judge` を両方省略すると、利用できるJevキーがあればJev、なければこのMacで判定します。`semantic.mode` だけを指定した場合の判定先はJevです。`semantic.mode=off` では意味解析を停止します。

`semantic.judge` を明示した場合はその判定先を使います。Jevへの送信には認証・施設の確認・日次予算などの条件もあります。自動選択または `semantic.judge=local` でこのMacが判定するときは、ローカルLLMが同じ形式の設問と応答検証を使い、TypeSafeには送りません。この場合、意味解析の未処理分と要約をAnthropicやOpenAIへ新たに送ることもありません。実モデルでのJevとの同等性は未確認です。

### 監査後の再抽出

- `semantic.extract_qc="annotate"`は抽出結果へ注記し、裏付け不足等の1回目の再抽出をローカルで1回行います。再監査でも指摘が残る投稿は、処理先に関係ない共通の段で2回目を行い、`meta.qc_fix.attempt`へ`2`を記録します（記録のない既存の`qc_fix`は1回目として扱います）。ローカルの2回目が失敗した場合も`attempt:2`・`applied:false`を記録して確定します。
- 2回目をクラウドへ送れるのは、保存済み投稿の再抽出をクラウドへ送れる間（`reextract_backlog_until` と費用上限の条件）に、既存の`reextract`経路の送信条件（費用上限・停止・施設の確認・scope・履歴範囲・`held_prior`・QCの60日範囲）を満たす場合だけです。上限はAPI要求ではなく本文（`content_hash`）1つにつき1回で、chunkと修正要求も含みます。通常の再抽出でクラウドへ送った本文はローカルで行います。現在の世代で`qc_fix`を持つ投稿は通常の再抽出として送りません（人の報告と世代更新の再抽出は対象外）。投稿者名等だけのsource更新は本文を変えないので再送しません。
- 有料の要求ごとに、送信予約と同じtransactionで`extract_cloud_attempt_v1`を記録し、条件・本文hash・QCの60日範囲・契約のどれかが合わなければ予約ごと取り消します。記録は監査の指摘内容のdigestも束縛し、指摘内容が変わった回は送らずに閉じて確認候補にします。採用・保留は抽出の書込みと同じtransactionで閉じ、記録は会計の保存期間と無関係に残します。送信済み・結果不明の要求は再送せず、修正要求の二重払いもしません。
- クラウドでの2回目の再抽出が送信後に失敗した投稿は、確認候補に追加します。ローカルでは再実行しません。`PROJECT_ID` を対象患者のMCSプロジェクトIDに置き換えると、導入先で `"$PY" mcs/views/mcs_view.py qc --project PROJECT_ID --needs-confirmation` から確認候補を調べられます。`PY` には導入時に選択したMCS用Pythonの絶対パスを指定します。
- 送信先とprofileの契約は`cloud_profile_contract.route_contract`、再開・送信の可否は`cloud_profile_contract.resolve_contract`だけが決めます。`waiting`は送らずに待ち、`gone`（設定・確認記録・鍵が契約を提供しなくなった）は回を閉じて確認候補にします。

条件の詳細は[extract_llm_engine](../../mcs/extract/llm/extract_llm_engine.py)と`cloud_profile_contract`・`cloud_usage_record`の実装、関係するテストが正本です。

### 送信先の切替と保存済み応答

`provider: auto`で選んだ送信先が認証・支払いで停止している（`cloud_provider_stop`）か、アカウント全体の停止とみて一時停止している（`failure_class:"account_suspected"`）ときだけ、`provider_order`の他の送信先から最初に`usable`な契約を選びます。中立のcircuit・停止スイッチ・上限では切り替えません。
保存済みの成功応答は、応答した送信先の契約（modelとeffort、`cloud_profile_contract.answer_current`）が変わったときだけ再処理します。順序・停止・切替だけでは再処理しません。支払済みで保存前の応答はscopeが完全に一致するときだけ回収し、二重払いや予算の迂回はしません。患者コンテキストは実際の送信先を`sent_provider`に残し、署名と再作成の判定を変えません。

### Jevのモデル

既定の外部Jevモデルは`semantic_jev.default_model()`（現在`jev-1.14.0`）で、応答モデル不一致を拒否します。使うモデルは`semantic_jev.resolve_model`が`semantic.model`から1か所で決め、要求・`policy_fingerprint`・`candidate_fingerprint`・成果物と利用記録が同じ値を使います。`semantic_jev.JEV_MODEL`は既定のモデルではありません。入力の指紋（`bundle_fingerprint`）・患者資料の質問キー・品質確認コードが以前から含めている固定の名前（`jev-1.14.0`）です。使うモデルはこれらとは別に`policy_fingerprint`が区別するため、既定を変えても、同じモデルを使い続ける環境では保存済みの結果・承認・品質確認の合格は変わりません。一方、`semantic.model`を設定していない環境は既定を変えると`policy_fingerprint`が変わり、確認済みの結果が使えなくなります。そのため既定を上げるときは、既存の環境を更新前の既定に固定する移行と一緒に行います。それまで`jev-1.16.0`などの新しい版は、Jevが要求を受け付ける状態で`mcs_setup.py jev-model --to jev-1.16.0 --confirm-human --reason`により切り替えて使います（合成データの確認に合格したときだけ切り替わります）。`semantic.judge=local`の識別値は外部Jevの成果物と混ぜません。
`semantic.model`がない・既定と同じ・以前の版の固定ID（`JEV_RETIRED_PINS`）なら既定を、別の固定版ID（`jev-X.Y.Z`）ならその版を使い、別名や形式の違うIDは設定誤りとして意味解析を止めます。モデルは自動で切り替えません（AT-064）。`mcs_setup.py check`は外部Jevの設定で1日1回までモデル一覧を取得し（日次上限に数えます）、新しい固定版を「情報」に出すだけです。切替は`mcs_setup.py jev-model --to <版> --confirm-human --reason`だけで、合成データの検出確認に合格したときに承認記録`ops.jev_model_set`を先にcommitしてから設定を保存します。`fact_source=canonical`の間は切り替えません。切り替えると`policy_fingerprint`が変わり、完了済みの意味解析が新しいモデルで再投入されます。

429/5xx/transportのretryはjobの残予算内、401/403はretryしません。

評価CLIには、通常のmodeとは別に実LLM/Jevを呼ぶ入口もあります。
Jevの実通信は手動評価・モデル一覧の取得・再試行も同じ日次上限へ数えます。
キーによる自動有効化と上限の設定は[Jev・Anthropic・OpenAIの設定](../guides/CLOUD_LLM.md)を参照してください。
`eval/`や`local_only`という名前だけでofflineとは判断せず、引数と呼出先を確認してください。
`extract_bench --mock-ok`はfixtureとvalidatorの整合検査であり、実生成の精度や速度の証明ではありません。
通常テストは[隔離runner](DEVELOPMENT.md#検証)で合成DB・通信スタブを使います。
実推論の比較には、別途許可された専用環境と固定入力が必要です。

## 保存結果の比較

通常の再処理で初めて結果を置き換えるとき、[inference_baseline](../../mcs/core/ledger/inference_baseline.py) が置き換え前の結果を同じDBに保管します。
対象は投稿の抽出結果、公開済みの患者要約、原典ごと・処理先ごとに完了した走査結果と、分割した原典の各区間です。
原典の走査結果に照合の状態（合格、保留など）だけを書き加えるときは保管せず、別の結果に置き換えるときと、処理の失敗を記録するときに保管します。
最初の置き換えと保管は同じトランザクションで行い、分割した区間は全ての部分をまとめて残します。
その後も、比較の基準は最初の記録です。公開済みの概況、確定した走査や区間をさらに置き換える場合は、比較用の初版と分け、置換直前の内容を原本IDごとに一度だけ履歴に残します。元のメタデータ、モデル、本文、患者と原典の対応を照合し、同じトランザクション内で退避を確認できなければ置換を取り消します。

投稿の抽出世代が変わったときは、更新直前の抽出結果も残します。最初の記録と違う場合だけ、投稿の編集や抽出結果の置き換えと同じトランザクションで別に保管します。
同じ抽出世代でも、採用した内容や契約が変わる場合は、置換前の抽出を履歴に残します。内容と契約が同じ書き直しでは追加しません。比較用の初版や履歴は、現行の検索結果、通知、AIへの入力、利用額に含めません。

保管した分だけDBとその複製の容量が増えます。保管分の行の時刻は保管した時刻で、元の結果の保存時刻は付随情報の中に残します。照合の状態を書き加えた走査結果では、保存時刻は最後に書き加えた時点です。

保管分は現在の表示、生成件数、次の推論の入力に使いません。推論版、承認条件、保留の解除条件も変わりません。
人が患者コンテキストの初期化を承認すると、要約と原典の保管分も初期化の対象になります。投稿から抽出した結果の保管分は残ります。
初期化を予定している場合は、更新後にプレビューを取り直して対象を確認してください。

[clinical_comparison](../../mcs/extract/eval/clinical_comparison.py) は、発行済みのスナップショットを読み取り専用で開き、投稿の抽出結果を原文と照合します。
開発環境で `SNAPSHOT` に対象ファイルのパスを設定し、リポジトリのルートで実行します。原本DBへの切り替え、モデルの呼び出し、外部送信、結果の採用や書き換えは行いません。

```sh
python3.14 -IB mcs/extract/eval/clinical_comparison.py --snapshot "$SNAPSHOT"
```

投稿日時を絞るには `--since` と `--until` を指定します。日付は日本時間の午前0時で、終了日は含みません。
集計には通常の閲覧条件を使います。現行表示が投影結果の場合、その背後にある別の抽出結果を評価しません。

- `coverage` では対象の投稿数（`eligible`）、原文と照合した数（`reviewed`）、同じ原文の旧結果とも比較できた数（`paired`）を区別します。旧結果だけを読めないときも現行結果の照合は続けます。
- `routes` と `reasons` は測定値、薬の変更、依頼などの照合結果と理由を項目ごとに数えます。処理先を特定できない場合は `unknown` に分け、保存内容と照合できない記録は対象から外します。
- `uncovered_cues` は薬に関する語が対応する抽出欄に一つも見当たらなかった投稿を、語の分類ごとに数えます。見落としの候補を探すための指標です。
- `differences` と `changed_attributes` で、旧結果から失われた項目や変わった条件などを数えます。差が出た投稿があれば `coverage.messages_with_differences` にその件数が入ります。
  旧結果に同じ内容の項目が複数あり、現行の結果で件数が減った場合、減った分は `duplicate` に数えます。検証済みの項目と未検証の項目は別の内容として扱います。同じ内容が1件も残っていなければ、1件を `missing` か `changed` などに数えます。
  旧結果の項目を保持する現行の項目が1件もなく、対応先の候補を1組に絞れない場合は `unretained` に数えます。例えば、旧結果の2件と現行の1件で条件がどれも違う場合です。変わった条件は特定しませんが、差が出た投稿には含めます。
  旧結果の項目を保持する現行の項目はあるものの、別の旧項目にも対応し、ほかの候補も残る場合は `ambiguous` に数えます。
  `duplicate`、`ambiguous`、引用箇所を特定できない `unbound` だけの投稿は、`coverage.messages_with_differences` に入りません。
  `ambiguous` では、旧結果の項目が実際に失われた可能性も残ります。件数があれば、差がないとは判断できません。現行の推論版で作られていない保管分は照合せず、`unverified_baseline` に数えます。

原文はUTF-8で20,000バイト、結果本文と付随情報はそれぞれ1,000,000バイト、照合する記載は結果ごとに128件までです。
上限を超える結果や根拠を確認できない記録は、正常に比較できた件数に含めません。出力は決められた項目名と件数に限ります。
この集計だけでは医学的な正しさやモデル間の精度差は分かりません。

## 変更時の確認先

schema・prompt・検証・品質・意味判定の実装を動かす場合は、
`extract_llm._LOADED_SOURCE_DIGESTS`と`semantic_candidate`の定義module収集の両方を確認します。
読み込んだソースの照合と、承認対象の候補指紋は別に管理します。実装の移動だけで候補指紋が変わるとは限りません。
候補指紋には判定に使う定数、設定、モデル、各種の版などが入ります。コードの変更で解釈が変わる場合は
`MEANING_CONTRACT_VERSION` を更新し、既存候補の承認を見直します。
hashを固定して通す方法や、単なる再exportで変更検知から外す方法は使いません。

測定値は観測できた範囲だけを扱います。`probe_runs`は形式検出処理の巡回数で、HTTP要求数ではありません。
`cache_hit_ratio`は両fieldを観測した呼出しの`Σcache_n / (Σcache_n + Σprompt_n)`で、欠測はnullです。
非streaming経路のTTFTや、取得していないtoken数を推定値で埋めません。

`local_llm.bounded_request`は、ローカルLLMへの生成要求（`messages`を持つPOST）を受けるたびに、`event=local_llm_call`の1行JSONを`mcs.log`へ記録します。
項目は`ts`・`route`（呼出し元の固定名）・`seconds`・`status`・`prompt_n`・`cache_n`・`predicted_n`・`prompt_ms`・`predicted_ms`・`finish_reason`、要求の形を表す`cap`（出力上限）・`fmt`（応答形式）・`schema`（schemaの固定名）・`prompt_chars`（入力の文字数）・`slot`・`slot_ctx`（1枠の文脈長）です。出力上限で止まった応答には`repeat_ratio`（繰返しの割合）、失敗時には`error`が加わります。本文・プロンプト・モデル出力は含みません。
`error`は`not_sent`（期限切れで送っていない）・`unreachable`（接続の拒否）・`invalid`（送る前の検証で拒否）・`transport`（それ以外の通信の失敗）を区別し、失敗した呼出しのtoken数と`prompt_ms`・`predicted_ms`はnullです。
`/slots`・`/models`の確認は生成ではないので記録しません。
保存済みのログは`python3 mcs/ops/llm_call_report.py <ログ> [--json]`で集計できます。routeごとの件数・分位点・`cache_hit_ratio`と、抽出passの修復率を数値と固定コードだけで出し、固定名以外のrouteは`other`にまとめます。

## 在宅台帳のローカル推論（#1428）

台帳の入口は `homecare_inference.ask` です。すべての用途が既定で無効です。
画面の要求を処理するスレッドからは呼びません。短命の子プロセスで動かす方式を用意し、
採用の判断は新着の抽出への影響と待ち時間を測った後に行います。

子は設定と評価報告を照合し直し、`mcs.homecare`（背景）で書式を指定して1回だけ送ります。
引数には資料を入れず、標準入力で依頼全体を16,384バイトまで渡します。
用途ごとに、資料を JSON にした文字数と出力トークン数に上限を設けます。
枠の待ちは最長20秒で、固定の指示を含む送信に必要な見積もりと合わせて180秒を超える入力は
`too_long`、枠が取れないときは `busy` を返します。夜も枠0と最後の空き枠は取りません。
取消し時は結果を捨てます。送信後に受付の枠が残るのを避けるため、
親が子のプロセスグループを停止するのは期限を30秒過ぎても終了しないときです。
