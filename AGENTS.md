# AGENTS.md — hermes-mcs

MCS の医療・介護チャットを収集・解析するローカルシステム。概要は `README.md`・`SECURITY.md`、構成と責務は `docs/development/REPOSITORY_STRUCTURE.md`、
文書の一覧は `docs/README.md`。このMacへの導入・更新・復旧の依頼は開発作業ではない。`docs/guides/AGENT_START.md` の分岐から
`docs/guides/SETUP_AGENT.md`（新規）か `docs/guides/UPGRADE_AGENT.md`（導入済み・復旧）を選んで従う。

## コード品質と構造設計

- 常にコードをクリーンに保ち、適切にモジュール化し、アーキテクチャと関心の分離を守る。依頼されたことだけを理由に機能や例外を継ぎ足さず、既存の責務・共通経路へ組み込む。
- 簡潔な実装が見つからずリファクタリングが必要なら、継ぎ足す前に該当する実装を止め、問題・推奨する整理・影響範囲を伝える。最小変更は構造の健全性と検証・互換性を満たす範囲で選ぶ。この方針は無関係な全面改修・安全ゲートの変更・外部操作の権限を追加しない。

## UI/UX デザインと継続的自己改善

- UI/UXに影響する設計・実装・レビューに着手する前に、リポジトリ直下の [DESIGN.md](DESIGN.md) と [UX設計契約](docs/specs/ux-contract.md) を読み、[既存の操作設計](docs/specs/interaction-model.md)、該当仕様・状態語・現行コードを照合する。現行デザインを基盤として維持し、不要なボタン・階層・入力・承認を減らす。必要な安全ゲートと専門職の判断は維持する。
- デザインを考えるときは [Impeccable](https://github.com/pbakaus/impeccable) の手法を必ず用いる（所有者 2026-12-25）。対象に応じて critique・audit・layout・distill・clarify 等を選び、コード・画面・合成データによる検証と分けて記録する。ツール未導入の場合は公開のガイドに沿った手動レビューを行い、コマンドを実行したとは報告しない。導入・更新・外部通信・フック・依存やrepo_layoutの変更はこの指示で承認されない。
- 所有者 2026-12-25：デザイン規則を自律的に改善してよい。関連する承認済みの実装・レビューにおいて、実際の学び（利用者の迷い、回帰、共通部品、表示・操作の検証）から仮説を立て、最小の可逆変更を試し、根拠と機能・患者安全・アクセシビリティの検証を経て、有効な規則を DESIGN.md／UX設計契約または既存の対応する仕様へ反映する。単なる好み、未検証の仮説、既存の不具合を正当化する変更は正式規則にしない。改善効果がない場合は撤回する。
- 許可済みの関連PR内で行う文書の整合・小さな改善に追加承認は不要。PRには変更した設計規範と理由、比較・検証済み／未検証、復旧方法を簡潔に記録し、必要に応じ改訂番号を更新する。設計診断・自動回帰・実機評価は区別する。関係のない全面刷新、承認・権限・データ意味・患者安全・通信・費用・本番・リポジトリ操作の範囲の拡大は行わず、既存の運用規則に従う。合成データのみを使用する。

- フロントエンドのページ新規作成・変更は [フロントエンド設計Skill](docs/development/frontend-design/SKILL.md) の事前確認、共通トークン、変更前後の実ブラウザー・スクリーンショット検証、修正・再検証を必須とする。合成データ以外を使わない。任意の固定寸法の追加はしない。`python3 scripts/development/check_design_tokens.py --base <変更前SHA>` を検証に含める。実画面検証不能は未完了として記録する。この手順は外部公開・本番変更・安全ゲート変更・PR/マージ権限を追加しない。

## 絶対ルール

- push・PR・merge・tag・Release 公開・配備・常駐サービスの再起動・本番DBや実データの変更は、ユーザーが明示した範囲だけ行う。
  worktree の作成、読取り、ローカルの検証は確認なしで進めてよい。
  実装を依頼された版では、`release/<版>` の作成、1 Issue（または小単位）ごとの `release/<版>` 向け Draft PR 作成、静的検査と独立レビューを通した変更の積み上げ、最後の `main` 向けリリース PR 1本の作成まで進めてよい（所有者 2026-12-26・2026-12-29改定）。`release/<版>` および `main` への merge・tag・公開・配備・本番変更・force push は別に明示承認が必要。
- 収集・解析コアは標準ライブラリのみ。新しい外部依存を足さない。例外の正確な許可リストは `ci/gates.py` が正本として
  持ち機械的に強制する（stdlib_only）。許可を通常の adapter へ広げない。Hermes モードでは Slack/Discord の独自 Bot・認証情報・REST 接続を作らない（no_direct_platform_api・plugin_sandbox）。
  standalone のトークンは root 配下の私有JSON（優先）か `.env`（0600）だけから読み、SDK は関数内で import し、proxy 環境変数は起動時に除去する。
- テストは一時DB+スタブのみ。実 MCS・Discord・Slack・LINE WORKS・Keychain・原本DB・ローカルLLM・Jev に一切アクセスしない。
  例外は `fresh-install.yml` だけで、毎回作り直す GitHub の macOS ランナーのキーチェーンで合成の値を登録・読み取りしてよい（所有者 2026-11-23）。
- 患者データ・秘密値を repo に入れない（`data/`・`.env`・`config.json` 等は ignore 済み）。ベンチ・few-shot・fixture は完全合成のみ（実投稿の匿名化も不可）。
- 安全ゲートを壊さない。既読化は snapshot timestamp 必須、通信は no-redirect/no-proxy（例外は `SECURITY.md` の添付取得だけ）、人承認操作は `--confirm-human`+`reason`+receipt 経路だけ。
- クラウドの費用上限の変更は、意図した設計として人の承認操作を要しません（SECURITY.md・docs/guides/CLOUD_LLM.md）。
- 「記録が見つからない」≠「対応がなかった」。未対応・未返信の候補は断定しない文言で区別し、未取得・取得失敗は明示する。
  観測済みの0件（スタンプなし等）は行ごと省略してよい。チャット表示に責任回避の但し書きや「AI判定」等の出所ラベルを付けない（所有者 2026-10-08）。
- `ledger.py`・`mcs_adapter.py`・`semantic_drain.py` を行数だけで機械分割しない。
- Hermes plugin の変更は gateway 再起動まで反映されず、旧 worker が新 spec を処理すると本文・添付が欠落し得る。LINE WORKS は独立アダプターの
  再起動が必要（`docs/guides/LINEWORKS.md`）。未適用なら報告する。`deployment/` の編集は実機に適用されない。

## コマンド

```bash
scripts/run_tests.sh [tests/<領域>/]  # tests/・integration/
make lint  # ruff（CI と同じ範囲）
python3 scripts/development/update_readme.py [--check]
python3 ci/gates.py
python3 ci/mine_gates.py --check
bash scripts/check.sh  # 本番から隔離した環境専用。静的検査と pytest のスモークテストをまとめて実行する
```

- 単発の合成ベンチマークは `scripts/run_tests.sh --synthetic-benchmark /絶対パス/bench.py` で実行する。
  一時DBや中間ファイルは実行ごとに削除される作業ディレクトリか `TMPDIR` に置き、必要な測定結果だけを外に保存する。
  このモードでは pytest の通信・プロセス制限は働かない。外部接続をスタブ化したスクリプトだけに使い、pytest は通常の経路で実行する。
- worktree には `.venv` が無いので、pytest の入った Python を `MCS_TEST_PYTHON` に指定する。
- テストの tmpdir（`MCS_TEST_TMPDIR`）にはナノ秒精度の mtime と atomic rename を持つファイルシステムが必要。HFS+ の RAM ディスクでは mtime が秒精度に丸まり、provider_settings・update 系のテストが 100 件規模で偽の失敗を出す（2026-12-18に実測）。高速化の tmpdir を使うなら APFS かデフォルトの tmpdir のままにする。
- ユーザー指示（2026-10-31）により、失敗項目を修正して再検証が通れば、既存結果と合わせて全体を合格扱いとし、全体 suite・同一SHAの全6ジョブの再実行は必須にしない。実行済み・失敗後に再検証済み・未実行を区別し、実行していないCIを実測成功と記録しない（記録方法は `docs/development/RELEASE_NOTES.md`）。
- 作業は原則 git worktree で行う（所有者 2026-11-17）。作業（ブランチ）ごとに1つ作り、既存の checkout でブランチを切り替えない。終わったら片付ける。
  版に向けた実装は、バージョン別のリリースブランチ `release/<版>` をベースに 1 Issue ≒ 1 PR（Draft PR）で積み上げ、最後に `release/<版>` から `main` へリリース PR を1本開く（`docs/development/GITHUB_WORKFLOW.md`「バージョン別ブランチと事前 PR の運用」）。
  対象 Issue は **実装予定バージョンが数値順で最も若い版**（`即時適用` → `v1.5.3` → `v1.5.4` → `v1.7.0` → … → `版未定`）から順に着手し、同一版内では依存順（先行差分なし優先）→ Issue 番号昇順で選ぶ。PR タイトル先頭に `[vX.Y.Z]`、版ラベル（例: `v1.5.4`）、本文に実装予定バージョンを必ず記載する。`release/<版>` 向け個別 PR は手元で静的検査を通してから Draft PR で作成し、取り込む順に所有者が Ready 化して CI を実行・マージする。
  定期・継続実行では、未マージ Draft PR の同時オープン上限（1版あたり 6 本）、`PR作成済み` ラベルおよび全 open PR 照合による二重着手防止、既存 open PR との変更ファイル重複回避、空きディスク容量 10GB 未満・GitHub API 残量 500 未満での自動停止、push 完了後の作業用 worktree 即時削除、仕様不明・3回失敗時の `保留` 撤退、先行版更新時の追従確認を必須とする（詳細は `docs/development/GITHUB_WORKFLOW.md`）。
  置き場所は Mac では `~/.mcs-wt/<名前>`。Codex・Herdr などが自動で作る worktree はその既定の場所でよいが、稼働 checkout `~/.mcs` の配下には作らない。
  クラウドのセッションも同じで、最初の clone は割り当てられたブランチのまま使い、別のブランチ・PR・比較用の版は clone の外 `../hermes-mcs-wt/<名前>` に worktree を足して扱う。
  `main` は worktree に取り出さず、版ブランチは公開済みの直前版なら `origin/main`、未マージの先行版に依存するなら直前の `origin/release/<前版>` から作る。個別 PR の作業ブランチは `origin/release/<版>` から作る。見るだけ・検証だけなら `--detach`。GitHub Actions のジョブでは worktree を作らない。

  ```bash
  # version は対象版、base_ref は origin/main または直前の origin/release/<前版>。既存のブランチや worktree は再利用する。
  git fetch origin
  git worktree add --no-track -b "release/${version:?}" "$HOME/.mcs-wt/release-$version" "${base_ref:-origin/main}"
  git worktree add --no-track -b "fix/v${version//./}-${issue:?}-${slug:?}" "$HOME/.mcs-wt/v${version//./}-${issue}-${slug}" "origin/release/$version"
  git worktree remove "$HOME/.mcs-wt/v${version//./}-${issue}-${slug}"  # merge 後。未commit変更があれば止まるので確かめてから
  git worktree prune  # 手で消したフォルダの登録を掃除
  ```

- 導入先 `~/.mcs`（`MCS_ROOT`）は稼働中の checkout で、原本DB・設定を持つ。開発・検証は worktree で行い、そこの未commit変更を巻き込まない。
  稼働中の Mac ではローカルで pytest を回さず、GitHub Actions で確かめる（所有者 2026-12-08。原本DBのある checkout では `run_tests.sh` が止まる）。稼働環境と切り離されたクラウドの実行環境では回してよく、並列にも走らせてよい（所有者 2026-11-16）。
- macOS の BSD `sed` は `\b` を扱わない。単語境界の置換は `perl -pi` を使う。改名後の呼出元確認は `git grep` の結果を切り詰めずに全件見る。
- Hermes 実SDKとの統合は CI の pinned Hermes 環境で別に検証される。ローカル pytest の成功と区別する。
- `main` 向けの PR は下書きにしない。`release/<版>` 向けの事前 PR は、CI と CodeRabbit Autofix の過剰発火を防ぐため、手元で静的検査を通したうえで Draft PR として作成し、取り込む順に Ready 化する（所有者 2026-12-29）。「全6ジョブ」は `ci.yml` の6つの必須 lane を指す（構成の正本は ci.yml と `docs/development/DEVELOPMENT.md`「CIの構成と実行範囲」）。
- `python3 mcs/ops/mcs_setup.py check` / `make setup-check` は実機診断。合成 fixture のテストの代わりに実行しない。
- 版の実装を始める前の整備（リファクタリング・デッドコードの削除・不要なテストの削除）は `docs/development/VERSION_MAINTENANCE.md` の標準手順に従い、基準の数字は `python3 scripts/development/maintenance_baseline.py` で取る。

## 構成

- ディレクトリと責務は `docs/development/REPOSITORY_STRUCTURE.md`。LLM 枠・定期ジョブ・収集間隔・抽出世代・QC・公開条件・モデルの既定は要約から固定せず、
  仕様とコード（`mcs/llm/admission/llm_slot_schedule.py`・`mcs/core/scheduled_jobs.py`・`mcs/extract/`・`mcs/semantic/`）で確かめる。
- flat import を維持する。`mcs/` 直下の import モジュールは `_mcs_path.py` だけ。同名モジュールの重複は `_mcs_path` が起動時に止めるが、直下の旧ファイルはこの検査の対象外なので配備時に残さない。
- `ci/gates.py` の docstring_summary・no_eval_import・repo_layout が docstring・eval の import・ディレクトリ構成を検査する。第一層ディレクトリを足すときは `deployment/` のパス表記も更新する。
- 標準の画面はまちそい。推奨の構成は、このMacで動くまちそいを使う MCS 単独（standalone）で、Hermes 連携は新規導入では推奨しない（導入済みの利用者が続ける選択肢として残す）。README はまちそいの実画面を先頭にし、外部通知の画面例はサービスごとに折りたたむ。外部通知を使う場合は Slack を推奨し、Discord・LINE WORKS は非推奨とする（既存利用は対応する選択肢として残す）。

## 生成物・変更記録・リリース

- 生成部分は手編集しない。`README.md` の `GENERATED:release` は `update_readme.py` で作り直して PR に含め、`DEVELOPMENT.md` の生成表は PR に含めない。
- Slack 画面例は完全合成の説明図。画面を変えたら SVG・PNG を一緒に再生成する（`docs/screenshots/slack-gallery/README.md`）。
- 実行時の挙動を追加・変更・修正・削除したら、同じ作業内で `changes/<識別子>.json` を日本語で作る（形式 `changes/README.md`）。summary は利用者への影響を先に、
  モデル・取得範囲・通知・既読化・承認条件・既定値の変更を省略せずに書き、根拠のない性能数値・実患者情報・実投稿の匿名化例は書かない。
- リリースは `release-mcs` skill（`~/.agents/skills/release-mcs/SKILL.md`）と `docs/development/RELEASE_NOTES.md`・`docs/development/README_MAINTENANCE.md` に従う。
  `resources/drug-master/` は公式 master の原本で、実患者データでも fixture でもない。同梱の更新確認・検証と私有辞書への変換・承認・有効化を分け、本番辞書を自動で承認・有効化しない。

## 処理経路の整理

- 機能追加・修正のたびに関連する複雑な処理経路と重複分岐を見直し、既存の共通経路へ段階的に集約し続ける。呼出元と互換性を確認し、認証・予算・人承認・データ保護の条件を維持する。経路ごとの例外や代替処理を足す前に、共通処理で解決できるかを検討する。

## 並列開発

- 独立した実装は所有ファイル・依存・受入条件を分けて並列で進め、共有ファイルを同時に編集しない。親は未完タスクを保持し、完了ごとに結果と差分を確かめて空いた担当へ次を渡す（全員の終了は待たない）。
- 成功済みの確認を無変更で繰り返さず、前提が変わった箇所は再計画して続ける。根拠のない範囲縮小・必須ゲートの省略はせず、並列化を安全ゲート・人承認・実データ非使用・必須検証を省く理由にしない。依存待ち・承認待ちは明示し、ほかのタスクを進める。

## 作業の進め方

- ユーザーの明示指示はこのファイル・skill・pluginの一般的推奨より優先する。各ルールの適用範囲と理由を読み、「Xの前に確認」の承認対象はXだけとする。
- 読取・検索・ビルド・テスト・範囲内の可逆的ローカル変更は承認なしで進める。承認が必要なのはこのファイルが名指しする破壊的・不可逆・外部・ゲート操作だけ。その承認も、レビュー可能な具体的結果を先に用意してから求める。
- レビュー・計画・調査の依頼は読取り専用を保つ。実行依頼は承認範囲を完了させ、提案や部分修正で止まらない。
- 変更に必要な範囲の検証をする。小さな変更に全リポジトリsuiteを課さず、要求された対象のチェックは外さない。retryで通ったものはFLAKYとして報告する。
- 委譲は独立し重複しない十分に大きな単位だけ。親がレビューと統合を保持し、子は自分の範囲を広げない。
- 最終報告は前提知識のない読者向けに書く。要点を先頭に、自己完結した平易な文で。ツール呼出しや読んだファイルを読者は見ていない。
- 指示の理由が失われた、または新しい明示指示と衝突すると判断した場合は、黙って従わず無視もせず、指摘して確認する。

## 連携

- agmsg team `devflow-mcs` と devflow の運用は廃止済み（2026-10-02）。その座席・受信コマンド・フックを使わず、中央設定を推測で再作成しない。
- レビューの受入は技術的な受入で、merge・配備の許可ではない。
- 修正済みの issue は削除（delete）せず、履歴を残して close する（`docs/development/GITHUB_WORKFLOW.md`「修正済み issue の close」）。Draft PR を作成したら `PR作成済み`、`release/<版>` へマージ済みで `main` 未マージになったら `実装済み:リリース待ち` ラベルへ付け替え、`main` 向け最終リリース PR の `Closes #番号` で自動 close する。
- GitHub 上の AI 実装は `docs/development/AUTOMATION.md` に従う。所有者が Issue に付けた `担当:*` ラベルは、その Issue の範囲で `agent/`・`copilot/`・`codex/` ブランチへ push しPRを作る明示指示とみなす。`main` 向け PR は下書きにしない（所有者 2026-11-17）。`release/<版>` 向け事前 PR は Draft で作成する（所有者 2026-12-29）。merge・tag・Release・配備の許可は含まない。

ドキュメントと既存のコードが食い違うときはコードの書き方に従い、見つけた食い違いを最後の返答ですべて挙げること
