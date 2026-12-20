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
競合時はbusyを返す。Qwenのスロット方式や保存済み設定は変えない。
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

## ケアボード → システムの状態 → ローカルAI

画面切替は既定で無効。profile.json のトップレベルに `"web_switch": true` を
追加した場合だけ、常駐版は管理者、ローカル版は起動用トークンを持つ操作者が利用できる。
閲覧専用では利用不可。画面の「切替を実行」で確定する。受付後は3秒おきに確認し、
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
