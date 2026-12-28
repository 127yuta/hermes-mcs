# まちそいのマニュアルサイトを保守する

[利用者マニュアルの原稿](../../../docs/guides/manual/README.md)から、画面例や図解を読める静的サイトを作ります。手順を検索したり、過去版と比較したり、Claude CodeやCodexに渡すインストール用のプロンプトを作ったりできます。Cloudflare Workers の配信先は `https://machisoi-manual.phcs.workers.dev/` です。体験版の `machisoi-demo` とは別の Worker を使います。手元での生成やテストでは、どちらのサイトも公開されません。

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
2. 画面例には[合成データで撮影した画像](../../../docs/screenshots/careboard/README.md)だけを使います。画像を差し替えたら、掲載内容を目で確認し、[screens.json](screens.json) の説明、掲載する章、撮影した版、画像ごとの SHA-256 を更新します。Mac では `shasum -a 256 画像のパス` で計算できます。ファイル名が同じでも値が変わると生成が止まります。章や画像を増減したら [publish.py](publish.py) の取得元と配信ファイルの一覧、テストを一緒に見直します。
3. [作業の入口](../../../docs/guides/AGENT_START.md)や導入方式が変わったら、[回答から依頼文を作る処理](intake.cjs)、[質問と選択肢](survey.mjs)、[回答に合わせて表示を変える処理](survey.js)、[手順との照合](intake.test.mjs)を一緒に直します。回答には自由入力欄を設けていません。コピーするときにだけクリップボードを使います。
4. `npm test` と生成を行い、狭い画面とパソコンでリンク、検索、印刷を試します。アンケートは新規、初回の再開、更新、復旧、状況不明を切り替えます。本文とコピーした内容が同じか、JavaScript や `FormData` を使えないときは標準の依頼文と条件が読めるかを確認します。

版別の章と更新時の注意は原稿から取り込みます。操作説明や画像の内容までは自動で書き換わりません。公開する本文と画面例に、非掲載のメモや実データが含まれていないことも確認してください。

### 図解と画面例の書き方

図解と画面例は対応する手順と同じ節に置いてください。「画面から探す」には図解の見出しと登録した画面例が並びます。画像の下の「手順へ」を選ぶと、[screens.json](screens.json) で指定した章でその画像が最初に出る節へ移ります。指定した章に画像がないと生成を止めます。

図解は引用の中に書きます。見出しを「図解」と全角の空白で始め、項目を2〜4個並べてください。太字の項目名と説明の間に半角の空白を入れ、見出し・項目名・説明にはリンクやHTMLを入れません。

```markdown
> **図解　訪問予定の試算**
>
> 1. **対象を選ぶ** 訪問日と担当者を確認します。
> 2. **試算する** 何件回れるか、薬局にいつ戻れるかを確かめます。
```

番号付きのリストは矢印でつなぎます。すべての項目名に `09:00` のような時刻を使うと時間軸になります。条件ごとに手順が異なるときは、番号の代わりに `-` を使って分岐を示します。リポジトリ上でも順番や条件が分かる言葉を選んでください。

## 過去版と変更点を用意する

「過去のマニュアル」から公開時の本文を、「変更点」から直前の正式版との違いを開けます。過去版の検索対象は開いているページです。v1.5.2では章を組み直したため、スマホの操作、全体検索、訪問ルート、処方登録の4項目を選び、新旧の手順を対応付けました。ほかの版では[見出しごとの比較](revisions.mjs)で最初に違う箇所の前後を表示します。

新しい版を出すときは、CHANGELOGの先頭に対象の版を追加します。正式公開の前に、READMEと導入ガイドの新規取得例（`git clone --branch`）も対象のタグにそろえてください。`npm test` で対象版と取得先を確認できます。

インストール用の依頼文と「詳しい資料」のリンクには `127yuta/machisoi` を使います。公開済みの原稿に旧名が残っていても書き換えません。過去版の表示と新旧の比較では、配布先のURLを省略します。

リポジトリのルートで、公開済みの正式版一覧とタグを照合してください。比較するのは今回の候補を除く全版です。

