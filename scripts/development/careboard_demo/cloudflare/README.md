# 体験版の公開と復旧

体験版は Cloudflare Workers Static Assets で公開します。配るのは静的ファイルだけです。動的なWorker、データベース、追加のログや分析は使いません。

公開先のWorker名とURLは [site.json](site.json)、配信の設定は [cloudflare.config.ts](cloudflare.config.ts) にあります。[deploy.py](deploy.py) は、決めた設定以外が1つでもあれば公開を止めます。

配備には [Cloudflare CLI（cf）](https://developers.cloudflare.com/cf/) を使います。[package-lock.json](package-lock.json) で版を固定しています。初回は配布用のディレクトリを `cf deploy` に渡します。更新では `cf workers versions create` で版を追加し、公開中の版に変更がないことを確かめてから `cf workers deployments create` で配信を切り替えます。

## v1.5.2の初回

[体験版とマニュアルの初回公開](../../../../docs/development/RELEASE_SITES.md)に従います。正式なGitHub Releaseが出ると、`main` に2サイトの検査とビルドだけを依頼します。配備と公開確認はリリース担当者の作業です。旧 `careboard-demo` はアカウントの照合に使い、書き換えません。

## 公開済みの体験版を自動で更新する流れ

v1.5.3以降の正式公開時には、体験版の更新と別に、[マニュアルの更新](../../manual_site/README.md#初回公開とその後の更新)も `main` に依頼します。一方の依頼に失敗しても、もう一方の依頼は続けます。公開後は[両サイトの配信結果](../../../../docs/development/RELEASE_SITES.md)を確認してください。

[careboard-demo](../../../../.github/workflows/careboard-demo.yml) が次の順に動きます。

1. 最新の正式版と公開中の版を比べる。正式版の公開時、`release-publish` の成功時、6時間ごとに調べる。
2. 違いがあれば、正式版のタグから体験版を作り、中身と画面操作を検査する。
3. 検査した成果物をもう一度照合し、Cloudflareに公開する。
4. 公開したURLで、全ファイルの内容と画面操作を確かめる。
5. 壊れていたら、直前の正常な版へ1回だけ戻す。

正式版は番号の新しい順に調べます。GitHubの「Latest」の表示が古い版のままでも、公開済みの正式版とタグを照合します。比べるのは正式版のタグとコミット、体験版の生成器の内容です。関係のない変更では公開し直しません。タグの付け替えや古い版への後戻りを見つけたときは、公開せずに知らせます。

## 段階移行と停止条件

公開は次の順で段階的に進めます。どの段階でも異常を見つけたら `CAREBOARD_PUBLIC` を `frozen` にして止め、必要なら `rollback` で直前の正常な版へ戻します。

1. **公開前の検査**　`careboard-check` で統合候補を検査します。配備が無効な間も、`careboard-demo` の `action=build` で配布物を作れます。
2. **配備の準備**　所有者が `careboard-public` の設定と認証情報を確認し、`CAREBOARD_PUBLIC=on` にします。設定済みなら作り直しません。初回も `on` が必要です。
3. **初回公開と受入確認**　[site.json](site.json) の公開先を確かめます。v1.5.2の正式公開後に、リリース担当者が[2サイトを配備](../../../../docs/development/RELEASE_SITES.md)します。実機（iPhone Safari・Chrome）での確認と復旧訓練（下記）も行います。
4. **旧URLからの導線切替**: 所有者の承認後に README と旧 `127yuta.github.io/hermes-mcs/` の導線を切り替える。旧URLはクエリ・fragment・入力を転送しない移行案内と固定リンクを残し、旧 `kitakyushu.sqlite.gz`・加工DB・NOTICE の参照を維持する。

## 所有者が行う設定

自動公開は、次の設定が終わるまで動きません。

```bash
R=127yuta/machisoi
# main からの実行だけが認証情報を読める environment
gh api -X PUT repos/$R/environments/careboard-public --input - <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST repos/$R/environments/careboard-public/deployment-branch-policies -f name=main -f type=branch
gh secret set CLOUDFLARE_API_TOKEN --env careboard-public --repo $R   # 対象アカウントの Workers を編集する権限だけ
gh secret set CLOUDFLARE_ACCOUNT_ID --env careboard-public --repo $R
gh variable set CAREBOARD_PUBLIC --body on --repo $R
```

| `CAREBOARD_PUBLIC` | 動作 |
| --- | --- |
| 未設定 | 何もしない |
| `on` | 違いがあれば公開する |
| `frozen` | 比較と通知だけを行い、自動公開しない（手動の `rollback` は実行できる） |

## 止める、戻す、復旧訓練

- **自動公開を止める**: `gh variable set CAREBOARD_PUBLIC --body frozen --repo 127yuta/machisoi`
- **前の版へ戻す**: Actionsの `careboard-demo` を `main` で開き、`action` に `rollback` を選んで実行する（`frozen` のまま実行できる）。直前の正常な版へ戻り、戻す前の版は自動では公開されなくなる。
- **再開する**: 直した版は自動で公開される。同じ版をもう一度公開するときは、保留を書いたIssueを閉じる。

戻しても、利用者の端末に残った合成データと地図は消しません。内容が同じファイルは、そのまま再利用されます。

GitHubが使えないときは、対象のアカウントにログイン済みの `cf` で戻せます。GitHub API を参照しないよう、Cloudflare の配備履歴から戻す版の ID を確認して `--version` で明示します。このときは保留が記録されないので、復旧後に `frozen` にしてください。

```bash
demo=scripts/development/careboard_demo
(cd "$demo" && npm ci --ignore-scripts --no-audit --no-fund)
(cd "$demo/cloudflare" && npm ci --ignore-scripts --no-audit --no-fund)
(cd "$demo/cloudflare" && node node_modules/cf/bin/cf workers deployments list --worker machisoi-demo --per-page 100)
GH_REPO=127yuta/machisoi python3 -IB "$demo/cloudflare/deploy.py" rollback \
  --version "<戻す版のUUID>" --evidence "$(mktemp -d)/rollback.json"
```

**復旧訓練（一般公開前に1回実施）**: `frozen` 状態で1つ前の検査済み版への `rollback` と現行版への戻しを行い、`version.json` と画面操作が切り替わること、および端末の地図・合成データが再転送されないことを確認します。

## 知らせと結果の読み方

問題があると、`まちそい体験版の公開で確認が必要` というIssueを1件だけ作ります。同じ問題が続く間は増やしません。最新の正式版が公開され、確認に合格すると自動で閉じます。

| 状態 | 意味 | 公開中の画面 |
| --- | --- | --- |
| `noop` | 違いがない | 変わらない |
| `deployed` | 公開して確認に合格した | 新しい版 |
| `held`、`refused` | 公開の前に止めた | 変わらない |
| `failed` | 公開できなかった | 変わらない |
| `restored` | 新しい版に問題があり、戻した | 直前の正常な版 |
| `restore_failed`、`broken`、`unknown` | 正常に表示できることを確認できない | すぐに確認が必要 |

一時的な通信の失敗だけでは、版を戻しません。2回続けて確認できなかったときに知らせます。記録には、版、照合値、実行番号だけを残します。アカウントの識別子、トークン、入力内容、画面の内容は残しません。

## 手元から公開する（Artifact からの手動再配備を含む）

初回公開が済んだ体験版を、検査済みのArtifactから手動で再配備するときに使います。Macで作ったファイルは圧縮の結果がCIと変わることがあるため、公開しません。CIで作った成果物を使います。

```bash
demo=scripts/development/careboard_demo
work=$(mktemp -d)
export GH_REPO=127yuta/machisoi
gh workflow run careboard-demo.yml --ref "$(git branch --show-current)" -f action=build
# 実行が終わったら、実行番号を入れて成果物を取り出す
gh run download RUN_ID --pattern 'careboard-site-*' --dir "$work"
site=$(echo "$work"/careboard-site-*)
digest=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["digest"])' "$site/careboard-reports/stable-run.json")
(cd "$demo" && npm ci --ignore-scripts --no-audit --no-fund)
(cd "$demo/cloudflare" && npm ci --ignore-scripts --no-audit --no-fund)
python3 -IB "$demo/cloudflare/deploy.py" plan --output "$work/plan.json"
python3 -IB "$demo/cloudflare/deploy.py" deploy --route local --site "$site/site-stable" \
  --plan "$work/plan.json" --digest "$digest" --evidence "$work/deploy.json" --dry-run
```

`--dry-run` を外すと公開します。公開前に、作業ツリーのコミットが成果物の生成に使ったコミットと一致することを確認してください。`deploy.py` 単体ではこの一致を検査しません。違う場合は公開せず、生成元を確認してください。

## 費用と第三者スクリプトの禁止

静的ファイルの配信は、[Workersの料金](https://developers.cloudflare.com/workers/platform/pricing/)で要求数による課金の対象外です。次のものは追加しません: 動的なWorker、Workers Caching、KV、D1、R2、Workers Builds、ログの転送、分析用タグ。

Cloudflare管理画面で Web Analytics の自動挿入やサードパーティースクリプト挿入は必ず無効にします。HTMLが書き換わると `http_check` と監視のハッシュ照合に失敗して検知されます。

請求額はアカウントの利用明細で確かめ、体験版起因の追加課金が 0 円であることを確認します。想定しない課金を見つけたら直ちに `CAREBOARD_PUBLIC` を `frozen` にして原因を調べます。

## 実機で確かめること

CIではパソコン用のChromeとWebKitを使います。次の場合は、iPhoneの通常のSafariとChromeでも別々に確かめてください。最初に公開したとき、端末への保存方法・応答ヘッダー・Pyodideを変えたとき。

1. 初めて開き、処方の追加、訪問マップ、訪問メモの保存ができる。
2. 初期化すると入力が消え、患者100人と73地点に戻る。
3. もう一度開くと、地図の読み込みが短くなる。
4. ブラウザーを終了して開き直しても、前の入力が残っていない。
