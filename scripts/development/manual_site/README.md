# まちそいのマニュアルサイトを保守する

[利用者マニュアルの原稿](../../../docs/guides/manual/README.md)から、検索、画面例の拡大、導入プロンプトの作成、印刷ができる静的サイトを作ります。Cloudflare Workers の配信先は `https://machisoi-manual.phcs.workers.dev/` です。体験版の `machisoi-demo` とは別の Worker を使います。どちらのサイトも、次の手順で公開されることはありません。

## 手元で読む

リポジトリのルートで、Node.js 22 の最新パッチ版と npm を使います。初回の `npm ci` はロックファイルに従い、開発用の依存パッケージを取得します。

```sh
cd scripts/development/manual_site
npm ci --ignore-scripts --no-audit --no-fund
npm test
npm run build
```

`site/index.html` をブラウザで開きます。サーバーを起動する必要はありません。ファイルを渡すときは `site` 全体をひとまとめにします。`site/setup/index.html` だけを取り出すとアンケートを利用できません。

出力先がすでにあると、誤って上書きしないよう生成を止めます。別の場所で作り直す場合は次のようにします。

```sh
out=$(mktemp -d)
node build.mjs --out "$out/site"
printf '%s\n' "$out/site/index.html"
```

手元で作ったサイトには「開発版」と表示されます。公開の準備が整うまでは、体験版へのリンクを開けなくてもマニュアルの画面例を使えます。

## 操作や画面が変わったら

1. 画面の名前、操作の順番、必要な権限、保存のタイミングを実装で確かめ、対応する章を同じ変更で直します。章の先頭は題名、紹介文、節見出しの順にし、いずれも装飾のない文章にします。各章は3〜7節です。ほかの章へは `[表示名](help.md)` のようにリンクします。
2. 画面例には[合成データで撮影した画像](../../../docs/screenshots/careboard/README.md)だけを使います。画像を差し替えたら、掲載内容を目で確認し、[book.mjs](book.mjs) の説明、撮影した版、画像ごとの SHA-256 を更新します。Mac では `shasum -a 256 画像のパス` で計算できます。ファイル名が同じでも値が変わると生成が止まります。章や画像を増減したら [publish.py](publish.py) の取得元と配信ファイルの一覧、テストを一緒に見直します。
3. [作業の入口](../../../docs/guides/AGENT_START.md)や導入方式が変わったら、[回答から依頼文を作る処理](intake.cjs)、[質問と選択肢](survey.mjs)、[回答に合わせて表示を変える処理](survey.js)、[手順との照合](intake.test.mjs)を一緒に直します。回答には自由入力欄を設けていません。コピーするときにだけクリップボードを使います。
4. `npm test` と生成を行い、狭い画面とパソコンでリンク、検索、印刷を試します。アンケートは新規、初回の再開、更新、復旧、状況不明を切り替えます。本文とコピーした内容が同じか、JavaScript や `FormData` を使えないときは標準の依頼文と条件が読めるかを確認します。

版別の章と更新時の注意は原稿から取り込みます。操作説明や画像の内容までは自動で書き換わりません。公開する本文と画面例に、非掲載のメモや実データが含まれていないことも確認してください。

### 図解と画面例の書き方

図解と画面例は対応する手順と同じ節に置いてください。「画面から探す」には図解の見出しと登録した画面例が並びます。画像の下の「手順へ」を選ぶと、[book.mjs](book.mjs) で指定した章でその画像が最初に出る節へ移ります。指定した章に画像がないと生成を止めます。

図解は引用の中に書きます。見出しを「図解」と全角の空白で始め、項目を2〜4個並べてください。太字の項目名と説明の間に半角の空白を入れ、見出し・項目名・説明にはリンクやHTMLを入れません。

```markdown
> **図解　訪問予定の試算**
>
> 1. **対象を選ぶ** 訪問日と担当者を確認します。
> 2. **試算する** 何件回れるか、薬局にいつ戻れるかを確かめます。
```

番号付きのリストは矢印でつなぎます。すべての項目名に `09:00` のような時刻を使うと時間軸になります。条件ごとに手順が異なるときは、番号の代わりに `-` を使って分岐を示します。リポジトリ上でも順番や条件が分かる言葉を選んでください。

## 正式版を反映する仕組み

