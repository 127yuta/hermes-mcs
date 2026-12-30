# まちそいの体験版

[体験版の公開ページ](https://machisoi-demo.phcs.workers.dev/)では架空の薬局で患者登録、処方入力、訪問メモの保存などを試せます。処方の新規登録にはパソコンなどの広い画面を使ってください。薬品名に「見本」と入れると架空の薬品を選べます。

- 実際の個人情報を入力しないでください。
- 全員が同じ初期データから始めます。入力した内容は開いているタブの中だけに残り、初期化か再読み込みで消えます。ほかの人や別のタブには伝わりません。
- 読み込んだ見本データと道路地図は端末に残し、次に開くときに使います。入力した内容は含みません。初回アクセス、別端末、強制再読み込み、ブラウザーのサイトデータ削除後は再取得します。消すときは、ブラウザーの設定でこのサイトのデータを削除してください。
- MCSへの接続、スタンプ送信、外部通知、AI処理、録音、ファイルのやりとりは使えません。ログインが必要な訪問記録、報告書、文書の確定も使えません。

v1.5.2で[体験版と利用者マニュアルを公開](../../../docs/development/RELEASE_SITES.md)しました。[マニュアルの練習手順](../../../docs/guides/manual/practice.md)に沿って患者登録と訪問メモの保存を試せます。

## 最初の画面で選べること

「訪問の流れを試す」では、デモ 花子さんへの訪問を5段階でたどります。看護師の依頼を原文で読み、患者の注意事項、処方、訪問予定を順に開いてメモを保存します。確認と保存には本体の画面を使います。公開先は [cloudflare/site.json](cloudflare/site.json) に記録しています。

「中断」しても今の画面は開いたままです。再開するときは同じタブで「試し方」を選んでください。訪問一覧で行を閉じた場合も、その一覧から再開すると書きかけのメモが開きます。投稿の詳細が画面を覆っているときは、投稿を閉じると「試し方」に戻れます。

別の患者を開いたり、対象の訪問を閉じたりすると案内は止まります。見本の訪問を照合できない旧版では案内を省き、「自由に試す」と使える項目だけを表示します。

「自由に試す」では案内を出しません。業務を選び直すときは、上部の「試し方」を開いてください。v1.5.3の体験版では次の19項目から選べます。古いバージョンで使えない操作の名前は一覧の下に出ます。

| 分類 | 開ける画面 |
| --- | --- |
| 患者と処方 | 患者登録、処方、薬の年表、処方提案の下書き、合成QR解析と文書ドラフト |
| 訪問と記録 | 訪問予定と地図、患者情報、訪問メモ、訪問の会話と要約、残薬 |
| 連絡とタスク | MCSの依頼、入院の候補、タスク、事業所内連絡、患者別の連携先 |
| 薬局の業務 | 今日、処方箋の受取、施設の入居者、他職種一覧 |

体験版の例では、MCSの投稿を起点に、事務職員が薬剤師に申し送りをしてタスクを作りました。元の投稿、申し送り、タスク、訪問の識別子は、見本データを用意するときに対応付けます。表示名で人を特定したり、新しい予定を作った後にメモの移動先を変えたりしません。入力後の保存、取り消し、患者の表示範囲は本体の規則に従います。

### 訪問の会話と要約を見比べる

「試し方」の「訪問と記録」で「訪問の会話と要約を見比べる」を選びます。デモ 花子さん（患者ID 1）の訪問を例に、あらかじめ用意した文字起こしと11欄の要約を見比べます。「残薬」の「元の発言」を開くと、朝の薬の残りを4錠から5錠に言い直した箇所を読めます。欄ごとに採用、訂正、見送りを選べます。

「選んだ内容を確認済みにする」を押すと、選んだ欄だけを同じタブで読み返せます。確認前に閉じると選択や訂正は消えます。「会話の利用に同意済み（見本）」を開いて「見本の同意を取り消す」を押すと、初期化か再読み込みまで要約は使えません。文字起こしと確認済みの内容は引き続き読めます。

最初の担当薬剤師を選んで試してください。患者、担当、訪問、処方が見本と一致しなければ練習を続けられません。録音、音声の再生、AIによる処理は行いません。確認結果は訪問記録や文書に反映されず、外部にも送られません。

### 入院の候補を試す

患者ID 3の「根拠の投稿を読む」を開きます。見本の投稿に入院日はなく、開始日は空欄です。「変更内容を確認」で日付を入力し、「採用して記録に反映」を押すと、体験版の台帳に入院期間が記録されます。訪問の予定は変わりません。不採用の理由だけを残す場合は、入院期間も変わりません。

MCS ID 103の投稿9が見本の内容と一致するときだけ、あらかじめ用意した解析結果を使います。本体が候補を作り、採用時に原文と患者の対応を確かめます。別の投稿や入力文には見本の結果を使いません。実際のAIは動かしません。

### 合成QR解析と文書ドラフトを試す

「試し方」の「患者と処方」で「合成QR解析と文書ドラフトを試す」を選びます。この項目は処方せんQRと電子お薬手帳QRの両方を読み取れるバージョンで使えます。表示するのはデモ 花子さん（患者ID 1）のために用意した解析例です。カメラや端末のファイルは使わず、実際のQRの読み取り、外部APIの呼び出し、AIによる推論も行いません。

候補を出典の見本QR文字列と見比べ、「採用」「訂正」「見送り」を選べます。「訂正」を選んだら内容を直します。元のまま使う場合は「採用」を選びます。最後に「選んだ内容を確認済みにする」を押します。

「体験版の下書き」で「報告書」か「計画書」を選び、「採用した事実で体験版ドラフトを作成」を押します。下書きに入るのは確認済みの候補のうち、採用した内容と訂正して採用した内容だけです。見送り・未確認の候補は入りません。採否や内容を変えたら、もう一度確認してから下書きを作ります。

下書きはこのタブだけに残り、本体の記録や文書には反映されません。どの下書きにも「体験版（架空データ・提出不可）」の透かしと注記が入ります。実配送・実送信・正式確定の操作はWorkerが拒否します（`403 demo_delivery_refused`）。

### 体験版で使えない操作

実際の録音とAIによる要約（[#1421](https://github.com/127yuta/machisoi/issues/1421)・[#1422](https://github.com/127yuta/machisoi/issues/1422)）、実カメラ・実ファイルからの処方箋と電子お薬手帳QR読取（[#1424](https://github.com/127yuta/machisoi/issues/1424)・[#1429](https://github.com/127yuta/machisoi/issues/1429)）、報告書・計画書の正式確定と実配送（[#1416](https://github.com/127yuta/machisoi/issues/1416)）は体験版の対象外です。合成済みの事前解析例で確認・訂正・採用と体験版ドラフトの透かし表示までは試せますが、実推論や実送信へのフォールバックは禁止しています。未提供の本番機能を有効化するには、対象タグの権限・同意・原本照合の契約が揃ったうえで、端末権限と外部通信を使わない再生契約を追加する必要があります。

### PRプレビューの事前確認

現在はPRプレビューを公開していません。通常のPRでは自動配備せず、`previewUrls: false` を維持します。

画面を試すには[手元で確認する](#手元で確認する)の手順で、`build.py` に `--tag HEAD` を指定してコミット済みの変更をビルドしてください。通信せずに照合や期限切れの処理を試すには、稼働環境から切り離した作業用のリポジトリで `python3 -IB tests/meta/test_careboard_preview.py` を実行します。試験には合成データを使います。

`main` で `careboard-demo.yml` を手動実行し、`action=preview` を選ぶと、GitHubとプレビュー用のURLに接続して配備前の条件を調べます。PR番号（`pr_number`）、現在の先頭コミット（`head_sha`）、マージ候補（`merge_sha`）、検証対象として承認された先頭コミット（`approved_sha`）を指定してください。SHAはそれぞれ小文字の16進数40桁で入力します。承認の対象はこの確認だけです。GitHubのレビュー承認や公開権限は確認しません。

1. 検証する版の合成サイトをビルドし、次のコマンドでプレビュー用ファイルを新しいディレクトリに作ります。`Cache-Control: private, no-store` と `noindex` を設定し、Cache Storageには保存しません。

   ```sh
   python3 -IB scripts/development/careboard_demo/cloudflare/preview.py prepare \
     --source "$site" --output "$new_dir" --repo "$repo" --pr "$pr_number" \
     --head-sha "$head_sha" --merge-sha "$merge_sha"
   ```

2. コマンドが標準出力に返した照合用のJSONを、リポジトリ変数 `CAREBOARD_PREVIEW_ARTIFACT` に設定します。`CAREBOARD_PREVIEW_URL` と `CAREBOARD_PREVIEW_ACCESS_APP_ID` には保護するURLとAccessのアプリIDを指定し、保護を有効にした後で `CAREBOARD_PREVIEW_ACCESS_ENABLED` を `true` にします。
3. `CAREBOARD_PREVIEW_POLICY` には秘密値を含まないJSONを設定します。URLは `workers_dev_url` と `versioned_url`、別名の一覧は `aliases`（なければ `[]`）に入れます。追加費用がなく、有料プラン、席の追加課金、Workerでの動的認証がどれも不要だと確認できた場合だけ、`no_additional_cost` を `true`、`paid_tier_required`、`additional_seat_billing`、`dynamic_worker_auth` をすべて `false` にします。
4. `CAREBOARD_PREVIEW_LEDGER` に前回の台帳を指定します。初回は `{"schema":1,"entries":[]}` です。期限は既定で24時間です。`CAREBOARD_PREVIEW_TTL_HOURS` で1〜72時間を指定できます。

Cloudflare Accessの保護を調べる前後に、同じリポジトリで開いているPRの番号と両方のコミットを照合します。フォークからのPRは対象外です。マージできると確認できない場合や、承認したSHAと現在の先頭が異なる場合は検証を中止します。PRが変わったら対象を確認し直してください。保護を確認できない場合は手元での確認にとどめます。

既定では計画を確認するだけです。`apply=true` で実行すると、更新後の台帳をジョブの成果物に `preview-ledger.json` として残します。内容を確認し、次の実行前に `CAREBOARD_PREVIEW_LEDGER` に手動で反映してください。Workerの配備や削除、Access設定の変更は行いません。

同じリポジトリのPRを閉じるかマージすると、`preview-cleanup` がそのPRを調べます。定期実行では台帳全体を調べます。期限切れ、PRの終了、先頭コミットやマージ候補の変更が失効の対象です。PR を指定したときは、失効済みの項目を結果ファイル `preview-cleanup.json` に `already_retired` と記録します。定期実行では失効済みの項目を省きます。ジョブの概要には確認結果の状態か停止理由が表示されます。

### 案内なしで操作を比べるとき

[#585](https://github.com/127yuta/machisoi/issues/585) の操作確認には「自由に試す」を使います。次の2例はどちらも当日9時30分の予定で、確認項目は同じです。患者と担当職員が違います。先に試す例を交互に替え、例ごとに初期化してください。参加者に伝えるのは患者IDと課題だけです。案内や近道を使った回は別に記録します。

| 例 | 患者ID | 正解を照合する担当 | 注意事項 |
| --- | --- | --- | --- |
| A | 1 | デモ 薬剤師 | お薬カレンダーは食卓の横。 |
| B | 2 | 見本 薬剤師 | 訪問の前に連絡する。 |

課題は「今日の訪問先の注意事項と担当を確認し、訪問のメモに『見本の訪問メモ』と保存して、開き直す」です。操作開始から保存内容を再確認するまでを測ります。

| 体験版のタグとコミット | 端末とブラウザ | 例・順番 | 秒数・操作数 | 患者・担当・注意事項・保存先の正誤 | 見落とし・中断・手助け |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

個人を特定する情報は記録しません。体験版は操作を録画・追跡しません。この表は実施前の記録用です。2例の難易度は実務での聞き取りでは未確認です。自動試験の時間や [#607](https://github.com/127yuta/machisoi/issues/607) の静止画での結果とは区別します。

## 北九州市内の訪問先と地図

全7区に各10人の個人宅と、3施設に各10人の入居者を用意しています。患者100人に処方履歴が各3件あり、今日から10日間、毎日10人の訪問予定があります。薬局、患者、施設、処方は架空です。

「訪問予定と地図を見る」から「訪問マップ・ルート」を開きます。担当職員を「全員（地図のみ）」にして、表示対象を「台帳の患者・施設」に切り替えると、個人宅70か所と施設3か所をまとめて確認できます。道路地図は、この画面を初めて開いたときに読み込みます。

[小倉北区役所](https://www.city.kitakyushu.lg.jp/contents/924_01742.html)を薬局の位置に使い、訪問先は[市民センター一覧](https://www.city.kitakyushu.lg.jp/contents/924_01394.html)と[北九州市の公共施設一覧](https://data.bodik.jp/dataset/401005_public_facility)で所在地が一致する施設から選びました。[所在地と代表点](kitakyushu.tsv)の座標は実際の入口を示すものではありません。

[Geofabrikの九州版](https://download.geofabrik.de/asia/japan/kyushu.html)のうち[検証済みの版](map_input.json)を使い、小倉北区役所の半径25km内の道路などを切り出します。建物の代表点から接続先の道路を特定できなかった場所には、体験用の出発点か乗降地点を設定しています。実際の駐車場所や経路案内には使わないでください。

地図データは © OpenStreetMap contributors、[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) です。加工後のデータベースと仮の乗降地点も同じ条件で提供します。入手方法は[加工した道路データを取り出す](#加工した道路データを取り出す)、詳しい出典は[使用ソフトウェアと出典](NOTICE.txt)を参照してください。

## 仕組み

正式版の画面とPythonの処理を、変更せずにブラウザーの中で動かします。画面のリクエストはWeb Workerに渡し、Pyodide上のまちそいとSQLiteで処理します。患者用のサーバーやデータベースはありません。

1. [build.py](build.py) が、指定したタグのコミットから静的ファイルを作る。
2. [inspect_artifact.py](inspect_artifact.py) が、配布物の中身、参照、大きさを検査する。
3. [acceptance.py](acceptance.py) が、合成データと業務の操作を日付を変えて確かめる。
4. [smoke.mjs](smoke.mjs) が、ブラウザーで画面を操作する。
5. [cloudflare/deploy.py](cloudflare/deploy.py) が、検査に合格したファイルだけを公開する。

公開の設定、止め方、戻し方は[公開と復旧の手順](cloudflare/README.md)、転送量と起動時間は[計測の記録](MEASUREMENTS.md)にあります。

### 配布物と端末での再利用

| 場所 | 中身 | ブラウザーでの扱い |
| --- | --- | --- |
| `index.html`、`version.json`、`NOTICE.txt` | 入口、版の記録、出典 | 毎回、更新を確認する |
| `assets/ui`、`assets/shell`、`assets/worker` | 本体の画面、体験版の案内、Worker | HTTPキャッシュを使う |
| `assets/runtime` | Pyodideと標準ライブラリ | HTTPキャッシュを使う |
| `assets/office` | 本体のPython、SQL、処方の辞書 | HTTPキャッシュを使う |
| `assets/seed`、`assets/map` | 合成の会話台帳、道路データ | 端末に保存し、使う前に毎回照合する |
| `assets/manifest` | `assets/` にあるファイルの一覧と照合値 | HTTPキャッシュを使う |

`assets/` のURLには、内容から計算したSHA-256が入ります。画面だけを更新したときは、合成データと地図のURLは変わりません。タグとコミットは `version.json` だけに書きます。置き場所と応答ヘッダーは [site_layout.py](site_layout.py) が決めます。

ブラウザーのHTTPキャッシュにファイルが残っていれば、同じURLからの再取得を省けます。空き容量やファイルの大きさによっては、内容が同じでも再取得します。起動時の通信量を抑えるため、PyodideのWebAssemblyファイルはgzipで圧縮して配布します。WorkerがサイズとSHA-256を確認してから展開します。

体験版が端末のCache Storageに保存するのは、配布した合成データと道路データだけです。[asset_store.js](asset_store.js) が大きさとSHA-256を確かめ、合わないものは取り直します。保存できない環境でも、通常の読み込みで動きます。古い版が消えて読み込めないときは、再読み込みを案内します。

### 使える操作

体験版で使える本体のAPIは [operations.json](operations.json) に1行ずつ書きます。Worker（[request_gate.js](request_gate.js)）とPython（[board_gateway.py](board_gateway.py)）の両方で照合し、書かれていない操作は断ります。

| 分類 | 扱い |
| --- | --- |
| `read`、`write` | 使える。変更はタブの中のデータだけに残る |
| `simulate` | 使える。「送信済み」などの記録だけを残し、実際には送らない |
| `replay`、`deny` | 使えない。画面の上部に、体験版では使えないことを表示する |

本体にAPIを追加したら、`operations.json` にも加えます。書き忘れると `careboard-check` が失敗し、追加が必要なAPIの一覧を表示します。

会話の練習に使う `POST api/demo/conversation` は、タブ内の [Worker](worker.js) 専用です。[board_gateway.py](board_gateway.py) が見本の台帳を読み取り専用で開き、[conversation_practice.py](conversation_practice.py) が対象を照合します。見本の同意と確認結果はWorkerのメモリだけに残り、本体のAPIには転送されません。

起動後のWorkerは、固定した配布ファイルの取得以外の通信手段を閉じます。ページからの通信は `connect-src 'none'` で止め、Workerには別の制限を応答ヘッダーで付けます。

### 画面と処理を配布する範囲

本体の `resident_page()` が返すHTMLから、スクリプト、スタイルシート、画像などの参照をたどります。追加したファイルは本体の配布一覧に登録してください。登録しただけで画面から参照されないファイルや管理画面専用の資産は配りません。参照先が見つからないときや、通信の切り替えを本体の処理よりも先に実行できないときは、生成を止めます。

Pythonの処理は、読み込むモジュール、台帳の移行用SQL、処方の辞書、解析結果の互換性を確かめるファイルを含めて集めます。読み込み先を実行時に決める処理は [python_assets.py](python_assets.py) で個別に確認します。

合成の会話台帳は、生成時刻と世代IDを固定し、事前に確認した内容と照合します。意図して変更したときは、内容を確認してから [synthetic_seed.py](synthetic_seed.py) の照合値を更新してください。新しい外部資産を追加するときは、配布条件と[出典の記載](NOTICE.txt)も確認してください。

配布するライセンスは [Pyodide 314.0.8 の原文](https://github.com/pyodide/pyodide/blob/314.0.8/LICENSE)と [CPython 3.14.2 の原文](https://github.com/python/cpython/blob/v3.14.2/LICENSE)です。[licenses](licenses/) に保存した両方の原文を生成時に照合し、`NOTICE.txt` に含めます。実行環境を更新するときは、対応する原文と [build.py](build.py) の照合値も確認してください。

## 本番コードの変更を検査する

[careboard-check](../../../.github/workflows/careboard-check.yml) は、版ごとに作る最終PRの統合候補を検査します。`head` では体験版と併せてマニュアルのテストと生成も行います。実行したコミットと検査範囲の理由はActionsのSummaryで確認できます。PRからは公開しません。

| 対象の変更 | 検査内容 |
| --- | --- |
| 本番画面、業務処理、SQLなど | 統合候補を小さな合成地図で起動し、登録や保存を操作する |
| マニュアルの章と画面例のPNG、リポジトリ直下の `README.md` と `SECURITY.md`、変更履歴、[検査対象の導入・更新手順書](ci_selection.py) | マニュアルを検査・生成し、体験版では小さな合成地図を使って登録や保存を試す |
| 地図やルート | 統合候補を北九州市の実地図で起動する |
| 生成処理、合成データ、依存ファイル、関連するCI | 統合候補と最新の正式版を実地図で別々に生成し、画面の操作、実際のHTTP配信、更新時の転送量を検査する |
| 変更範囲を特定できない場合 | 生成処理の変更と同じ検査を行う |
| 関係のない文書だけ | 省略した理由を記録する |

ファイルの削除や改名は旧パスも判定します。複数の変更があるときは、最も広い検査を選びます。`full-ci` ラベルを付けると、正式版まで検査します。実行済みの候補でも調べ直すときは、対象の実行を再実行してください。古い候補の再実行で新しい候補の検査を取り消すことはありません。

正式版と比較するのは `generator` の検査だけです。統合候補が前回と同じでも、正式版のタグ名や[タグの参照先](https://docs.github.com/en/rest/git/refs#get-a-reference)が変わった場合や、照合できない場合は互換性を再検査します。統合候補だけを調べる `smoke` と `map` では、正式版を照合せずに、同じ候補で必要な範囲を検査した合格結果を再利用できます。

`main` への統合後は、前回成功した統合版からの差分をまとめて調べます。途中の実行が置き換わっても、その間の変更を含めます。比較元が分からないときは両方の版を検査します。既存の必須チェックや公開の条件は変わりません。

## 道路データを更新する

毎週水曜の午前2時37分（日本時間）に検査を予約しています。両方の版を実地図で検査し、配布元の版情報も別に確認します。新しい版が出ても自動では切り替えません。更新するときは、地域、日付、取得サイズ、SHA-256を確かめて [map_input.json](map_input.json) を変更し、両方の版で道路と訪問先を確認してください。

変換済みの地図を再利用できるのは、入力、中心、半径、変換処理、データ形式、実行環境が一致し、圧縮前後のサイズと照合値を確認できたときです。Actionsに保存するのは `main` の統合後または定期検査で作った地図だけです。[キャッシュの参照範囲](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#restrictions-for-accessing-a-cache)に従い、PRが生成したファイルは公開に使いません。

配布元と一時的に通信できない場合は、週次の版一覧の取得を5秒後と15秒後に、固定した道路ファイルの取得を5秒後に1回だけやり直します。検証に失敗したデータやダウンロード途中のファイルは配布しません。

キャッシュは消えることがあります。再利用できない場合は固定した版から作り直します。その版を復元できないときは配信中の版を保ち、`input_missing`（配布終了など）、`input_invalid`（照合の失敗など）、`source_unavailable`（一時的な通信障害）のどれかを確かめてください。画面の起動や操作の失敗は別に記録します。

## 手元で確認する

作業用のworktreeで、取得済みの正式版のタグを指定します。Python 3.14、Node.js 22.12以降、npm、Google Chromeを使います。以下はリポジトリのルートで実行してください。稼働環境の設定やデータは置かないでください。

```bash
demo=scripts/development/careboard_demo
temporary=$(mktemp -d)
(cd "$demo" && npm ci --ignore-scripts --no-audit --no-fund)
python3 -IB "$demo/build.py" --tag v1.5.1 --output "$temporary/site"
python3 -IB "$demo/inspect_artifact.py" "$temporary/site" --output "$temporary/artifact.json"
python3 -IB "$demo/acceptance.py" "$temporary/site" --output "$temporary/acceptance.json"
node "$demo/smoke.mjs" "$temporary/site"
```

出力先にはまだ存在しないディレクトリを指定します。未公開の変更を調べるときだけ `--tag HEAD` を指定できます。ビルドではGitに記録されたソースを使うので、変更はコミットしてから確認してください。

| 追加の指定 | 用途 |
| --- | --- |
| `build.py --tag HEAD --smoke-map` | 九州の地図を取得せず、小さな合成地図で起動だけを確かめる。公開はできない |
| `build.py --cache DIR --map-cache DIR` | 取得した依存ファイルと変換済みの地図を再利用する。信頼できる作業フォルダーだけを指定する |
| `smoke.mjs --browser webkit` | WebKitで操作する。先に `npx --no-install playwright-core install webkit` を実行する |
| `smoke.mjs --server node` | 応答ヘッダーとキャッシュを含む実際のHTTP配信で操作する |
| `smoke.mjs --base-path /hermes-mcs/` | サイトの途中の階層に置いたときの動作を確かめる |
| `smoke.mjs --url URL` | 公開中のページを操作する |

Cloudflare での配信を手元で確かめるには、Node.js 22.19.0 以降を使い、次の手順で版を固定したツールを入れます。`--server cf` は [Cloudflare CLI](https://developers.cloudflare.com/cf/) の `cf deploy --dry-run` で作ったファイルを、ローカルの Miniflare で配信します。ログインは不要で、公開先も変わりません。

```bash
(cd "$demo/cloudflare" && npm ci --ignore-scripts --no-audit --no-fund)
node "$demo/http_check.mjs" --server cf --site "$temporary/site"
node "$demo/smoke.mjs" "$temporary/site" --server cf
```

配布用の圧縮処理はCIでPython 3.14.11とzlib 1.3.1に固定しています。手元で再現性を比較するときは、`--timings` の `compression` に記録された版をそろえてください。

### 配布できるファイルの大きさ

Cloudflareの[上限](https://developers.cloudflare.com/workers/platform/limits/)に合わせ、1ファイルでも25 MiB（26,214,400バイト）を超えると検査に失敗します。20 MiB以上のファイルは検査結果で予告します。最も大きい道路データは1ファイルのまま配ります。上限を超えたときは、範囲や形式を見直して検査に通るまで、公開中の版を保ちます。

### 加工した道路データを取り出す

公開中の `version.json` の `map` に、道路データの版、大きさ、SHA-256があります。ファイル名は `compressed_sha256` と同じです。

```bash
site=$(python3 -c 'import json; print(json.load(open("scripts/development/careboard_demo/cloudflare/site.json"))["url"])')
mkdir "$temporary/roads"
curl -fsS "${site}version.json" -o "$temporary/roads/version.json"
name=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["map"]["compressed_sha256"])' "$temporary/roads/version.json")
curl -fsS "${site}assets/map/$name.sqlite.gz" -o "$temporary/roads/roads.sqlite.gz"
gzip -dc "$temporary/roads/roads.sqlite.gz" > "$temporary/roads/roads.sqlite"
shasum -a 256 "$temporary/roads/roads.sqlite.gz" "$temporary/roads/roads.sqlite"
cat "$temporary/roads/version.json"
```

圧縮したままのSHA-256は `map.compressed_sha256`、展開後は `map.digest` と一致します。データの利用条件と出典は[使用ソフトウェアと出典](NOTICE.txt)をご覧ください。
