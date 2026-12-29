# GitHub の使い方（ラベル・版・issue・PR）

この文書は、hermes-mcs の今後の更新を GitHub の issue・PR・ラベルで管理するための約束です。
ラベルの定義の正本は [`.github/labels.json`](../../.github/labels.json) です。

## まず見る場所

| 知りたいこと | 開く場所 |
|---|---|
| 全体の計画 | ラベル [`roadmap`](https://github.com/127yuta/machisoi/issues?q=is%3Aopen+label%3Aroadmap) の issue |
| 自分（Yusukeさん）がやること | [`要オーナー対応`](https://github.com/127yuta/machisoi/issues?q=is%3Aopen+label%3A%E8%A6%81%E3%82%AA%E3%83%BC%E3%83%8A%E3%83%BC%E5%AF%BE%E5%BF%9C) |
| 今すぐ出すもの | [`即時適用`](https://github.com/127yuta/machisoi/issues?q=is%3Aopen+label%3A%E5%8D%B3%E6%99%82%E9%81%A9%E7%94%A8) |
| 次の版に入るもの | [版ラベルの一覧](https://github.com/127yuta/machisoi/labels)から次の版のラベルで検索（今どの版かは [#926](https://github.com/127yuta/machisoi/issues/926) を確認） |
| Mac での作業が要るもの | [`要実機作業`](https://github.com/127yuta/machisoi/issues?q=is%3Aopen+label%3A%E8%A6%81%E5%AE%9F%E6%A9%9F%E4%BD%9C%E6%A5%AD) |
| まだ振り分けていない issue | [`要トリアージ`](https://github.com/127yuta/machisoi/issues?q=is%3Aopen+label%3A%E8%A6%81%E3%83%88%E3%83%AA%E3%82%A2%E3%83%BC%E3%82%B8) |

## ラベルの種類

ラベルは版・対応・変更箇所・大きさ・種別に分かれます。1つの issue・PR に、軸ごとに必要なものを付けます。

| 軸 | ラベル | 付け方 |
|---|---|---|
| **版**（どの版で出すか） | `即時適用`・`v1.2.0`・`v1.2.2`・`v1.3.4`〜`v1.13.0`・`版未定` | 人が1つだけ付ける。版が決まったら付け替える |
| **対応**（誰が何をするか） | `要オーナー対応`・`要実機作業`・`要再起動`・`要トリアージ`・`安全ゲート` | 人が必要なだけ付ける。`安全ゲート` は `ci/gates.py` などの変更で自動でも付く。自動では外さず、確認後に人が解除する |
| **状態**（Issueの進行状況） | `実装案作成済み`・`PR作成済み`・`実装済み:リリース待ち` | `実装案作成済み` はコードに基づく実装案をIssueコメントに投稿した後に付ける。`PR作成済み` は対応するPR（Draft含む）を作成したIssueに付け、`実装済み:リリース待ち` は `release/<版>` ブランチへマージ済み（`main` 未マージ）の Issue に付けて二重着手を防ぐ。いずれも Issue は開いたままにし、承認・担当割当・自動化の起動を意味しない |
| **領域**（どこを変えるか） | `収集`・`抽出`・`患者コンテキスト`・`意味解析`・`LLM`・`通知`・`スタンプ`・`homecare`・`保存基盤`・`運用・導入`・`文書`・`CI・開発` | PR は変更したファイルから自動（[`.github/labeler.yml`](../../.github/labeler.yml)）。issue は人が付ける |
| **大きさ** | `size: XS`〜`size: XL` | PR の変更行数から自動（50・200・500・1000行で区切る） |

種別も `.github/labels.json` で色・説明を管理します。`bug` は不具合、`enhancement` は新規機能、`improvement` は既存改善、`refactor` は挙動不変の整理です。性能改善には `performance` を併用できます。`documentation` は文書作業という種別、`文書` は変更箇所です。

### 版のラベルの意味

- `即時適用`: 期限切れや停止を避けるため、通常の版を待たずに出すもの。例: クラウド料金表の再確認。
- `v1.2.0`: その版に入れると決めたもの。版のラベルと同名のマイルストーンもあり、完了率を見られます。ただしラベルとマイルストーンの関連付けは自動ではありません。版が決まった issue・PR には両方を個別に設定し、版の変更時も両方を見直します。マイルストーンは計画中の版と、所有者が決めた版にだけ作るため、版ラベルの数とは一致しません。
- `v1.3.4`〜`v1.13.0`: 版の割当の正本は各 issue のラベルで、実装順は [#926](https://github.com/127yuta/machisoi/issues/926)（全体の実装順と受入判定）を見ます。この範囲の版はラベルだけで管理します。同名のマイルストーンは labels-sync が定義から作りますが、open の issue は紐づけていません。
- `版未定`: 計画には入っているが、版はまだ決めていないもの。

ラベルを付けても merge・リリース・配備の承認にはなりません。それらは今までどおり Yusukeさんが明示した範囲だけ行います。

## 作業の流れ

issue の作成・編集やラベルの操作は、許可された範囲で行います。版の実装依頼で進めてよい範囲は下の「バージョン別ブランチと事前 PR の運用」で確認してください。

1. **issue を作る**: テンプレート（不具合・機能/改善）を選ぶと `要トリアージ` と仮の種別ラベル（`bug` または `enhancement`）が付きます。患者名・投稿本文・秘密値は記載せず、実データのログ・画面・スクリーンショット・添付ファイルは匿名化したものも含め掲載しません。再現例は完全合成にしてください。白紙の issue は作れません。脆弱性・秘密情報・データ取扱いの問題は issue にせず、非公開の脆弱性報告（`SECURITY.md`「報告」）を使います。
2. **振り分ける**: `bug` は不具合、`enhancement` は新しい機能、既存機能の改善は `improvement` です。種別が違う場合は現在の種別ラベルだけを外して正しいものに付け替え、他の軸のラベルは残します。版（`版未定`を含め1つ）・領域・必要な対応を選び、分類が終わってから `要トリアージ` を外します。大きな計画は `roadmap` の issue の子 issue（sub-issue）にします。
3. 版の実装は下の「バージョン別ブランチと事前 PR の運用」に従い、`release/<版>` 向けに 1 Issue ≒ 1 PR の Draft PR を積み上げ、完成時に `release/<版>` から既定ブランチの main へ通常の PR（非 Draft）を1本出します。
   PR タイトル先頭に `[vX.Y.Z]`（版対象の場合）を付け、テンプレートの「概要・実装予定バージョン・関連・取り込み先・利用者への影響・更新時の操作・検証」を埋めます。版のラベルは1つです。領域と size は自動で付きます。
   連続した push で前の CI が取り消されるため、分かっている修正はまとめて push します。消費時間の調べ方は [VERSION_MAINTENANCE.md](VERSION_MAINTENANCE.md)「CI の消費を測る」を参照してください。
4. main へのマージとリリースはそれぞれ承認を得てから行います。main にマージすると、PR 本文で解決を指定した issue が自動で閉じます。リリースは `release-mcs` skill と [RELEASE_NOTES.md](RELEASE_NOTES.md) の手順に従います。
5. 配備や再起動にも別の承認が必要です。`要実機作業`・`要再起動` の付いた変更は配備後に必要な gateway・LINE WORKS アダプターの再起動まで済んだか確認します。

版の実装を始める前の整備（リファクタリング・デッドコードの削除・不要なテストの削除）は [版の開始前の整備](VERSION_MAINTENANCE.md) の標準手順に従います。各版の実行計画の issue には、入口の条件としてその版の整備の issue を入れます。

## 修正済み issue の close

- GitHub の issue は完全削除（delete）せず、履歴とコミット・PR からの参照を保つため close します。
- main 向けの PR（`release/<版>` → `main` の最終リリース PR を含む）で全体を解決する issue ごとに、本文に `Closes #番号` を繰り返します。`release/<版>` へのマージでは自動で閉じないため、Draft PR 作成時に `PR作成済み`、`release/<版>` 合流時に `実装済み:リリース待ち` ラベルを付けて二重着手を防ぎます。
- `release/<版>` 向けの個別 PR・補助 PR・一部対応には `Related: #番号` を使います。実機作業や再起動が残る issue も開いたままにします。
- `issue-status` の「グループへ統合済み」は既存の `group/*` 向け PR の表示です。版への直接合流は Git の履歴で確かめます。
- 手で close するときは、修正の commit と `ファイル:行`、動作を確かめた commit をコメントに書いてから close します。
- 一部だけ直した issue には残りをコメントします。実機作業や再起動の待ちがなく、残りを新しい issue へ切り出した場合は元の issue を閉じてもかまいません。
- 追跡の issue は、子がすべて close されるか、別の issue へ移されたら close します。
- リリース前にその版で開いている issue を照合し、未修正・`release/<版>` 実装済みで最終 PR の `Closes` 列挙済み・次の版へ回すと記録済み・実機作業や再起動待ちのどれに当たるか確かめます。

## バージョン別ブランチと事前 PR の運用（旧「実装グループ」からの改定）

リリース時の統合・レビュー負担を減らすため、版ごとに `release/<版>` ブランチを作り、その上で 1 Issue（または小単位）= 1 PR の Draft PR を事前に積み上げます。最終的に `release/<版>` から `main` へ通常 PR を1本開いて一括確認・公開します（所有者 2026-12-29 改定）。

**版の実装を依頼されたとき**は、その版のブランチの作成、独立レビュー・静的検査・CI を通過した `release/<版>` 向け PR の作成および `release/<版>` へのマージ、最後の `main` 向け通常 PR 1本の作成まで進めてかまいません（所有者 2026-12-29 承認）。ローカル限定や commit・push・PR の禁止を優先します。
`main` へのマージ、自動マージの予約、tag、Release 公開、配備、常駐サービスの再起動、本番や実データの変更、force push には別の承認が要ります。

版を待たない緊急修正（`即時適用`）と1本で済む小さな修正は、従来どおり許可を得て main 向けに個別の通常 PR を出します。他者が管理するリポジトリではその手順に従い、調査・レビューだけの依頼は読取りに限ります。
所有者が `担当:*` で個別に委譲した Issue は `AUTOMATION.md` に従い、その範囲だけ担当用ブランチへ push して main 向けに通常の PR を出します。版内の作業分担には使いません。`release/` に担当ブランチ用の停止や自動修復が働くとは限りません。

1. **バージョンブランチと着手順を決めます。** 対象 Issue は **実装予定バージョンが数値順で最も若い版**（`即時適用` → `v1.5.3` → `v1.5.4` → `v1.7.0` → … → `v1.10.0` → … → `版未定`。文字列順ではなく `(major, minor, patch)` の数値昇順）から順に着手します。同一版内では依存順（先行差分なし優先）→ Issue 番号昇順で選び、先行版に着手可能な Issue が残っている間は原則として後続版へ飛び越えません（残りがすべて `PR作成済み`・`実装済み:リリース待ち`・`要オーナー対応`・`要実機作業`・`roadmap`・`保留`・`情報待ち`・既存 open PR でブロック中の場合のみ次版へ進みます）。
   `release/<版>` は、直前版が公開済みなら `origin/main`、未マージの先行版に依存するなら直前の `origin/release/<前版>` から1本作ります。着手前に `.github/workflows/` の push トリガーを調べ、`release/*` への push で CI や配備が動かないことを確認します。前版が更新・マージされたら `git merge` で追従し、rebase や force-push はしません。同時に先行させる版は最大2版を目安にします。
2. **1 Issue ≒ 1 PR の粒度で作業ブランチを切ります。** `origin/release/<版>` から worktree ごとに作業ブランチを切り、レビュー可能なサイズ（`size: S`〜`M` 目安。Devin Review 等のサイズ上限を超えない範囲）で実装します。
   - **同一領域・共有ファイルの直列化**: 同じ画面群・SQL migration 連番（`00xx_*.sql`）・`local_chat_script_manifest` を触る Issue 同士は並列に PR を乱立させず、前の PR が `release/<版>` に合流してから次を作るか、依存 PR を base にします。独立した別領域の Issue は順に PR を作成できます。
   - **生成物の分離**: 挙動変更がある PR は固有ファイル名（例: `changes/v154-<issue番号>-<slug>.json`）を実装と同じ commit に同梱します。`README.md` の `GENERATED:release`、`docs/development/DEVELOPMENT.md` の生成表、`deployment/sdc-release-owner.json` は個別 PR で更新せず、最終リリース PR でまとめて更新します。
3. **手元の確認と独立レビューを通し、Draft PR を作成します。**
   - 書き手とは別のモデル（または別会話）で先端 SHA と差分を独立レビューし、静的検査（`make lint`・`python3 ci/gates.py`・`python3 ci/mine_gates.py --check`・`python3 ci/local_chat_script_manifest.py`・`python3 scripts/development/release_notes.py check --base origin/release/<版>`・`python3 scripts/development/update_readme.py --check` 等）を通します。画面を変えた場合は完全合成データで変更前後の実画面比較と `check_design_tokens.py` を実施します。
   - **`release/<版>` 向けの個別 PR は Draft PR として作成します。** `ci/ci_scope.py` が Draft PR のテストを省略し、`coderabbit-autofix.yml` も Draft 中は起動しないため、大量の事前 PR による CI 消費・API レート上限枯渇・Autofix 競合を防ぎます。
   - **必須記載**: PR タイトル先頭に `[vX.Y.Z]` を付け、同名の版ラベル（例: `v1.5.4`）と、本文の「実装予定バージョン: `vX.Y.Z`」「`Related: #番号`」を必ず記載します。作成後、対象 Issue に `PR作成済み` ラベルを付けます。
4. **独立レビューと CI の通過後に `release/<版>` へマージします。**
   - コンフリクト渋滞を防ぐため、**現在の head SHA で①独立レビューの承認・②手元の静的検査・③GitHub Actions の CI 通過をすべて満たした PR は、AI が該当の `release/<版>` ブランチへ merge commit（`--match-head-commit`）でマージしてかまいません**（所有者 2026-12-29 承認。衝突・CI 失敗・未解決指摘がある場合はマージせず残し `PR作成済み` を付けます）。
   - **CI 合格の厳密定義**: `agent-control.yml`（`merge-gate`・`merge-ready`）と `main-sync.yml` は `base == main` の PR のみ対象です。`release/<版>` 向け PR では、`ci.yml`（`lint`・`hygiene`・`pytest-linux`・`standalone-sdk`・`incident-gates`・`hermes-integration`・必要時の `pytest-macos`）と `release-notes.yml` が現在の head SHA で `success` であり、`failure`・`cancelled`・未完了が 0 件であること（`skipped` 許容は `ci/ci_scope.py` の対象外のみ）を直接確認してからマージします。
   - **head SHA 変更時の再レビュー必須**: 追加 push 等で head SHA が変わった場合は、旧 head のレビュー承認や CI 結果を流用せず、新 head で独立レビューと CI 通過を再確認してからマージします（`coderabbit-autofix.yml` の自動有効化は `base == main` のみに限定）。
   - **保護対象・安全ゲートの人間確認維持**: `安全ゲート` ラベルが付いた PR、または `.github/`・`ci/`・`SECURITY.md`・`AGENTS.md`・`deployment/`・テスト削除/skip を含む PR は、CI 通過後であっても AI が `release/<版>` へマージせず所有者の確認待ちに残します。`release/<版>` へのマージには `main` マージの承認を含めません。
   - `release/<版>` にマージされた Issue は `PR作成済み` を外して `実装済み:リリース待ち` ラベルを付け、別作業での二重着手を防ぎます。
5. **完成後に `release/<版>` から `main` へリリース PR を1本開きます。**
   - 最新の `main` を `git merge origin/main` で取り込み、静的検査と生成物（`README.md` 等）を揃え、取り込んだ全 Issue の `Closes #番号` を本文に列挙して **通常 PR（非 Draft）** を1本開きます。
   - 必須 CI 6 lane を実行し、失敗は `release/<版>` で直して再検証します。`main` へのマージ・tag・Release・配備には個別の明示承認が必要です。マージ後は不要になった worktree を片付けます。

### 定期実行・継続 PR 作成の安全ルール

スケジュールタスク等で Issue から PR を継続作成・`release/<版>` へ統合するときは、コンフリクト渋滞・API 枯渇・ディスク圧迫・空回りを防ぐため、以下を必須とします（所有者 2026-12-29）。

1. **実行前ガード（ディスク容量・API 残量・先行版追従）**
   - ローカルディスクの空き容量が **10GB 未満** なら新規 worktree を作らず警告のみ報告して停止します。
   - `gh api rate_limit` の core 残量が **500 未満** ならスキップします（`#1358` 対策）。
   - `git fetch origin` で直前版（`origin/release/<前版>` または公開済みの `origin/main`）に新規コミットが積まれていないか確認します。遅れている場合は、衝突のない単純 `git merge` で追従し静的検査を通せる場合のみ `release/<版>` を最新化して push し、衝突がある場合は無理に解消せず報告して停止します。
2. **既存 PR の回収マージ・CI 失敗の修正優先（試行上限 3 回）**
   - 新規 Issue へ進む前に、対象 `release/<版>` 向けの既存 open PR を確認します。
   - 現在 head で独立レビュー承認・静的検査・CI 通過をすべて満たし、かつ保護対象（`安全ゲート`・`.github/`・`ci/`・`SECURITY.md`・`AGENTS.md`・`deployment/`・テスト削除/skip）に該当しない PR があれば、`--match-head-commit` で `release/<版>` へマージし、対象 Issue のラベルを `PR作成済み` → `実装済み:リリース待ち` へ付け替えます。
   - 既存 open PR で CI が失敗している場合は、新規 PR を増やす前に失敗ログを確認して修正します。ただし **同一 PR での CI 修正は最大 3 回まで** とし、上限を超えたら `修正待ち`＋`保留` ラベルと原因コメントを付けて止まり、別 Issue へ移ります。
3. **未マージ PR の滞留上限（安全弁）**
   - 回収後も対象 `release/<版>` 向けの未マージ open PR が **6 本以上** 滞留している場合は新規作成を一時停止し、滞留 PR 一覧を報告して終了します。
4. **二重着手防止とファイル衝突回避**
   - 着手前に全 open PR の本文から `Related: #<番号>` / `Closes #<番号>` を機械抽出し、該当 Issue および `PR作成済み`・`実装済み:リリース待ち` ラベル付き Issue を必ず除外します。
   - 同一 `release/<版>` 向け open PR の変更ファイル一覧（`gh pr view --json files`）を確認し、変更予定ファイルが重なる Issue は見送って独立した Issue を選びます（特に `pharmacy_instructions.py`・`pharmacy_prescriptions.py`・`pharmacy_lines.js`・`homecare.css`・`ci/local_chat_scripts.json`・SQL migration 連番）。
   - PR を作成したら、対象 Issue に `PR作成済み` ラベルを付けます。
5. **失敗・仕様不明時の撤退ルール**
   - 1 回の定期実行で新規作成する PR は最大 1 本です。仕様不明・前提矛盾・手元テスト 3 回失敗・独立レビューで解決できない設計判断に当たった場合は、無理に PR を作らず Issue にブロック理由をコメントして `保留` ラベルを付け、作業用 worktree を片付けて終了します。
6. **作業用 worktree の即時片付け**
   - ブランチを push して PR を作成したあと（および修正 push・撤退時）は、未コミット変更が無いことを確認して作業用 worktree（`~/.mcs-wt/<作業名>`）を `git worktree remove` で片付けます（リモートブランチに作業内容が保持されるため安全です。他作業の worktree は触りません）。

### worktree の作成と片付け

```bash
# version は対象版、base_ref は origin/main または直前の origin/release/<前版>。既存のブランチや worktree は再利用する。
git fetch origin
git worktree add --no-track -b "release/${version:?}" "$HOME/.mcs-wt/release-$version" "${base_ref:-origin/main}"
git worktree add --no-track -b "feat/v${version//./}-${issue:?}-${slug:?}" "$HOME/.mcs-wt/v${version//./}-${issue}-${slug}" "origin/release/$version"
# 既存のブランチに worktree がなければ: git worktree add <保存先> <branch>
git worktree remove "$HOME/.mcs-wt/v${version//./}-${issue}-${slug}"  # push・PR作成後。未commit変更があれば止まるので確かめてから
git worktree prune  # 手で消したフォルダの登録を掃除。対象を確かめてから使う
```

## ローカルとリモートの定期統合（consolidation）

未統合の作業と、マージ後に不要になったブランチや worktree を定期的に確認します。版の実装依頼だけでは main へのマージやリモートブランチの削除はできません。

1. main へのマージが承認された PR は `AUTOMATION.md` に従って1件ずつ扱います。
   直前のマージで main が更新されると、次の PR で main の取り込みと CI の再実行が必要になることがあります。
   各 PR が最新の main を取り込んでいることを確かめ、現在の head で必須チェック、`merge-gate`、レビュー、`merge-ready/<PR番号>` の状態を確認します。
   同じ head でも、別の PR の判定や番号のない旧形式の判定ではマージしません。
   マージ条件を迂回せず、`--match-head-commit` で確認した head を指定します。
   `AGENTS.md` などの保護対象を変えると、`merge-gate` が成功しても `merge-ready/<PR番号>` は人の判断が必要なため `failure` になります。自動マージの別経路は最新 main の取り込みを保証しないため、必ず確認します。
2. `python3 scripts/development/consolidate_local.py` は既定の dry run でも fetch します。通信できる範囲で候補を調べ、リモートの削除を含めて対象と権限を確かめたうえで、必要な場合だけ `--apply` を使います。
   削除候補は `origin/main` に取り込み済みのものに限ります。未コミットの変更や ignore 対象がある worktree、開いている PR のブランチ、セッション管理下（`.t3/`）の worktree は残します。リモートブランチは PR がマージ済みの場合だけ削除候補になります。
   `release/` と `group/` は削除候補にも未統合の一覧にも出ません。別に所在と履歴を確かめ、合流済みで不要になった自分の worktree とブランチだけを権限の範囲で片付けます。
3. 同じスクリプトは適用時に、どの worktree にも取り出していないローカルの main が `origin/main` より遅れているだけなら fast-forward します。先行や分岐があれば固有の commit を報告します。未 push の作業を reset で消しません。

手元だけの作業を見つけたら、担当・対象の版・未統合の差分・保留理由を先に報告します。版内の作業はその版に集め、版外の作業は承認された範囲で扱います。保留かどうか不明なら、確認が取れるまで push や PR 作成を控えます。

## 補助PR・検証結果の管理

- 上流PRのbranchをbaseにする補助PRは、上流番号、基準head、取り込み順を記載します。上流PRには `Related: #番号` を使い、誤って閉じるおそれのある `Closes/Fixes #PR番号` は使いません。
- 上流が更新されたら差分・競合・検証対象を再確認します。旧headのCI成功を新headの成功として扱いません。
- ローカル検証・GitHub CI・実機検証を分け、成功/失敗/未実行と対象headを残します。既存失敗は同じ条件でbaseと比較します。
- Issueには実ログ・画面・添付や匿名化した実投稿を載せず、固定エラーコード・時刻・件数・技術状態と完全合成の再現例だけを記載します。
- PR作成やCI成功はmerge・配備の承認ではありません。取り込み前に最新headと承認範囲を確認します。

根拠: [GitHub公式: PRとissueの関連付け](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)（2026-11-16確認）。

## ラベルの追加・変更

`.github/labels.json` を編集して main に入れると、[`labels-sync`](../../.github/workflows/labels-sync.yml) が GitHub のラベルの色・説明を揃え、無いマイルストーンを作ります。
定義から外したラベルとマイルストーンは自動では消しません（付いている issue を失わないため）。不要になったら GitHub の画面で消します。
次の版（例: v1.2.1）を足すときは、`labels` と `milestones` の両方に1行ずつ足します。

Issue/PR への一括ラベル追加・削除は、定義変更とは別の提案にします。提案には対象の Issue/PR 番号と件数、追加・削除するラベルの差分を明記し、適用直前に対象と件数を再取得して確認します。既存ラベルを全置換・上書きせず、対象・ラベル・操作範囲を明示した承認なしに変更しません。

自動付与のワークフロー（[`labeler`](../../.github/workflows/labeler.yml)）は `pull_request_target` で動き、base 側の設定だけを読みます。PR のコードは checkout も実行もしません。

### 自動付与の境界と検証

- 領域ラベルは現在の変更ファイルと同期し、base ブランチ変更時も再評価します。
- 導入前から開いている PR を一括で分類し直す処理はありません。導入後の作成・新しい commit・再オープン・レビュー準備完了・base 変更イベントで評価します。ラベル同期 workflow を実行しても、既存 PR のラベル付与やマイルストーンへの関連付けは行いません。既存 PR は必要なときに個別に確認し、分類のためだけに閉じ直したり空 commit を作ったりしません。
- [`labeler-safety.yml`](../../.github/labeler-safety.yml) の `安全ゲート` は追加のみです。手動で付けたものも、対象ファイルを差分から取り除いた場合も自動では外しません。リスクを確認してから人が解除します。すべての安全上の変更をファイル名だけで判定できるわけではないため、ほかのファイルでも必要なら手動で付けます。
- 回帰テストは `scripts/run_tests.sh tests/meta/test_github_labels.py` で実行します。合成データとスタブだけを使い、実際のラベル・issue・PR は変更しません。
- main に入る前のローカル検証は GitHub 上の実動確認とは別です。merge 後の次の PR イベントで領域・size の付与と安全ゲートの保持を確認します。

参考（2026-11-16確認）: [OpenClaw の labeler workflow](https://github.com/openclaw/openclaw/blob/727ef18dc214127ed3cf8d8cd06b57d5e38f9e84/.github/workflows/labeler.yml) の領域同期・base 変更時の再評価を参考にしました。組織用 GitHub App・秘密鍵・追加権限は導入しません。[actions/labeler 固定版](https://github.com/actions/labeler/blob/bf12e9b00b37c5c0ca2b87b79b2daf7891dbda13/README.md) の `sync-labels` は不一致の設定対象ラベルを削除するため、手動判断も含む安全ゲートは別設定で保持します。

## 色と状態の読み方

- 青: 変更箇所（収集・抽出・通知など）。名前の「領域:」接頭辞は付けません。
- 紫: リリース予定版。緊急の「即時適用」は赤。
- 黄: 対応・待機状態。「CI待ち」「修正待ち」「依存PR待ち」は現状を確認して付け、解消後に外します。
- 赤: 安全上の注意。緑: マージ前の確認済み判定。これらの名前・付与条件・承認要件は変えません。
- 青緑: 計画・整理の種別。灰色の濃淡: 変更規模（XSからXL）。色だけで判定せず名前・説明を読みます。

`rename_from` のある定義は、同期時に既存ラベルそのものを改名します。削除・再作成しないため、過去のIssue/PRとの紐づけを保持します。
旧名と新名が両方存在する場合は同期を停止し、付与先を確認するまで統合・削除しません。
ロールバックは同じ方式で新名から旧名へ戻し、自動付与設定も同じ変更で戻します。


### 移行の検証と同時操作の制約

`python3 scripts/development/check_labels_sync.py` で実際の同期Bashを状態付きの偽`gh`に対して実行します（bash・jqが必要）。CIのhygieneでも実行し、旧名・移行済み・空一覧・名前衝突・一覧取得失敗・改名失敗・部分移行後の再実行・一覧取得後の宛先作成競合を検証します。実サービスへのアクセスやラベル変更はしません。

同期は複数ラベルを一括で確定するトランザクションではありません。途中失敗時は成功済みの改名が残り、再実行は最新一覧から残りを処理します。改名後に旧名が別途作られた場合など、新旧名が併存すれば再実行も停止します。付与先を確認せず削除・統合しません。

`concurrency: labels-sync` はこのワークフロー同士だけを直列化し、GitHub画面・API・labelerなど別の書き手をロックしません。移行中はラベル定義の手動編集・外部同期を避け、進行中の旧設定labelerがあれば完了を待ってください。実行直前の一覧確認後の競合も完全には排除できず、色・説明は定義を正として上書きします。移行後に旧名の再作成とIssue/PRの付与先を確認してください。上記の競合テストは宛先名が新規作成される場合の停止だけを保証し、すべての並行操作や実GitHub上での整合性を保証するものではありません。


### 種別の選び方と検索

調査は `research`、検証作業は `QA`、依存更新は `dependencies`、リリース準備は `release`、互換性を壊す変更は `breaking change` を使います。変更箇所・版・待機状態とは別軸で、意味のあるものだけを併用します。検証・リリースのラベルは合格や実行許可を示しません。`performance` は改善前後の測定条件と結果、`breaking change` は影響と移行・復旧方法を本文に記載します。

種別の色は不具合・互換性注意が赤、新規機能・リリース準備が緑系、改善・文書が青、調査・性能が紫系、検証が橙、依存更新が灰です。緑色だけでマージ可と判断しません。

検索例:
- `is:open label:bug` 不具合（緊急とは限らない）
- `is:open label:research` 調査中
- `is:open label:"breaking change"` 移行判断が必要
- `is:pr is:open label:"CI待ち"` CI待ち

参考: [GitHubラベル管理術（Qiita）](https://qiita.com/tzp/items/76a8e7dd5f0f1305d5ae)（2025-12-24更新、2026-11-16確認）。種別の区別・説明と色の統一・検索を採用しました。`STORY/projects` は既存 `roadmap` と子Issueで代替し、環境ラベル `to develop/staging/master` は現在の実運用と一致しないため追加しません。未使用期間だけを理由にラベルを自動削除せず、管理時間の削減率など記事の効果は当プロジェクトで未検証です。


### 変更分だけの定義同期

同期は全ページのラベル定義を読み、名前・色・説明に差がある定義だけを書き込みます。同じ定義の再実行は書込みゼロです。新規ラベルは作成し、色または説明だけの変更はその項目だけ更新します。名前の移行は既存オブジェクトの改名を使い、Issue/PR の付与一覧を消去・全置換しません。定義外の手動ラベルは保持します。

改名後は一覧を再取得して比較します。取得失敗や不正な応答は空一覧と扱わず停止します。新規作成時に強制上書きしないため、並行作成との衝突も停止します。ただし API の比較と更新は不可分ではなく、別の書き手が同じ項目を変更する競合までは排除できません。途中で失敗した改名・更新は残るため、原因確認後に再実行して残りの差分を反映します。

PRのファイル分類にはactions/labelerを使います。sizeの自動付与では、不要なsizeだけ除去し、不足するsizeだけ追加します。


## 待ち理由と影響分類

| 上流の概念 | このリポジトリで使うラベル | 確認・解除の基準 |
|---|---|---|
| needs-repro | `要再現確認` | 合成の再現条件・期待値・実際の結果が揃ったら解除 |
| needs-reporter | `情報待ち` | 本文に必要な情報と回答者を書き、情報が揃ったら解除 |
| needs-decision | 既存 `要オーナー対応` | 所有者の判断が必要なものに限る。判断内容は本文で管理 |
| hold | `保留` | 本文に理由・再開条件を書く。条件が満たされたことを確認して解除 |
| automation | `影響:自動化` | 定期実行・CI・自動処理の発火条件、再試行、重複をレビュー |
| compatibility | `影響:互換性` | API・設定・保存形式・旧版復旧の互換性をレビュー。破壊的なら既存 `breaking change` も付ける |
| message-delivery | `影響:通知配送` | 配送・重複防止・配信記録・再送をレビュー。見た目だけの変更には付けない |
| session-state | `影響:状態管理` | 永続状態・復旧・セッションの整合性をレビュー |
| security-boundary | 既存 `安全ゲート` | 既存の付与条件を維持し、同義の合格ラベルを増やさない |

待ち理由は黄、影響分類は橙です。`影響:` は変更ファイルの領域ではなく、レビューすべき挙動です。
版・担当・大きさのラベルを代替しません。size は既存の閾値を維持し、上流に合わせて変更しません。

`保留` は担当者が確認するためのラベルです。付与だけではGitHubのマージを停止しません。未解決の保留事項があればマージを待ちます。

付与時は本文・差分・最新レビューを確認し、必要なラベルだけを追加し、解消した管理対象だけを除きます。
全ラベルの置換、無関係な手動ラベルの削除、過去のIssue/PRへの根拠のない一括付与はしません。
定義は上記の差分同期で反映します。