[マニュアルのワークフロー](../../../.github/workflows/machisoi-manual.yml)は、既存のサイトを更新します。初回配備と自動更新の有効化は公開の承認後に行います。`MACHISOI_MANUAL_PUBLIC` が `on` でなければ、ビルドと配備のどちらも始まりません。

- 同じリポジトリの `main` で [release-publish](../../../.github/workflows/release-publish.yml) が成功すると、今回の試行で `verify-register` が成功したことと、期限内の `publication-record` を確かめます。タグの作成や下書きだけでは動きません。
- アプリと同じ版の順で安定版タグの上位10件を調べます。公開中の最新の正式版と、登録記録、変更できないリリース、タグ、コミットの対応を照合します。より新しい版の根拠がそろわないときは、古い版へ戻しません。
- `main` にある生成処理で、登録されたコミットの15章、変更履歴、画面例50枚、体験版の設定を読み込みます。変更履歴からは見出し、概要、注意書きと「更新時の注意」を抜粋します。手順との照合用に管理用ガイド5件を取得します。サイトの資料一覧には10件の名前と、関連する節へのリンクを掲載します。ガイドの本文は配信しません。タグ側のプログラムは実行しません。質問と依頼文のロジックは生成側のものです。
- 公開中の `version.json` と同じ版・コミットなら更新を省略します。新しい版では、生成した78ファイルと配備先を再照合し、候補をアップロードした後も版と配備状況を検査します。切り替え後は、全リクエストを受ける Worker の版IDがアップロード時の版IDと一致することを確かめます。公開先の `version.json` のタグとコミットも、今回の公開対象と照合します。

## 公開の承認を得た後の準備

1. `release-publish` が使う `deployment/release-publisher/release-core.json` と `compatibility-payloads.json` がそろい、正式な登録が成功したことを確認します。これらが欠けると登録前に止まります。仮の登録記録や未発表の原稿で代用しないでください。
2. 対象の版に原稿と画面例がそろっていることを確認します。初回だけは公開担当者が `main` の生成処理に `--source` で対象版の資料のルート、`--tag` で `v` 付きの版、`--commit` で対応する40桁のコミットを渡し、内容と `version.json` を照合します。
3. [専用の設定](wrangler.jsonc)で `phcs` の `machisoi-manual` に初回配備します。`workers.dev` を有効にし、プレビューURLと監視は無効にします。Worker の版の注釈 `workers/tag` は [marker](publish.py) と同じ値にします。具体的には、版とコミットを `@` でつないで計算した SHA-256 の先頭16桁に `manual-` を付けます。現行版が一つで配分100%であることと、公開先の `version.json` を照合します。
4. GitHub の環境 `machisoi-manual-public` に `MACHISOI_MANUAL_CLOUDFLARE_ACCOUNT_ID` と `MACHISOI_MANUAL_CLOUDFLARE_API_TOKEN` を登録します。値はリポジトリやログに残しません。配備が許可された範囲を確認してからリポジトリ変数 `MACHISOI_MANUAL_PUBLIC` を `on` にします。

## 更新が止まったら

手動で起動する場合は `main` を選び、`run_id` に最新の正式版を登録した `release-publish` の実行IDを指定します。マニュアル自身の実行IDは使えません。登録記録の期限が切れた、照合に失敗した、版の競合が起きた、といった場合は最新の登録と現在の配備を確認します。判定を省いて再試行しないでください。

切り替え後に応答が途絶えたときは、同じ書き込みを繰り返さず、次を順に照合します。

- 配備ログにある切り替え先と、Cloudflare で配分100%になっている版のID、注釈
- `workers.dev` の有効化、プレビューURLと監視の無効化、配信中の `version.json` の版とコミット
- 目次、依頼文の生成、画面例、更新時の注意、存在しないページへの応答

公開先が同じ版なら処理を省くため、再実行の成功だけでは配備の状態を確認できません。更新を一時停止するときは `MACHISOI_MANUAL_PUBLIC` をオフに戻し、実行中の処理がないかも確認します。停止しても公開済みのサイトはそのまま残ります。

配信と更新の仕様は [Cloudflare の静的アセット](https://developers.cloudflare.com/workers/static-assets/get-started/)、[HTMLの配信規則](https://developers.cloudflare.com/workers/static-assets/routing/advanced/html-handling/)、[GitHub Actions の起動条件](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)、[同時実行の制御](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency)を参照してください。
