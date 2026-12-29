# v1.5.2の体験版とマニュアルを初めて公開したときの手順

**初回の公開は完了しています。以下のコマンドは再実行しないでください。** 当時はリポジトリの改名前です。v1.5.2のタグに含まれる検査ツールは旧名を照合し、改名後のツールは公開対象と異なるコミットからの実行を拒みます。後続版は[リリース手順](RELEASE_NOTES.md)と、この文書の末尾にある自動更新の条件を確認してください。

リリース担当者は[GitHub Releases](https://github.com/127yuta/machisoi/releases)でv1.5.2を公開した後、同じコミットから作った2サイトを順に配備します。タグだけの版、下書き、プレリリースでは配備しません。

| 公開先 | 公開後に確かめること |
| --- | --- |
| [体験版](https://machisoi-demo.phcs.workers.dev/) | 架空の患者の登録、訪問地図、メモの保存、処方履歴、初期化 |
| [利用者マニュアル](https://machisoi-manual.phcs.workers.dev/) | 目次、検索、画面例の拡大、インストール用の依頼文のコピー、過去のマニュアル、変更点 |

この手順は初回のv1.5.2に限ります。[旧体験版](https://careboard-demo.phcs.workers.dev/)は配備先の確認に使います。旧サイト、GitHubの設定、中央登録には書き込みません。

## 1. 公開する版と検査結果をそろえる

1. リリースの準備中に[過去版と変更点を照合](../../scripts/development/manual_site/README.md#過去版と変更点を用意する)し、変更を候補に含めます。公開先、画像、文章、依頼文を確認してください。実データや非公開のメモは使いません。
2. v1.5.2の候補を承認済みの本番環境に適用し、[稼働を確認](../guides/UPGRADE_AGENT.md)します。しばらく運用して問題がないと判断してから、[リリース手順](RELEASE_NOTES.md)に沿ってタグを付け、正式版を公開します。
3. `main` のコミットとタグの指すコミットをそろえ、初回ビルドが終わるまで次の変更は別ブランチに置きます。GitHubの「Latest」の表示にかかわらず、番号が最も新しい公開済みの正式版がv1.5.2であることを確かめます。
4. [配布物を作る処理](../../.github/workflows/careboard-demo.yml)は`released` の通知を受けると `main` にビルドだけを依頼します。タグを付けたときの検査と、`main` でのビルドの結果を確認します。

| 引数 | ワークフローと起動元 | 必要な結果 |
| --- | --- | --- |
| `--ci` | `ci.yml` の `push`、タグ `v1.5.2` | 必須6ジョブがすべて成功 |
| `--install` | `fresh-install.yml` の同じタグの `push` | `standalone` と `hermes` の両方が成功 |
| `--build` | `careboard-demo.yml` の `workflow_dispatch`、`main`、`action=build` | `build` が成功、`resolve` と `deploy` はスキップ。最新の試行に2サイトと検査結果を含む有効な配布物が1件 |

公開対象のコミットを取り出した、変更のない作業ツリーで実行します。GitHub CLIにはリリース、Actionsの結果と配布物、リポジトリ変数、Issueを読む権限が必要です。

```sh
repo=127yuta/machisoi
commit=$(git rev-parse --verify 'refs/tags/v1.5.2^{commit}')
git rev-parse HEAD
git status --short
for workflow in ci.yml fresh-install.yml careboard-demo.yml; do
  gh run list --repo "$repo" --workflow "$workflow" --commit "$commit" \
    --json databaseId,event,headBranch,headSha,status,conclusion,url
done
```

`HEAD` と `commit` が違う場合や、未コミットの変更がある場合は止めます。表に合う各実行の `databaseId` を控えます。リリース通知を受けた実行自体の番号や、検証ブランチの番号は使えません。

ビルド依頼が届かなかった場合は、同じ実行が待機中、実行中、完了済みのいずれでもないことを確かめます。実行が許可されていれば `gh workflow run careboard-demo.yml --repo "$repo" --ref main -f action=build` で依頼し、結果を照合します。`main` が先に進んでいたら配備を止め、別のコミットの配布物を流用しないでください。

## 2. 配布物を照合し、手元で配備を予行する

Python 3.14、Node.js 22.19.0 以降、npm、Chromeを使います。下の `npm ci` で、版を固定した [Cloudflare CLI（cf）](https://developers.cloudflare.com/cf/) も入ります。以下の `CI_RUN_ID`、`INSTALL_RUN_ID`、`BUILD_RUN_ID` には、手順1で確認した実行番号を設定してください。`private` は作業ツリーの外に作り、作業が終わるまで保存します。

```sh
demo=scripts/development/careboard_demo
tool=scripts/development/release_sites.py
private=$(mktemp -d)
(cd "$demo" && npm ci --ignore-scripts --no-audit --no-fund)
(cd "$demo/cloudflare" && npm ci --ignore-scripts --no-audit --no-fund)
python3 -IB "$tool" prepare --work "$private/sites" --commit "$commit" \
  --ci "${CI_RUN_ID:?}" --install "${INSTALL_RUN_ID:?}" --build "${BUILD_RUN_ID:?}"
```

[照合処理](../../scripts/development/release_site_bundle.py)が公開済みの版、タグ、コミット、3つの実行、ZIPのサイズとSHA-256、配布するファイルを確認します。`prepare` は `cf deploy ./site --no-provision --dry-run` で両サイトの配備を予行します。公開先は変わりません。`prepared` が出たら `plan.json` の対象版とコミットを確認します。手元で生成したサイトを公開用のZIPと入れ替えないでください。

## 3. 両サイトを配備して確かめる

配備の承認があること、`CAREBOARD_PUBLIC=on` で公開が保留されていないこと、`cf` で対象のアカウントにログイン済みであることを確認します。認証情報はコマンドや記録に書きません。ここからは公開先が変わります。

```sh
python3 -IB "$tool" publish --work "$private/sites"
```

[配備処理](../../scripts/development/release_sites.py)は旧体験版のv1.5.1でアカウントを照合し、両方の配備先を確認します。両方とも未作成なら、体験版を公開して画面と配信ファイルを確かめた後に、マニュアルを公開します。公開済みのサイトは照合だけです。別の版が動いていれば処理を止めます。

両方の `confirmed` と最後の `both_sites_verified` を確認します。公開先で冒頭の表の操作を試し、URL、コミット、実行番号、両方のWorkerの版IDと確認結果をリリース担当者の記録に残します。

## 途中で止まったとき

`--work` に指定したフォルダと、その中の `events.jsonl` を残してください。送信後に応答が途切れたときは再送せず、配備先と作業記録を照合します。以下のコマンドで両サイトの状態を調べられます。公開先への書き込みはありません。

```sh
python3 -IB "$tool" check --work "$private/sites"
```

- 送信直前の状態確認で止まった場合は、該当サイトの `*.started` と送信の記録がなく、Workerが未作成であることを確かめます。原因を解消したら、同じ作業先で `publish` を再開できます。
- `*.started` が残り、該当サイトの配備結果が分からない場合は、Cloudflareの配備履歴、公開中の版IDと配分、注釈、`version.json` を照合します。印を消したり、新しい作業先を作ったりして再送しないでください。
- 片方が一致し、もう片方が未作成で送信の記録もない場合は、原因を取り除いて同じ作業先で `publish` を再開します。
- 実行のやり直しやタグの移動で根拠が変わった場合は、古い計画を使えません。配備済みの内容と今回の対象を確定してから、対応を判断してください。

## v1.5.3以降は正式公開時に両サイトを更新する

GitHubで正式版を公開すると、[体験版のワークフロー](../../.github/workflows/careboard-demo.yml)が `main` に両サイトの更新を依頼します。タグの作成、下書き、プレリリースでは配信しません。`release-publish` で公開したときは、正式公開の通知が届かなくても、中央登録まで成功すると両サイトがそれぞれ更新を始めます。v1.5.2専用の初回公開手順は繰り返しません。

| 公開先 | 更新の条件 | 更新されないとき |
|---|---|---|
| [体験版](../../scripts/development/careboard_demo/cloudflare/README.md) | `CAREBOARD_PUBLIC=on` で、正式版と現在の配信内容が異なる | 公開先と直前の処理を確認し、必要な場合だけ `main` で `action=reconcile` を実行します。 |
| [マニュアル](../../scripts/development/manual_site/README.md#自動更新の承認を得た後の準備) | `MACHISOI_MANUAL_PUBLIC=on` で、変更できない正式版と検証記録が一致する | v1.5.3は正式版の `release_id`、中央登録を使う版は `verify-register` に成功した実行の `run_id` で照合します。 |

v1.5.3は新規導入とMacでの再導入に限ります。両サイトとも、同じタグとコミットに対するCI・新規導入の結果と、正式版に添付した画像・検証記録を確認します。中央登録済みとは扱いません。マニュアルの自動配信設定が未設置の場合に限り、[担当者による配信](../../scripts/development/manual_site/README.md#v153のマニュアルを担当者が配信する)を使えます。

公開後は[体験版の版情報](https://machisoi-demo.phcs.workers.dev/version.json)と[マニュアルの版情報](https://machisoi-manual.phcs.workers.dev/version.json)を別々に開きます。正式版のタグとコミット、配信中の版のID、配分100%、プレビューの無効化、本文とヘッダーを確認し、各サイトで主な操作を試してください。片方だけ更新された場合は、未更新のサイトと原因を記録します。配備の結果が分からないときは、先に配備履歴を調べてください。
