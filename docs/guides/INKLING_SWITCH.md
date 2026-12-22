# MacでQwenとInklingを交互に使う（試験機能）

対象は同一ユーザーの gui launchd に登録した ai.mcs.llamaserver または
ai.hermes.llamacpp の一方だけ。元のplistは ~/Library/LaunchAgents に置き、
専用のプロセスグループで 127.0.0.1:8080 のみを待受する構成に限定する。
他のポート・別ユーザー・独立したサーバーや自動再起動ツールは制御対象外。
切替対応版を全ワーカーに反映してから使う。更新・復旧処理とは同時実行しない。
事前に機密情報のないテスト環境で確認する。

## 取得前

リポジトリ直下で次を実行する。plan は空き容量を確認するだけで取得しない。

```sh
switcher=mcs/llm/transport/llm_switch.py
python3 "$switcher" status
python3 "$switcher" plan
# 外付けの場合は実際の保存先を指定
python3 "$switcher" plan --volume /Volumes/Models
```

初回はモデル一式約11.7 GB、最大ファイルの一時コピー10.5 GB、余裕5 GiBを
見積もる。エンジンや別キャッシュは別途必要。外付けの場合、Strataの保存先と
ダウンロード用キャッシュも容量を確保したボリュームへ明示的に設定する。
plan は保存先を変更しない。既存のQwenやキャッシュは削除しない。

## 一度だけ準備

事前導入したStrataで `strata launch --plan --family inkling-2-mini --model SQ-10`
を確認する。既存サーバーと同時起動しないよう、起動を伴わない方法で取得した
ローカルの実行プロファイルとエンジンを使う。初期設定で起動が必要なら別の
検証環境で準備する。プロファイルはテキスト専用、16,384以上の文脈、1並列、
ループバック限定、共有・外部ツール・MCP・リクエスト保存・ブラウザ起動・
遅延ロード無効とする。jsonschema をStrata側で有効にする。Strataの
JSON制約は生成後検証。実データ利用前に合成例で抽出精度と失敗時の扱いを確認する。

`mkdir -p -m 700 ~/.mcs-llm-switch` の後、同ディレクトリの profile.json に
次の形式で記入する。パスは実際の絶対パス、モデルIDはそれぞれの /v1/models
の data[0].id に合わせる。下記は例。設定と実ファイルの対応は運用者が確認する。

```json
{
  "label": "ai.mcs.llamaserver",
  "qwen": "Qwen3.5-9B",
  "inkling": "Inkling-2-Mini-SQ-10",
  "strata": "/opt/homebrew/bin/strata",
  "config": "/Volumes/Models/strata-inkling.json",
  "weights": "/Volumes/Models/Inkling-2-Mini-SQ-10.strata",
  "draft": "/Volumes/Models/draft.strata"
}
```

## 切替と復旧

```sh
python3 "$switcher" check
python3 "$switcher" inkling
python3 "$switcher" status
python3 "$switcher" qwen
```

check はファイル、空き容量、Strataの起動計画を確認する。切替では既存の
plistを編集せず同じ登録名を再利用する。処理中・登録競合時は時間を置いて再試行。
旧プロセスグループの解放を最大45秒、起動後のモデルIDと /slots の確認を最大
150秒待つ。再ロード中は一時停止する。Inkling時は同時送信を1件に限定し、
競合時はbusyを返す。送信した要求が時間切れや通信断で終わったときは、サーバーの空きを
確認できるまで（上限2秒。応答がなければ最長で約6秒）次の要求と切替にもbusyを返す。
Qwenのスロット方式や保存済み設定は変えない。
ログインし直すと元のplistが使われる。更新・アンインストール前には qwen に戻す。

復旧に失敗した場合や中断時は pending で送信を止める。status で確認し、
残存プロセスとポートの解放を確認して qwen を再実行する。所有者不明・応答不能の
ジョブは強制終了しない。元のplistを使う既存の復旧手順でQwenを復帰させた後に
qwen で確認する。マーカーだけを手動削除しない。

## 承認と再ログイン

既存Qwenの解釈規則・意味契約は維持。InklingのモデルIDは別の候補指紋になる。
Inklingでcanonicalを使う場合は別途評価・承認が必要。
選択モデルも指紋に含む。再ログイン後は元のジョブと選択記録が異なる場合があるため、
qwen で再同期するまで送信を保留する。profile.json の qwen はMCSの設定値とも一致させる。

## 合成ケースの比較

実機での評価専用。既存の extract_bench が承認済み合成入力だけを受け付ける。
他の処理が走らない検証用環境で同一リビジョンを使う。サービス切替は手動。
比較コマンド自体は取得・切替を行わない。新規ディレクトリを指定し、既存レポートは上書きしない。

```sh
bench=scripts/evaluation/compare_local_backends.py
run_dir=$(mktemp -d)
python3 "$switcher" qwen &&
python3 "$bench" qwen "$run_dir" &&
python3 "$switcher" inkling &&
python3 "$bench" inkling "$run_dir"
python3 "$switcher" qwen
python3 "$bench" compare "$run_dir" --publish
```

