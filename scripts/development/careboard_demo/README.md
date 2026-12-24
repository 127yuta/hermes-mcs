# ケアボードの体験版

[公開ページ](https://127yuta.github.io/hermes-mcs/) を開くと、架空の薬局で患者登録、処方入力、訪問メモの保存を試せます。処方の新規登録にはパソコンなどの広い画面を使ってください。薬品名に「見本」と入れると架空の薬品を選べます。

実際の個人情報を入力しないでください。全員が同じ初期データから始めます。入力内容はそのタブのメモリだけに残り、他の人には共有されません。初期化か再読み込みで消えます。MCSへの接続、スタンプ送信、外部通知、AI処理、ファイルのやりとり、実際の端末認証は対象外です。

## 北九州市内の訪問先と地図

全7区に各10人の個人宅と、3施設に各10人の入居者を用意しています。患者100人に処方履歴が各3件あり、今日から10日間、毎日10人の訪問予定があります。薬局、患者、施設、処方は架空です。

「訪問予定と地図を見る」から「訪問マップ・ルート」を開きます。担当職員を「全員（地図のみ）」にして、表示対象を「台帳の患者・施設」に切り替えると、個人宅70か所と施設3か所をまとめて確認できます。

[小倉北区役所](https://www.city.kitakyushu.lg.jp/contents/924_01742.html)を薬局の位置に使い、訪問先は[市民センター一覧](https://www.city.kitakyushu.lg.jp/contents/924_01394.html)と[北九州市の公共施設一覧](https://data.bodik.jp/dataset/401005_public_facility)で所在地が一致する施設から選びました。[所在地と代表点](kitakyushu.tsv)の座標は実際の入口を示すものではありません。

ビルド時に[Geofabrikの九州版](https://download.geofabrik.de/asia/japan/kyushu.html)を取得し、小倉北区役所の半径25km内の道路などを切り出します。ブラウザは起動後に同じ公開先から圧縮済みの地図を読み込みます。建物の代表点から接続先の道路を特定できなかった場所には、体験用の出発点か乗降地点を設定しています。実際の駐車場所や経路案内には使わないでください。

地図データは © OpenStreetMap contributors、[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) です。[加工後のデータベース](https://127yuta.github.io/hermes-mcs/kitakyushu.sqlite.gz)と仮の乗降地点も同じ条件で提供します。詳しい出典は[使用ソフトウェアと出典](NOTICE.txt)を参照してください。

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
