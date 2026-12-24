# ケアボードの体験版

[公開ページ](https://127yuta.github.io/hermes-mcs/) を開くと、架空の薬局で患者登録、処方入力、訪問メモの保存を試せます。処方の新規登録にはパソコンなどの広い画面を使ってください。薬品名に「見本」と入れると架空の薬品を選べます。

実際の個人情報を入力しないでください。全員が同じ初期データから始めます。入力内容はそのタブのメモリだけに残り、他の人には共有されません。初期化か再読み込みで消えます。MCSへの接続、スタンプ送信、外部通知、AI処理、ファイルのやりとり、実際の端末認証は対象外です。

## 北九州市内の訪問先と地図

全7区に各10人の個人宅と、3施設に各10人の入居者を用意しています。患者100人に処方履歴が各3件あり、今日から10日間、毎日10人の訪問予定があります。薬局、患者、施設、処方は架空です。

「訪問予定と地図を見る」から「訪問マップ・ルート」を開きます。担当職員を「全員（地図のみ）」にして、表示対象を「台帳の患者・施設」に切り替えると、個人宅70か所と施設3か所をまとめて確認できます。

[小倉北区役所](https://www.city.kitakyushu.lg.jp/contents/924_01742.html)を薬局の位置に使い、訪問先は[市民センター一覧](https://www.city.kitakyushu.lg.jp/contents/924_01394.html)と[北九州市の公共施設一覧](https://data.bodik.jp/dataset/401005_public_facility)で所在地が一致する施設から選びました。[所在地と代表点](kitakyushu.tsv)の座標は実際の入口を示すものではありません。

[Geofabrikの九州版](https://download.geofabrik.de/asia/japan/kyushu.html)のうち[検証済みの版](map_input.json)を使い、小倉北区役所の半径25km内の道路などを切り出します。ブラウザは起動後に同じ公開先から圧縮済みの地図を読み込みます。建物の代表点から接続先の道路を特定できなかった場所には、体験用の出発点か乗降地点を設定しています。実際の駐車場所や経路案内には使わないでください。

地図データは © OpenStreetMap contributors、[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) です。[加工後のデータベース](https://127yuta.github.io/hermes-mcs/kitakyushu.sqlite.gz)と仮の乗降地点も同じ条件で提供します。詳しい出典は[使用ソフトウェアと出典](NOTICE.txt)を参照してください。

## 仕組みと更新

[公開ワークフロー](../../../.github/workflows/careboard-demo.yml) が最新の正式リリースのタグを取得し、そのコミットの画面とPythonの処理を使います。画面のリクエストはブラウザ内のWeb Workerに渡し、Pyodide上のケアボードとSQLiteで処理します。公開先にサーバーや患者用の保存領域は必要ありません。

- 通常の正式リリース公開時と、リポジトリの `release-publish` 成功時に最新の正式版を確認します。下書きとプレリリースは公開対象外です。
- 本番の画面や処理だけを変えたPRでも、公開前に体験版の互換性を確認します。[実測結果と判定方法](MEASUREMENTS.md)で、検査の時間と通信量の見方を説明します。
- 初回や復旧時は GitHub Pages の公開元を GitHub Actions にし、Actions から `careboard-demo` を `main` で実行します。ビルドや操作確認に失敗した場合は、原因を直して再実行してください。公開中の版は [version.json](https://127yuta.github.io/hermes-mcs/version.json) で確認できます。

### 本番コードの変更を検査する

[careboard-check](../../../.github/workflows/careboard-check.yml) は、`main` 宛てでも `group/*` 宛てでも、PRを統合したときのコードで動かします。実行したコミットと選んだ理由をActionsのSummaryで確認できます。PRからは公開しません。

| 対象の変更 | 検査内容 |
| --- | --- |
| 本番画面、業務処理、SQLなど | 統合候補を小さな合成地図で起動し、登録や保存を操作する |
| 地図やルート | 統合候補を北九州市の実地図で起動する |
| 生成処理、合成データ、依存ファイル、関連するCI | 統合候補と最新の正式版を実地図で別々に生成し、画面の操作とHTTP通信を検査する |
| 変更範囲を特定できない場合 | 生成処理の変更と同じ検査を行う |
| 関係のない文書だけ | 省略した理由を記録する |

ファイルの削除や改名は旧パスも判定します。複数の変更があるときは、最も広い検査を選びます。`full-ci` ラベルを付けると、正式版まで検査します。実行済みの候補でも調べ直すときは、対象の実行を再実行してください。古い候補の再実行で新しい候補の検査を取り消すことはありません。

正式版と比較するのは `generator` の検査だけです。統合候補が前回と同じでも、正式版のタグ名や[タグの参照先](https://docs.github.com/en/rest/git/refs#get-a-reference)が変わった場合や、照合できない場合は互換性を再検査します。統合候補だけを調べる `smoke` と `map` では、正式版を照合せずに、同じ候補で必要な範囲を検査した合格結果を再利用できます。

`main` への統合後は、前回成功した統合版からの差分をまとめて調べます。途中の実行が置き換わっても、その間の変更を含めます。比較元が分からないときは両方の版を検査します。既存の必須チェックや公開の条件は変わりません。追加の検査を戻す場合は、`careboard-check.yml` の起動条件と自動同期・自動統合からの呼び出しを一緒に戻し、正式版を公開する `careboard-demo.yml` の検査を残します。

### 道路データを更新する

毎週水曜の午前2時37分（日本時間）に検査を予約しています。両方の版を実地図で検査し、配布元の版情報も別に確認します。新しい版が出ても自動では切り替えません。更新するときは、地域、日付、取得サイズ、SHA-256を確かめて [map_input.json](map_input.json) を変更し、両方の版で道路と訪問先を確認してください。

変換済みの地図を再利用できるのは、入力、中心、半径、変換処理、データ形式、実行環境が一致し、圧縮前後のサイズと照合値を確認できたときです。Actionsに保存するのは `main` の統合後または定期検査で作った地図だけです。[キャッシュの参照範囲](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#restrictions-for-accessing-a-cache)に従い、PRが生成したファイルは公開に使いません。

キャッシュは消えることがあります。再利用できない場合は固定した版から作り直します。その版を復元できないときは配信中の版を保ち、`input_missing`（配布終了など）、`input_invalid`（照合の失敗など）、`source_unavailable`（一時的な通信障害）のどれかを確かめてください。画面の起動や操作の失敗は別に記録します。

## 手元で確認する

作業用のworktreeで、取得済みの正式版のタグを指定します。Python 3.14、Node.js 20以降、npm、Google Chromeを使います。以下はリポジトリのルートで実行してください。

```bash
demo=scripts/development/careboard_demo
temporary=$(mktemp -d)
python3 -IB "$demo/build.py" --tag v1.5.1 --output "$temporary/site"
cp "$demo"/{package.json,package-lock.json,artifact_files.json,asset_types.mjs,smoke.mjs,measure_*.mjs} "$temporary/"
(cd "$temporary" && npm ci --ignore-scripts --no-audit --no-fund)
node "$temporary/smoke.mjs" "$temporary/site"
```

出力先にはまだ存在しないディレクトリを指定します。未公開の変更との互換性を調べるときだけ `--tag HEAD` を指定できます。ビルドではGitに記録されたソースから合成データを作ります。稼働環境の設定やデータを置かないでください。画面テストではChromeに出力先のファイルだけを返し、それ以外へのリクエストがあれば失敗します。

`--tag HEAD --smoke-map` は起動確認専用です。九州の地図を取得せず、`version.json` に `ci_only: synthetic_roads` と記録します。正式タグや変換済み地図のキャッシュと組み合わせることはできません。

実地図を繰り返し生成する場合は、`--cache "$temporary/inputs" --map-cache "$temporary/maps"` を付けます。前者は依存ファイルと変換前の九州版、後者は変換済みの地図に使います。配布先と分け、信頼できる作業フォルダーだけを指定してください。

配布するライセンスは [Pyodide 314.0.8 の原文](https://github.com/pyodide/pyodide/blob/314.0.8/LICENSE)と [CPython 3.14.2 の原文](https://github.com/python/cpython/blob/v3.14.2/LICENSE)です。[licenses](licenses/) に保存した両方の原文を生成時に照合し、`NOTICE.txt` に含めます。欠落や不一致があれば生成を止めます。実行環境を更新するときは、対応する原文と [build.py](build.py) の照合値も確認してください。

既定の配信パスは `/hermes-mcs/` です。ルート直下の動作は `node "$temporary/smoke.mjs" "$temporary/site" --base-path /` で確認できます。`--measure` とも併用できます。

### 画面と処理を配布する範囲

本体の `resident_page()` が返すHTMLから、スクリプト、スタイルシート、画像などの参照をたどります。追加したファイルは本体の配布一覧に登録してください。登録しただけで画面から参照されないファイルや管理画面専用の資産は配りません。参照先が見つからないときや、通信の切り替えを本体の処理よりも先に実行できないときは、生成を止めます。本番のHTMLには案内も通信の切り替えも加えません。

Pythonの処理は、読み込むモジュール、台帳の移行用SQL、処方の辞書、解析結果の互換性を確かめるファイルを含めて集めます。読み込み先を実行時に決める処理は [python_assets.py](python_assets.py) で個別に確認します。外部サービスへの通知、常駐処理の起動、更新や復旧の実行、解析候補の承認にはMac上の接続先や権限が必要です。これらの処理専用の依存先はブラウザーに追加しません。

`office.zip` はブラウザー内の `/app` に展開します。合成DBはこの中に1件だけ収めます。配布用の複製で生成時刻と世代IDを固定し、事前に確認した合成データと内容を照合します。意図して合成データを変更した場合も、変更内容を確認してから [synthetic_seed.py](synthetic_seed.py) の照合値を更新してください。新しい外部資産を追加するときは、配布条件と[出典の記載](NOTICE.txt)も確認してください。

配布用の圧縮処理はCIでPython 3.14.11とzlib 1.3.1に固定しています。手元で再現性を比較するときは、`--timings` の `compression` に記録された版をそろえてください。ZIP内の相対パスと内容の照合値は検査結果の `office_members` に残ります。`version.json` の `bundle.hashes` で、本体、合成DB、地図、地図の版情報、実行環境、起動画面の変更を別々に確かめられます。元の配布形式に戻す場合は、同じ版の生成器と配布物を一組で使ってください。

### 配布できるファイルの大きさと地図の確認

現在の地図は `kitakyushu.sqlite.gz` 1ファイルです。地図の分割や再結合は不要です。同じ道路データを同じ環境で圧縮すると、ファイル名や生成日時、画面の更新に左右されず、同じ内容になります。

配布元と一時的に通信できない場合は、週次の版一覧の取得を5秒後と15秒後に、固定した道路ファイルの取得を5秒後に1回だけやり直します。検証に失敗したデータやダウンロード途中のファイルは配布しません。

Cloudflareへの配信候補は、次のコマンドで検査します。対象にはサブフォルダーのファイルも含みます。1ファイルでも25 MiB（26,214,400バイト）を超えると、検査結果を保存して終了コード1を返します。ファイルの合計や展開後の大きさは、この上限の対象外です。検査だけで配信を開始することはありません。

```bash
python3 -IB "$demo/inspect_artifact.py" "$temporary/site" --output "$temporary/limits.json" --require-cloudflare
```

- `cloudflare.oversized_files` に上限を超えたファイルが並びます。地図の圧縮ファイルが上限を超えた場合に限り、`map_split_required` が `true` になります。地図や実行環境の分割には未対応です。対象のファイルを見直し、再検査に通るまでCloudflareへの配信を見送ります。従来のPages配信は容量超過だけでは止まりません。
- 加工後の道路データは、同じ配布先の `version.json` と `kitakyushu.sqlite.gz` を組み合わせて確認します。`map.format` は `gzip` です。圧縮したままのバイト数とSHA-256は `map.compressed_bytes` と `map.compressed_sha256`、展開後は `map.bytes` と `map.digest` に照合します。検査では `office.zip` 内の `map.json` とも照合します。旧版には展開後の情報だけがあり、未知の配布形式は検査に通りません。

次の例は、新しい作業フォルダーにデータベースを復元する手順です。元の圧縮ファイルも残ります。データの利用条件と出典は[使用ソフトウェアと出典](NOTICE.txt)をご覧ください。

```bash
mkdir "$temporary/restored"
gzip -dc "$temporary/site/kitakyushu.sqlite.gz" > "$temporary/restored/kitakyushu.sqlite"
wc -c "$temporary/site/kitakyushu.sqlite.gz" "$temporary/restored/kitakyushu.sqlite"
shasum -a 256 "$temporary/site/kitakyushu.sqlite.gz" "$temporary/restored/kitakyushu.sqlite"
cat "$temporary/site/version.json"
```

### 配布ファイルと起動時間を測る

上の手順で用意した環境を使います。正式版と開発版を別々のプロセスで生成し、計測結果を配布ディレクトリの外に保存します。各ファイルのサイズは [Cloudflareの上限](https://developers.cloudflare.com/workers/platform/limits/) と照合します。20 MiB以上で予告し、25 MiBを超えると `cloudflare.eligible` が `false` になります。この判定だけで現在の配信は止まりません。

```bash
set -eu
for tag in v1.5.1 HEAD; do
  work="$temporary/$tag"
  mkdir "$work"
  python3 -IB "$demo/build.py" --tag "$tag" --output "$work/site" --timings "$work/build.json"
  python3 -IB "$demo/inspect_artifact.py" "$work/site" --output "$work/artifact.json"
  node "$temporary/smoke.mjs" "$work/site"
  node "$temporary/smoke.mjs" "$work/site" --measure "$work/browser.json" --trials 3
done
```

`--trials` は1〜10回、既定は1回です。計測時はChromeの通常のキャッシュを使い、試行ごとに新しいプロファイルで開始します。初回、再読み込み、初期化、ブラウザーの再起動、CSSだけの変更を順に試したあと、そのプロファイルを削除します。配布ファイルは書き換えません。

翌日の再訪も測る場合は、初日に次のコマンドを実行します。保存先はこの試験用の新しいディレクトリに限ります。普段のブラウザーのプロファイルは使わないでください。

```bash
work="$temporary/v1.5.1"
node "$temporary/smoke.mjs" "$work/site" --measure "$work/first.json" --keep-profile "$work/profile"
```

翌日（日本時間）に、同じ作業ディレクトリで次のコマンドを実行します。初日に `--base-path /` を指定したときは、翌日も同じ指定を加えてください。配信パス、Chromeの版、配布物が変わった場合や、元のポートが使えない場合は計測を中止します。CSSの変更は再訪のあとに試します。`HEAD` も調べる場合は、初日から `work` を `"$temporary/HEAD"` に替えて別に実行します。計測後は試験用プロファイルを削除してください。

```bash
node "$temporary/smoke.mjs" "$work/site" --measure "$work/next.json" --next-day "$work/profile"
```