通常・安全履歴の2コーパスを個別集計。比較時の終了値1は要レビュー。
エラー、Inklingの禁止事項違反、症例別の見逃し・誤検出等の増加を確認する。
server_rss_kib はサーバーのプロセスグループの開始前後のRSS合計で、
共有ページの重複を含みうる。GPU使用量、ピーク、スワップ量を示さない。
同じモデルや条件の異なる結果を比較しない。比較成功だけでは本番移行を承認しない。

## ケアボード → 操作者と設定 → ローカルAI

「事業所の設定」の「ローカルAIを開く」からも直接移動できます。従来の「システムの状態」からも利用できます。

画面切替は既定で無効。profile.json のトップレベルに `"web_switch": true` を
追加した場合だけ、管理者が利用できる（常駐版・ローカル版とも）。
閲覧専用では利用不可。切替はホスト全体に及ぶ操作なので、患者を限定した起動や
台帳のない閲覧だけの画面でも利用できない — 入口は表示されず、API も拒否する。画面の「切替を実行」で確定する。受付後は3秒おきに確認し、
終了後の再計測は「更新」。管理画面からの切替結果は同じディレクトリの switch.jsonl に記録。
モデルファイルの取得・削除はしない。メモリは物理総量と未使用ページで、再利用可能な
キャッシュを含む空き容量ではない。比較は上記 --publish で最後に保存した集計だけを表示。

## 管理画面からの自動比較

profile.json に `"web_switch": true, "web_benchmark": true` を設定する。
先に「事前確認」でStrataの計画・容量・現在のサーバー応答を確認する。別モデルの実際の
起動確認は切替時。通常のAI処理を長時間保留できる検証用の時間帯に限って
「両モデルを自動比較」→「比較を開始」。実行中のサーバーが不明・使用中なら開始しない。
起動中のモデルから通常73件と安全履歴39件を測り、もう一方で同じ評価を行う。
症例ごとに残容量・6時間の上限・中止要求を確認する。進行中の1件やモデルの起動は
強制終了しない。中止後も復帰を待つこと。ブラウザを閉じても処理は続く。

復帰確認後にだけ集計を更新し、一時レポートは通常終了時に片付ける。
結果の「完了」は評価手続きの終了。採用可否は症例の悪化・失敗・禁止事項を別途判断する。
画面の最近の操作は直近5件まで。担当者IDは画面には返さない。

復帰失敗や強制終了で restore.json が残ると通常送信と手動切替を止める。
他の操作が終了し、容量・プロファイル・所有ジョブを確認したら「元のモデルに復旧」。
復旧するまで設定を削除しない。操作中に設定変更・更新・端末再起動を行わない。
比較中の進捗と中止は起動したサーバープロセスが管理する。プロセス再起動後の
実行中ジョブには中止を送れない。記録を手で消さず、評価プロセスが終了したことを確認する。

## 事業所ごとの継続監視

初回は切替・評価、通常運用では監視を中心にする。profile.json に次の項目を追加する。
管理画面からの操作を許可しない場合は web_switch と web_benchmark を false に戻せる。
監視だけを続ける場合もファイルは残す。既定の tenant_home は ~/.mcs で、
カスタムの MCS_ROOT ではその絶対パスと一致させる。常駐版は管理者かつ事業所全体の
閲覧権限を持つセッションのみ。ローカル版も管理者に限る。ホストのメモリと
スワップは事業所単独の使用量ではない。1つのmacOSユーザーのLaunchAgentは1事業所専用とする。
複数の事業所でホストを共有する場合はOSアカウントと実行環境も分離する。

```json
{
  "monitor": true,
  "tenant_home": "~/.mcs",
  "profiles": {
    "alternate": {
      "model": "Alternative-Model-ID",
      "config": "/Volumes/Models/alternate.json",
      "weights": "/Volumes/Models/alternate.strata",
      "draft": "/Volumes/Models/alternate-draft.strata"
    }
  }
}
```

profiles は任意。ローカル管理者が最大16個、英小文字・数字・ハイフン・下線で40字以内の
IDを登録する。IDは履歴に残るので、重みや量子化版を変えたら新しいIDを使う。
Qwen上で「切替先に設定」を押し、事前確認後に切り替える。Strataで事前準備した
モデルで、既存のAPI・draft・16K以上のスロット確認に対応するものが対象。
実行コマンドは共通固定。パス・モデルファイルは画面から追加、削除、取得できない。
既存の起動制御内部では比較先を inkling と呼ぶ。CLIの inkling も選択中の比較先を起動する。

計測は有効化後から。MCS_ROOT/data/llm-monitor に数値と登録識別子だけを保存。
時間別の通常呼出集計と5分おきのホスト観測は30日、品質評価は90日を目安に次回記録時に整理。
管理画面には直近7日内の最大48時間枠と品質20行を表示。品質記録は自動比較の完了時に追加。
通常呼出の平均秒数には入力処理を含む。失敗・上限の比率はHTTP 200かつstop以外を数える。
生成tok/sはサーバーのpredicted_nとpredicted_msがある成功分のみ。欠測はゼロ扱いしない。