```sh
private=$(mktemp -d)
git fetch origin --tags
git ls-remote --tags https://github.com/127yuta/machisoi.git > "$private/refs.tsv"
gh api --hostname github.com --paginate --slurp 'repos/127yuta/machisoi/releases?per_page=100' |
  python3 -I -c '
import json, sys
print(json.dumps([
    dict(tag=r["tag_name"], id=r["id"], published=r["published_at"])
    for page in json.load(sys.stdin) for r in page
    if not r["draft"] and not r["prerelease"] and r["published_at"]
]))' > "$private/releases.json"
python3 -IB scripts/development/manual_site/freeze.py \
  --releases "$private/releases.json" --refs "$private/refs.tsv"
```

- 初回確認で直前の正式版だけが未収録なら、一覧と元のタグを確認し、最後のコマンドに `--write` を付けて追加します。既存版が変わったり、リリースとタグが食い違ったりしたら、原因を確かめるまで止めます。
- [版と原稿の一覧](editions.json)、[本文](passages.json)、[画像の一覧](artwork.json)と[画像](artwork/)の差分を確認します。本文が1ファイルの上限（1MiB）を超える場合は、追加する版の先頭から新しいファイルに分かれます。一覧で `startsVolume` が `true` の版には `passages-<タグ>.json` も必要です。`--write` を外して再度照合し、`npm test` とサイト生成を行ってください。公開済みのタグにあるプログラムは実行しません。
- 利用者ガイドがなかった最初の7版には当時のREADMEを収録しました。古いリンクは同じ版の本文内でたどれるものだけを有効にします。再掲載を確認できない画像は説明文だけです。v1.5.2以降の画面例は各版の `screens.json` と照合します。実データがないことと、日付、画像、説明、リンク先がその版のものかを目視でも確認してください。

## 初回公開とその後の更新

v1.5.2の初回は正式なGitHub Releaseを公開してから[体験版とマニュアルの初回公開](../../../docs/development/RELEASE_SITES.md)に進みます。公開に使うのは、2サイトのファイルを一緒に検査してまとめた配布物です。以下の自動更新とは起動条件が異なります。

[マニュアルのワークフロー](../../../.github/workflows/machisoi-manual.yml)は既存のサイトを更新します。配備には体験版と同じ [Cloudflare CLI（cf）](../careboard_demo/cloudflare/package.json) を使います。配信の設定は [cloudflare.config.ts](cloudflare.config.ts) にあります。自動更新は承認後に有効にします。`MACHISOI_MANUAL_PUBLIC` が `on` でなければ、ビルドと配備のどちらも始まりません。

- 同じリポジトリの `main` で [release-publish](../../../.github/workflows/release-publish.yml) が成功すると、今回の試行で `verify-register` が成功したことと、期限内の `publication-record` を確かめます。タグの作成や下書きだけでは動きません。
- v1.5.3以降はGitHubでの正式公開も更新のきっかけになります。[体験版のワークフロー](../../../.github/workflows/careboard-demo.yml)が `main` に渡す `release_id` を最新の正式版と照合します。新規導入とMacでの再導入に限るv1.5.3では、同じタグでのCIと新規導入の結果、公開後に変更できない正式版の添付2件を検証します。中央登録を使う版では、正式公開後に作成された登録記録を探します。該当する記録を1件に絞れなければ配信を止めます。中央登録の完了前なら、登録に成功したときに改めて照合します。
- 中央登録を使うときは登録元の実行、試行、登録記録、正式版を確かめます。配備の順番を待つ間に同じ版が公開された場合は、配信先と版の一致を確認して終了します。
- アプリと同じ版の順で安定版タグの上位10件を調べます。公開中の最新の正式版と、登録記録、変更できないリリース、タグ、コミットの対応を照合します。より新しい版の根拠がそろわないときは、古い版へ戻しません。
- `main` にある生成処理で、登録されたコミットの17章、変更履歴、画面例50枚、体験版の設定を読み込みます。変更履歴からは見出し、概要、注意書きと「更新時の注意」を抜粋します。手順との照合用に管理用ガイド5件を取得します。「詳しい資料」には管理用ガイド10件について、GitHubで同じコミットの原文を読むリンクと、マニュアルの関連する節へのリンクを掲載します。この5件の本文は配信しません。過去版の資料は照合済みの原稿から生成します。タグ側のプログラムは実行しません。質問と依頼文のロジックは生成側のものです。
- 公開中の `version.json` と同じ版・コミットなら更新を省略します。新しい版では生成した全ファイル（v1.5.2では264件）と配備先を再照合し、候補をアップロードした後も版と配備状況を検査します。切り替え後は、全リクエストを受ける Worker の版IDがアップロード時の版IDと一致することを確かめます。公開先の `version.json` のタグとコミットも、今回の公開対象と照合します。

