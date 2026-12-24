# AIエージェントの導入・更新・復旧の入口

このリポジトリのURLを渡されて導入・更新・復旧を頼まれたAIエージェントは、まず次の表でこのMacの状態を判断し、該当する手順書を最初から実行してください。

| このMacの状態 | 従う手順書 |
|---|---|
| `~/.mcs/config.json` も `~/.mcs-recovery/repo_path` も無い（新規） | [SETUP_AGENT.md](SETUP_AGENT.md)（[raw](https://raw.githubusercontent.com/yusuketakuma/hermes-mcs/main/docs/guides/SETUP_AGENT.md)）。一時フォルダに取得した場合は [LOCAL_AGENT_INSTALL.md](LOCAL_AGENT_INSTALL.md) |
| 上の状態で、前回の導入コマンド（`install.sh`）が途中で止まっている（`~/.mcs` フォルダーや前回取得した checkout が残っている） | 新しく clone しない。前回と同じ checkout で、同じ導入コマンドを同じ引数で再実行する。一時フォルダから `scripts/install_local.py` で導入していた場合は、同じコマンドをもう一度実行し、`続きを行うコマンド:` が表示されたら、表示された1行をそのまま実行する。`--dry-run` などの確認だけの指定を付けて実行した場合は `導入先で確認だけを行うコマンド:` と表示され、その行を実行しても導入は進まない。止まり方ごとの次の操作は [SETUP_AGENT.md の「0. エージェントへの実行契約」](SETUP_AGENT.md#0-エージェントへの実行契約最初に読むこと)にある。`~/.mcs` の中のファイルは削除・編集しない |
| 設定ファイルはあるが初期設定が未完了 | 既存の checkout と導入状況を確認し、ソフトの準備が完了していれば [SETUP_AGENT.md](SETUP_AGENT.md) の初期設定から再開する。設定ファイルの存在だけで導入完了とは判断しない。前回の導入コマンドが `ソフトの準備が完了しました` を表示せずに止まった場合や、`~/.mcs/data/install_progress.json` の `status` が `running` の場合は、準備が完了していない。導入コマンドが実行中でないことを確かめ、上の行と同じ進め方で、同じ導入コマンドを同じ引数で再実行する。記録の `invocation` が `update` なら更新が途中で止まっているので、下の「更新が途中で止まった」の行に従う |
| 既存環境の更新・復旧 | [UPGRADE_AGENT.md](UPGRADE_AGENT.md)（[raw](https://raw.githubusercontent.com/yusuketakuma/hermes-mcs/main/docs/guides/UPGRADE_AGENT.md)）。checkout は `repo_path` の場所（`--no-recovery` で導入して無い場合は [§1](UPGRADE_AGENT.md#1-対象と-python-の特定) の手順で特定）を使い、新しく clone しない |
| 更新が途中で止まった・`mcs/ops/mcs_update.py status` の `applying` が `null` でない | [UPGRADE_AGENT.md §7 失敗時・巻戻し](UPGRADE_AGENT.md#7-失敗時巻戻し) |

新規のMacでは、このMacで動くケアボードを使う `--mode standalone` を推奨し、Tailscale内の固定URLとテナント管理者のパスキーを準備します。外部チャットの通知は、利用者が希望した場合だけ設定します。使う場合の推奨はSlackです。DiscordとLINE WORKSは非推奨ですが、既存の接続はそのまま使えます。Hermes連携は新規導入では推奨せず、利用者が指定した場合だけ使います。既存環境では現在の方式と設定を保持し、新しくcloneせず、同じcheckoutで更新や初期設定を続けます。方式を切り替える場合は、先に影響と残る確認事項を説明します。

秘密値はチャットに書かせず、本人の端末で入力してもらいます。Tailscaleのインストール（Macの管理者パスワードが必要）、初期設定（`mcs setup`）でのパスワードの入力、専用ChromeでのMCSログイン、固定URLへの同意、パスキーの登録は、本人がMacのターミナルと画面で行います。エージェントは自分のシェルから代わりに実行せず、実行するコマンドを案内して結果を確認してください。投稿の収集・通知・既読化・サービス起動は依頼された範囲でだけ行います。ソフトの準備、設定の保存、MCSログイン、固定URLへの接続、職員認証、初回収集を分けて報告してください。初期設定を保存済みなら `mcs setup accounts` で再開できます。通知を選んだ場合は受信も確認します。新規導入では、`mcs setup postinstall` で正常動作を確認するまで同じセッションを維持してください。

## 利用者へ提案する依頼文

AIに導入を任せる場合は、リポジトリを開いたエージェントに次のように依頼できます。デスクトップ版のClaude・Codexが一時フォルダへ取得した場合は、`python3 scripts/install_local.py` で恒久的な置き場所へ導入します（[手順](LOCAL_AGENT_INSTALL.md)）。

```text
https://github.com/yusuketakuma/hermes-mcs を読んで、このMacへスタンドアローンで導入してください。
SETUP_AGENT.mdに従い、必要な依存ソフトから初期設定まで、1段階ずつ結果と次の操作を案内してください。
既存環境があれば新しくcloneせず、既存checkoutから更新または設定の再開として進めてください。
ケアボードを標準とし、Tailscaleの固定URLと管理者の職員認証まで設定してください。外部チャットは希望した場合だけ追加してください。
認証情報は私が端末へ直接入力します。収集・通知・既読化・サービス起動は依頼した範囲で行ってください。
管理者パスワードが必要な操作と初期設定（mcs setup）は私がターミナルで実行するので、実行するコマンドを順に案内してください。
固定URLや職員登録が途中なら、未完了の項目と再開コマンドを知らせてください。
初期設定後は mcs setup postinstall で正常動作を確認するまでセッションを維持してください。
```

## MCS用Pythonと外部AI利用の確認

インストーラーが用意したPythonは、MCS単独なら次のように`PY`へ入れます。Hermes連携では`"<Hermesホーム>/hermes-agent/venv/bin/python"`（既定は`$HOME/.hermes`）を使います。

```bash
PY="$HOME/.mcs/venv/bin/python3"
```

新規導入で外部AI（Anthropic・OpenAI・Jev）を使う場合は、初回収集の後に、施設の責任者が契約と患者への周知を確認し、次の形式で確認を記録します。記録に含めたサービスにだけ送信が始まります。

```bash
"$PY" mcs/ops/mcs_compliance.py acknowledge --by 氏名 --reason 根拠 --services サービス --confirm-human
```