待ち件数は意味チェックと抽出品質確認の合計。1時間内の同一モデルの有効な運用記録が
3時点以上、10分以上にわたり純減した場合だけ、残数÷純減速度で概算。流入や処理内容の
変化でずれる。スワップ増加512 MiB以上、メモリ警告・重大、直近時間枠10件以上で失敗等10%以上、
過去7日の30件以上の基準に対し直近時間枠10件以上で速度35%超低下を注意表示する。
これらは運用上の初期目安。警告によるモデル自動変更はしない。

## 比較する候補の登録と識別

複数のモデルを比べるための登録と検査です。いまは候補の一覧と識別情報の計算だけを行い、切替や比較の画面からはまだ使いません。正本は `mcs/llm/transport/llm_candidates.py` です。

- 既存の `profile.json`（`inkling` と `profiles`）は、書き換えずにそのまま候補になります。
- 新しいモデルは `~/.mcs-llm-switch/candidates.json` に登録します。旧版はこのファイルを読みません。
- 登録は `profiles` と合わせて16件までです。上限を超えた分や、既存と同じIDの分は、新しい登録の側を使えない候補として表示します。

```json
{
  "version": 1,
  "candidates": [
    {
      "id": "example-sq6",
      "name": "例のモデル SQ-6",
      "model": "Example-Model",
      "launch": "strata-serve-v1",
      "engine_builds": ["fingerprint が表示した値"],
      "config": "/Volumes/Models/example-sq6.json",
      "weights": [
        "/Volumes/Models/example-00001-of-00002.strata",
        "/Volumes/Models/example-00002-of-00002.strata"
      ],
      "context": 16384,
      "quantization": "SQ-6",
      "revision": "2026-12",
      "aux": [{"role": "ple", "path": "/Volumes/Models/example.ple", "required": true}],
      "structured_output": "post_validated",
      "metrics": ["server_timings"]
    }
  ]
}
```

- ファイルの所有者は本人とし、`chmod 600` にします。ほかの人が書き込める場合や、リンクの場合は読みません。
- `quantization` から下は任意です。ここに無い項目を書いた登録は使えません。コマンドや環境変数は書けません。
- `weights` は入口のファイルを先頭にします。分割した重みは全部を並べます。`draft` などの補助ファイルは `aux` に書きます。
- `config` はパスで重みを指している必要があります。登録していないモデルファイルや、この Mac 以外の接続先を指す設定は使えません。設定が読むファイルは、重み以外も `aux` に登録します。名前が `.log` で終わるファイルは、動いている間に変わるので登録も識別もしません。既存の `profiles` には `aux` の欄が無いので、設定が指すほかのファイルを自動で識別に含めます。
- `engine_builds` には、動作を確かめた Strata の識別子を書きます。実行ファイルと、それが読み込むシステム以外のライブラリの中身から決まります。次の `fingerprint` の出力の `engine_builds` に、いまの値が出ます。Strata を更新したら、確かめ直してから書き換えます。

初めて候補を確かめるときと、登録や差し替えの後に、識別情報を計算します。既存の `profile.json` のモデルだけを使う場合も、最初の1回は必要です。

```sh
python3 mcs/llm/transport/llm_candidates.py fingerprint
python3 mcs/llm/transport/llm_candidates.py list
```

`fingerprint` はファイルを1つずつ小さく区切って読み、ハッシュを保存します。モデルは読み込みません。数GBを読むので時間がかかります。変わっていないファイルは計算し直しません。

`list` の `status` は次の4つです。

| 値 | 意味 |
|---|---|
| `ready` | 比較に使える |
| `recheck` | 識別情報が無いか古い。`fingerprint` を実行する |
| `missing` | ファイルか空き容量が足りない |
| `unsupported` | この版では使えない登録。`reasons` に理由が出る |

計画を作るときは、動いているモデルも照合します。起動時の引数、起動後のファイルの変更、サーバーが開いているファイルのどれかが登録と合わなければ、計画を作りません。その場合は元のモデルを起動し直してから、もう一度確かめます。
`notes` の `running_files_unobserved` は、サーバーが重みを開いたままにしない構成で、開いているファイルを照合できなかったことを示します。`engine_library_unresolved` は、識別に含められなかった部品があることを示します。Strata が起動用のスクリプトの場合や、実行中に部品を読み込む場合が当たります。実行中に読み込む部品は、そのモデルが動いているときだけ見つけられます。

同じ名前のモデルでも、重みや設定が違えば別の候補として扱います。中身がすべて同じ候補は1回だけ測ります。`ready` は、メモリに収まることやモデルの品質を示しません。切り替える前の `check`（Strata の起動計画の確認）も引き続き必要です。
