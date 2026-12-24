# ケアボードの体験版

[公開ページ](https://127yuta.github.io/hermes-mcs/) を開くと、架空の薬局で患者登録、処方入力、訪問メモの保存を試せます。処方の新規登録にはパソコンなどの広い画面を使ってください。薬品名に「見本」と入れると架空の薬品を選べます。

実際の個人情報を入力しないでください。全員が同じ初期データから始めます。入力内容はそのタブのメモリだけに残り、他の人には共有されません。初期化か再読み込みで消えます。MCSへの接続、スタンプ送信、外部通知、AI処理、ファイルのやりとり、実際の端末認証は対象外です。

## 仕組みと更新

[公開ワークフロー](../../../.github/workflows/careboard-demo.yml) が最新の正式リリースのタグを取得し、そのコミットの画面とPythonの処理を使います。画面のリクエストはブラウザ内のWeb Workerに渡し、Pyodide上のケアボードとSQLiteで処理します。公開先にサーバーや患者用の保存領域は必要ありません。

- 通常の正式リリース公開時と、リポジトリの `release-publish` 成功時に最新の正式版を確認します。下書きとプレリリースは公開対象外です。
- 体験版の変更を含むPRでは、ビルドと画面テストだけを実行します。公開ジョブは、テストを通過した静的ファイルだけを受け取ります。
- 初回や復旧時は GitHub Pages の公開元を GitHub Actions にし、Actions から `careboard-demo` を `main` で実行します。ビルドや操作確認に失敗した場合は、原因を直して再実行してください。公開中の版は [version.json](https://127yuta.github.io/hermes-mcs/version.json) で確認できます。

## 手元で確認する

作業用のworktreeで、取得済みの正式版のタグを指定します。Python 3.14、Node.js 20以降、npm、Google Chromeを使います。以下はリポジトリのルートで実行してください。

```bash
demo=scripts/development/careboard_demo
temporary=$(mktemp -d)
python3 -IB "$demo/build.py" --tag v1.5.1 --output "$temporary/site"
cp "$demo"/{package.json,package-lock.json,smoke.mjs} "$temporary/"
(cd "$temporary" && npm ci --ignore-scripts --no-audit --no-fund)
node "$temporary/smoke.mjs" "$temporary/site"
```

出力先にはまだ存在しないディレクトリを指定します。未公開の変更との互換性を調べるときだけ `--tag HEAD` を指定できます。ビルドではGitに記録されたソースから合成データを作ります。稼働環境の設定やデータを置かないでください。画面テストではChromeに出力先のファイルだけを返し、それ以外へのリクエストがあれば失敗します。
