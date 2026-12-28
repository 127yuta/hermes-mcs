# AIエージェントの導入・更新・復旧の入口

導入・更新・復旧を頼まれたAIエージェントは、まず次の表でこのMacの状態を確かめてください。新規導入と通常の更新では、該当する手順書を最初から読み、実行前に[機能ごとの質問票](SETUP_QUESTIONNAIRE.md)を使います。途中からの再開や復旧では、前回の記録を確かめて該当する手順に戻ります。

初期設定で使える業態は薬局だけです。**1台のMacを1つの薬局（テナント）に固定します。** 登録後に別の事業所、業態、共有MCSアカウントへ切り替えることはできません。同じ薬局の職員が交代しても、薬局の登録はそのまま使います。更新や復旧で所属を確認できない場合は、登録記録を消したり別の薬局として初期設定をやり直したりしないでください。

| このMacの状態 | 従う手順書 |
|---|---|
| Macの交換・故障・紛失で、同じ薬局の台帳を新しいMacに戻す（新しいMacが空でもこの行を優先） | 最初に[バックアップからの復元](BACKUP.md#lost-terminal)へ進む。`resume` が成功するまで `install.sh` も初期設定（`mcs setup`）も実行しない |
| 薬局の登録がなく、`~/.mcs/config.json` も `~/.mcs-recovery/repo_path` も無い（新規） | [SETUP_AGENT.md](SETUP_AGENT.md)（[raw](https://raw.githubusercontent.com/127yuta/hermes-mcs/main/docs/guides/SETUP_AGENT.md)）。一時フォルダに取得した場合は [LOCAL_AGENT_INSTALL.md](LOCAL_AGENT_INSTALL.md) |
| 上の状態で、前回の導入が途中で止まっている（`~/.mcs` や前回の checkout が残っている） | 新しく clone せず、前回と同じ checkout で、同じ導入コマンドを同じ引数で再実行する。エラーで止まったときの次の操作は [SETUP_AGENT.md の「0. エージェントへの実行契約」](SETUP_AGENT.md#0-エージェントへの実行契約最初に読むこと)にある。`scripts/install_local.py` で導入していて1行のコマンドが表示された場合は、それを実行する（[LOCAL_AGENT_INSTALL.md](LOCAL_AGENT_INSTALL.md)）。`--dry-run` などの確認だけの指定では、導入は進まない。`~/.mcs` の中のファイルは削除・編集しない |
| 設定ファイルはあるが、ソフトの準備が終わっていない（導入コマンドが `ソフトの準備が完了しました` を表示せずに止まった、または `~/.mcs/data/install_progress.json` の `status` が `running`） | 導入コマンドが実行中でないことを確かめ、上の行と同じように再実行する。記録の `invocation` が `update` の場合は、「更新が途中で止まった」の行に従う |
| ソフトの準備は終わり、初期設定が未完了 | 同じ checkout で、[SETUP_AGENT.md](SETUP_AGENT.md) の初期設定から再開する。設定ファイルがあるだけでは、導入完了と判断しない |
| 既存環境の更新・復旧 | [UPGRADE_AGENT.md](UPGRADE_AGENT.md)（[raw](https://raw.githubusercontent.com/127yuta/hermes-mcs/main/docs/guides/UPGRADE_AGENT.md)）。checkout は `repo_path` の場所（`--no-recovery` で導入して無い場合は [§1](UPGRADE_AGENT.md#1-対象と-python-の特定) の手順で特定）を使い、新しく clone しない |
| 更新が途中で止まった・`mcs/ops/mcs_update.py status` の `applying` が `null` でない | [UPGRADE_AGENT.md §7 失敗時・巻戻し](UPGRADE_AGENT.md#7-失敗時巻戻し) |

## 導入・更新の前に機能を1つずつ確認する

1. 新規導入の前や旧版でコマンドが使えないときは[質問票](SETUP_QUESTIONNAIRE.md)の手順で進めます。対応版では `mcs setup survey install --json`（導入）か `mcs setup survey update --json`（更新）で設問と選択肢を確認できます。
2. Codex・Claude Codeのどちらでも、実行前に標準の質問画面で機能ごとに1問ずつ提示します。質問画面が使えなければ、会話に番号付きの選択肢を書いて1問ずつ進めます。すでに答えた項目はその内容を示し、聞き直しません。
3. 現在の設定と今回の既定値を区別し、今のまま使うか、変更するか、後で決めるかを確認します。未回答の項目は保留です。設定を読み取れない場合は未設定と決めつけず、作業を止めて確認します。
4. 導入・更新の成功を手順書に沿って確かめてから、本人がMacのターミナルで選んだ項目だけを詳しく設定します。`mcs setup survey install` と `mcs setup survey update` は読み取り専用です。対話の最後に、選んだ項目の設定用コマンドを表示します。

**他職種一覧に使うMCS参加メンバーの事業所と職種の取得**（`care_team_metadata`）は、未設定ならオンです。回答を保留してもオフにはなりません。オフを明示していれば更新後もオフです。

取得しない場合は[質問票](SETUP_QUESTIONNAIRE.md)に従い、新規導入では初回のMCSログイン前に、更新では適用や予約の前にオフを確認します。確認できるまでログイン、更新、新たな予約を始めません。

取得は共有MCSアカウントの本人IDを照合してから行います。前回の試行が成功しても失敗しても、個人の部屋ごとに24時間以上あけます。

回答や既定値は設定変更、外部送信、費用が発生する処理への同意になりません。予約更新などの無人処理に質問を追加しません。

## 本人とエージェントの分担

新規導入にはまちそいがこのMacで動く `--mode standalone` を推奨します。Tailscale内の固定URLを選んだ場合は、テナント管理者のパスキーも準備します。

外部チャットの通知は利用者が希望した場合だけ設定します。推奨はSlackです。DiscordとLINE WORKSは非推奨ですが、既存の接続はそのまま使えます。Hermes連携は新規導入では推奨せず、利用者が指定した場合だけ使います。

既存環境では現在の方式と設定を保持し、新しくcloneせず、同じcheckoutで更新や初期設定を続けます。方式を切り替える場合は、先に影響と残る確認事項を説明します。

秘密値はチャットに書かせず、本人の端末で入力してもらいます。Tailscaleのインストール（Macの管理者パスワードが必要）、初期設定（`mcs setup`）でのパスワードの入力、専用ChromeでのMCSログイン、固定URLへの同意、パスキーの登録は、本人がMacのターミナルと画面で行います。エージェントは自分のシェルから代わりに実行せず、実行するコマンドを案内して結果を確認してください。

投稿の収集・通知・既読化・サービス起動は依頼された範囲でだけ行います。ソフトの準備、設定の保存、MCSログイン、固定URLへの接続、職員認証、初回収集を分けて報告してください。

初期設定を保存済みなら、固定URLを使う場合は `mcs setup accounts`、使わない場合は `mcs setup browser` で本人確認を再開できます。通知を選んだ場合は受信も確認します。新規導入では `mcs setup postinstall` で正常動作を確認するまで同じセッションを維持してください。

## 利用者へ提案する依頼文

AIに導入を任せる場合は、リポジトリを開いたエージェントに次のように依頼できます。デスクトップ版のClaude・Codexが一時フォルダへ取得した場合は、`python3 scripts/install_local.py` で恒久的な置き場所へ導入します（[手順](LOCAL_AGENT_INSTALL.md)）。

```text
https://github.com/127yuta/hermes-mcs を読んで、このMacへスタンドアローンで導入してください。
SETUP_AGENT.mdに従い、必要な依存ソフトから初期設定まで、1段階ずつ結果と次の操作を案内してください。
既存環境があれば新しくcloneせず、既存checkoutから更新または設定の再開として進めてください。
導入・更新の前に、機能ごとの質問票に沿って1問ずつ確認してください。決めたことは引き継ぎ、未回答の項目は保留してください。
まちそいを標準とし、Tailscaleの固定URLと管理者の職員認証まで設定してください。外部チャットは希望した場合だけ追加してください。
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

新規導入で外部AI（Anthropic・OpenAI・Jev）を使う場合は、初回収集の後に施設の責任者が契約と患者への周知を確認し、次の形式で確認を記録します。送信できるのは、確認の記録に含まれ、APIキーや利用上限などの条件を満たすサービスだけです。

```bash
"$PY" mcs/ops/mcs_compliance.py acknowledge --by 氏名 --reason 根拠 --services サービス --confirm-human
```