## 自動更新の承認を得た後の準備

1. 中央登録を使う版では、`release-publish` が使う `deployment/release-publisher/release-core.json` と `compatibility-payloads.json` がそろい、正式な登録が成功したことを確認します。これらが欠けると登録前に止まります。仮の登録記録や未発表の原稿で代用しないでください。
2. 初回公開済みの `machisoi-manual` は `workers.dev` を有効にし、プレビューURLと監視を無効にします。1つの版が全リクエストを受け、公開先の `version.json` と版の注釈 `workers/tag` が [marker](publish.py) と一致することを確かめます。
3. GitHub の環境 `machisoi-manual-public` に `MACHISOI_MANUAL_CLOUDFLARE_ACCOUNT_ID` と `MACHISOI_MANUAL_CLOUDFLARE_API_TOKEN` を登録します。値はリポジトリやログに残しません。配備が許可された範囲を確認してからリポジトリ変数 `MACHISOI_MANUAL_PUBLIC` を `on` にします。

## v1.5.3のマニュアルを担当者が配信する

公式リポジトリ `127yuta/machisoi` の変数 `MACHISOI_MANUAL_PUBLIC` が未設定の場合に限り、担当者は承認を得て[専用の配信ツール](install_operator.py)で配信できます。`on` は自動配信用、`off` は配信停止です。ほかの値でも手動配信はできません。

`publish` はアップロードの直前と配信を切り替える直前に `gh` で調べます。変数の一覧を読めることと、指定の変数が見つからないという GitHub の応答（HTTP 404）を確認します。どちらかが不明な場合や、配信アカウントの照合に失敗した場合は、その時点で処理を止めます。

`prepare` と `check` は変数の設定にかかわらず実行できます。対象のマニュアルがすでに公開されていれば、`publish` も配信内容と配信先を確認するだけです。

1. 公開済みの正式版、公式のmain、作業場所のコミットが一致することを確認します。リポジトリの外に所有者だけが使えるディレクトリを用意します。
2. `prepare` に `--work`、`--commit` と `--release-id` を指定します。現在の配信先と公開するファイルを確認します。
3. 同じ `--work` で `publish --confirm-human --reason` に承認理由を添えて実行します。続いて `check` を実行し、配信内容と配備先を照合します。結果が不明なら新しいディレクトリでやり直さず、`~/.machisoi-manual` に残した記録と公開先を照合してください。

## 更新が止まったら

ワークフローを手動で起動する場合は `main` を選びます。v1.5.3では `release_id` に正式版のIDを指定し、`run_id` を空欄にします。中央登録を使う版では `run_id` に最新の正式版を登録した `release-publish` の実行IDを指定し、`release_id` は空欄にします。マニュアル自身の実行IDは使えません。登録記録の期限が切れた、照合に失敗した、版の競合が起きた、といった場合は最新の登録と現在の配備を確認します。判定を省いて再試行しないでください。

切り替え後に応答が途絶えたときは、同じ書き込みを繰り返さず、次を順に照合します。

- 配備ログにある切り替え先と、Cloudflare で配分100%になっている版のID、注釈
- `workers.dev` の有効化、プレビューURLと監視の無効化、配信中の `version.json` の版とコミット
- 目次、依頼文の生成、画面例、過去のマニュアル、変更点と更新時の注意、存在しないページへの応答

公開先が同じ版なら処理を省くため、再実行の成功だけでは配備の状態を確認できません。更新を一時停止するときは `MACHISOI_MANUAL_PUBLIC` を `off` に設定し、実行中の処理がないかも確認します。停止しても公開済みのサイトはそのまま残ります。

配信と更新の仕様は [Cloudflare の静的アセット](https://developers.cloudflare.com/workers/static-assets/get-started/)、[HTMLの配信規則](https://developers.cloudflare.com/workers/static-assets/routing/advanced/html-handling/)、[GitHub Actions の起動条件](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)、[同時実行の制御](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency)を参照してください。
