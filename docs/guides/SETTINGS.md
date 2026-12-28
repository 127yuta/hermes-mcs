# 運用設定の確認と切替

収集や通知などの設定は、事業所の管理者がまちそいの「導入・運用」で見直せます。配信元のMacで通知先なども確認するには `mcs settings list`、変更手順も読むには `mcs settings edit` を使います。どちらのコマンドも表示だけで、設定を保存しません。

- ほかの端末で同じ画面を開く場合は、配信元のMacで `mcs setup remote --url` を実行します。[端末を追加する手順](LOCAL_CHAT.md#同じ職員で端末を追加する)を確認してください。
- 配信元のMacでコマンドを使って変更するときは `mcs settings plan` で内容と影響を確認します。人が承認したら `mcs settings apply` で保存します。
- AIエージェントには、設定したい項目と変更後の動作を伝えてください。認証情報や登録コードは渡さないでください。

[1台のMacに登録できるのは1テナントです](INSTALLATION.md#薬局と台帳の初回登録)。現在のテナント種別は「薬局」のみです。登録後はテナント種別・事業所・共有MCSアカウントを変更できません。同じ事業所で職員が交代しても、テナントの登録はそのままです。

## まちそいの「導入・運用」で変更する

**常駐版にログインし、事業所全体を閲覧・編集できる管理者だけが使えます。** 通常起動で操作者を選んだ場合や、閲覧専用の画面、表示できる部屋を制限した画面では使えません。

1. 固定URLを開き、「その他」→「事業所」→「設定」→「導入・運用」の順に進みます。「事業所」が見当たらないときは「事業所・配信・運用」を開いてください。
2. テナント種別と操作する管理者の名前を確認してから機能を選び、現在の値と変更の影響を確かめます。設定済みの値には「現在」、未指定の項目には「既定」と表示されます。変更できる項目は事業所の設定によって異なります。
3. 値を直し、「変更を確認」を押します。選んだ機能で変更した欄だけを見比べ、「変更の理由（必須）」に200字以内で入力して「変更を依頼」を押します。理由に患者情報や認証情報を書かないでください。
4. まちそいが受付票と実際の設定を照合します。**「今回の変更は保存しました。」と表示されたら、保存した値と反映の時期を確認してください。** 受付だけでは保存を確認できません。結果が分からないときは再送せず、「保存状態を確認」を押します。別の変更があれば「最新の設定を確認」から値を選び直します。

| 見直す機能 | この画面で変更できる例 |
|---|---|
| 投稿・履歴、参加メンバー | 過去の投稿を取り込む範囲、参加メンバーの事業所と職種を取得するかどうか |
| スタンプ、通知 | スタンプの取得や表示、通知のプレビュー、患者ごとに通知をまとめる時間 |
| まとめ配信 | まとめ配信の有無、朝のまとめ通知の時刻や表示内容 |
| 文字読み取り、情報抽出、意味解析 | 画像やPDFの文字読み取り、患者の背景情報の作成、外部Jevへの1日の依頼上限の引き下げ |
| 要確認・緊急通知 | 確認が必要な候補の通知、緊急の投稿を再確認する間隔 |
| 更新・復旧 | 新しいバージョンや薬情報の確認、自動復旧。更新の適用には別に承認が必要です |

「医薬品辞書」を選ぶと「投稿の薬剤名を照合（医薬品辞書）」が開きます。投稿の薬剤名から候補を探すための辞書です。処方や記録は変わりません。

- 「照合する」か「参照のみ」を選ぶときは、同梱の医薬品マスターの利用条件と採用方針を確認し、両方にチェックを入れます。照合を承認した管理者は記録に残ります。「参照のみ」では投稿の薬剤名を照合しません。
- 「使わない」を選ぶと設定を解除します。辞書ファイルはMacに残ります。手動で登録した辞書はこの画面で同梱版に置き換えられません。

「AI」に「LLM稼働状況を開く」が表示されていれば、そこからモデルなどを確認できます。認証情報や外部への送信先、費用上限の引き上げ、ソフトの導入やOSの設定は、専用画面または配信元のMacで本人が操作してください。必要な手順は「配信元のMac」の「配信元のMacで行う設定」にあります。

画面の閲覧や依頼の受付だけでは、常駐サービスは再起動しません。画面から設定を保存しても、サービスの再同期は行いません。

**MCS単独で自動再起動の対象となるのは、収集・通知の常駐処理です。** `config.json` の設定が起動時と異なる場合や、設定を読み込めない場合にいったん終了します。標準構成では、終了後にmacOSが自動で起動し直します。

再起動の間は収集や通知が遅れることがあります。「今回の変更は保存しました。」という表示だけでは、再起動や設定の反映が済んだかは分かりません。配信元のMacで `mcs doctor` を実行して稼働状態を確認し、次の収集や配信で結果を確かめてください。

収集や解析の範囲を広げると、現在の送信設定に応じて外部への送信や費用が増える場合があります。

## 現在値と診断

```bash
mcs settings list
mcs settings list --json
mcs settings doctor
```

`list` では、通知、まちそい、OCR、ローカルAI、Jev、Anthropic、OpenAIの設定を確認できます。AIや朝の配信の設定値には、どこで決まった値かを添えています。「設定」は設定ファイル、「既定」は項目を省略したときの値、「環境変数」は環境変数で決まった値です。

- 通知のプレビューで `initial` を選んでも、本文中の氏名は残ります。`minimal` では患者名と本文を省きます。プレビューの設定はカードの本文には影響しません。
- まちそいでは、固定URLの設定と導入時のTailscaleの選択を確認できます。固定URLを設定済みの場合は、個人用の閲覧専用、職員用の閲覧専用、職員の権限に応じて編集できる画面のどれを使うかが分かります。実際に接続できるかは `mcs setup remote --url` で確認します。

- ローカルAI: 接続先（ホストとポートだけ）・モデル・admission・ディスク残量の下限を表示します。
- Jevの設定では意味解析のモード（`semantic.mode`）と判定先（`semantic.judge`）を表示します。設定に誤りがあればそのコードを、施設の確認で外部Jevを止めている場合はその理由を表示します。
  判定先とモードを両方省略し、Jevキーがない場合は `assist` で動き、このMacで判定します（`local`）。キーがあるかモードを指定した場合、判定先の既定は `jev` です。`off` を指定すると意味解析を停止します。
  判定先が `jev` でも、キーがなければ外部での確認を省き、`SKIPPED` と記録します。`--set 'semantic.judge="local"'` を指定すると、キーの有無にかかわらずこのMacで判定できます。
- Anthropic/OpenAI: `cloud_llm` の全項目を表示します。対象患者と除外する患者は、件数か「全患者」だけを表示し、IDは表示しません。そのほか、処理経路・利用先・優先順位・モデル・同時送信数・1日の送信数の上限・日次と月次の費用上限・利用先ごとの費用上限・円換算のレート・利用期限・期間予算・保存済み投稿の各期限も表示します。
- 朝の配信は、次の朝にまとめ配信と日次サマリーをどう組み合わせるかを1行で示します。`mcs setup check` でも同じ行を確認できます。重複の整理、配信を省く条件、朝のまとめ配信への同梱、同梱できた日の単独配信の省略は、4つとも既定でオンです。端末では項目名を日本語で表示します。ファイルに出力するときは `daily_digest.compact_with_periodic`、`daily_digest.skip_when_quiet`、`periodic_summary.morning_brief`、`periodic_summary.morning_brief_suppress_digest` と表示します。

Anthropic/OpenAIの「実際の動作」は、送信の判定と同じ関数で決めます。`cloud_llm.mode` に `on` を書いていても、キーがなければ `off` と表示します。送信を止める理由はほかの理由に隠れているものも含めてすべて表示します。表示する理由は、使えるキーがない、施設の確認に利用先が含まれていない（確認が未記録、または記録を読み取れない場合を含む）、日・月の費用上限の解除、`cloud_llm.until` の経過、期間予算の開始前、期間予算の開始から61日の経過、設定の誤り、`mode` に `off` を明示した場合です。止める理由がキーだけのときに限り、キーを使えるようにすると on になることも案内します。設定とは別に、手動の停止（`cloud-llm stop`）などの実行時の停止状態も1行で表示します。`cloud_llm.mode` が設定に書かれていない場合は、`mode` を `plan` / `apply` の `--set` で明示する方法も案内します。

`list --json` では、値の出所を示す項目が `{"value": ..., "source": "config" | "default" | "env"}` の形になります。`cloud.decision.mode` は実際の動作、`cloud.decision.stops` は送信を止める理由のコードです。コードは `config_invalid`・`mode_off`・`key:<問題>`（例: `key:env_file_missing`）・`provider_not_approved`・`transfer_review_unreadable`・`cost_limit_required`・`expired`・`not_started`・`window_history_unverified` です。`cloud.config_errors` は設定の誤りの一覧です。Jevが off の理由は `semantic.off_cause`（`invalid`・`explicit`。on のときは `null`）に、設定の誤りは `semantic.config_errors` に入ります。実行時の停止状態は `cloud_runtime.stop` に入ります。`plan` の `current` と `doctor` の `state` も、同じ形で `local_ai`・`semantic`・`cloud` を返します（`cloud_runtime` は `list --json` だけが返します）。朝の配信形態は `morning_delivery`、4つの朝の設定は `daily_digest` と `periodic_summary` の下に入ります。

`list --json` の `credentials_present` には認証情報の有無だけを表示します。SlackとDiscordでは、standalone接続用の認証情報を読み込めるかを調べます。まず `data/` の認証情報JSONを使い、ファイルがなければ `.env` のトークンを確認します。LINE WORKSでは登録ファイルの有無を示します。設定の出力には通知先や接続先が入るため、共有する前に内容を確認してください。

`mcs settings doctor` は設定JSONの誤り、通知サービスの接続設定や認証情報の不足、まちそいとTailscaleの導入設定の違いなどをJSONで示します。サービスの稼働状態は `mcs doctor` で確認します。

## 変更前の確認

Macのターミナルで変更する前に、必ず `mcs settings plan` を実行してください。この時点では設定を保存しません。出力したJSONの `changes` で保存予定の項目、`effects` で通知先の切り替えやサービスへの影響、`notes` で注意点を確認します。`expected_config_hash` は確認時点の設定を示す64桁の値です。変更内容と一緒に控えてください。

次の例ではSlackの通知先を変え、まちそいを有効にします。**まちそいを初めて有効にする場合、この指定では職員の権限に応じて編集できる画面になります。** 閲覧だけを許可する場合は `--local-screen on` を外し、[まちそいの設定](LOCAL_CHAT.md#スマホから使う常駐モード)で閲覧範囲を指定してください。

```bash
mcs settings plan \
  --notify-card slack \
  --notify-text slack:C0123456789 \
  --notify-system slack:C0987654321 \
  --local-screen on
```

## 変更の適用

人が変更を承認したら、`plan` で確認した項目と値を `apply` に指定します。`--confirm-human` を付け、`--reason` に承認理由を200字以内で指定してください。次の例ではチャンネルIDと理由も実際の内容に置き換えます。`--expected-config-hash` には、先ほど控えた値を指定します。確認後に設定が変わっていたら保存せず、`plan` のやり直しを案内します。

承認理由、変更する項目、まちそいの指定は設定の保存前に台帳に記録します。初回収集前などで台帳が使えない場合は保存できません。記録する実行者は `--actor` で指定します。既定値は `local-human` です。通知先が変わると `notify.route_epoch` を自動で増やします。

**Macのターミナルで `mcs settings apply` を使って変更を保存すると、常駐サービスを再同期します。** `effects` が `config` だけでも、停止中や未登録のサービスが起動する場合があります。通知設定の変更内容によっては、接続プロセスの再起動も必要です。起動や再起動の影響を確かめ、承認を得てから適用してください。

ほかの操作が設定を保存中の場合は、表示された `command_id` で同じ処理を再開します。確認後に別の変更が保存されていた場合は、新しい `plan` と `command_id` を使います。

```bash
mcs settings apply \
  --notify-card slack \
  --notify-text slack:C0123456789 \
  --notify-system slack:C0987654321 \
  --local-screen on \
  --expected-config-hash 'planで控えた64桁の値' \
  --confirm-human --reason "利用者がSlackとまちそいの併用を承認"
```

まちそいはSlack、Discord、LINE WORKSのいずれとも併用できます。`--local-screen on` は `mcs setup remote` と同じ処理を行います。閲覧専用の設定は維持されます。

**`--local-screen off` でまちそいを停止すると、全端末が固定URLを使えなくなります。** 1台だけで利用を終えるときは、その端末のブラウザで「ログアウト」を押してください。

- Tailscale Serveでは公開停止を確認してからまちそいの設定を消します。
- Tailscale専用IPのHTTPSでは先に停止の設定を保存し、続いてサービスに反映します。端末の登録記録は残ります。停止を確認できない場合は、`mcs setup check` で状態を確認してください。

## 通知接続範囲

既に接続設定があるサービスでは、次の項目を個別に変えられます。

```bash
mcs settings apply \
  --notify-card slack \
  --slack-channel C0123456789 \
  --slack-users U0123456789,U0987654321 \
  --slack-projects 101,102 \
  --confirm-human --reason "Slackチャンネル移行を承認"
```

Discordは `--discord-channel`・`--discord-guild`・`--discord-users`・`--discord-projects`、LINE WORKSは `--lineworks-channel`・`--lineworks-team`・`--lineworks-users`・`--lineworks-projects` を使います。初回のBot・認証情報・project範囲の作成は `mcs setup init` で行います。

## そのほかの設定

文書の様式と表し方は、`mcs settings` ではなく、まちそいの「事業所」→「設定」で変えます。停止の手順は[文書の作り方を元に戻す](LOCAL_CHAT.md#文書の作り方を元に戻す)を確認してください。

よく使う項目は専用オプションで変更できます。

```bash
mcs settings apply --preview-privacy initial --confirm-human --reason "通知のプレビューで患者名を短く表示する"
mcs settings apply --ocr on --ocr-executable /path/to/ocr --confirm-human --reason "OCR利用を承認"
mcs settings apply --local-llm-url http://127.0.0.1:8080 --local-llm-model qwen --confirm-human --reason "ローカルAI接続先を承認"
mcs settings apply --semantic-mode shadow --confirm-human --reason "意味解析の比較運用を承認"
```

朝の配信の既定の動きを個別に変える場合は、次の専用オプションを使います。4つとも既定はオンで、setup の詳細コースでも日次サマリー・まとめ配信が有効なときに確認できます。

| 変えたい動き | コマンド |
|---|---|
| まとめ配信と日次サマリーの重複表示を残す | `mcs settings plan --digest-compact off` |
| 静かな朝も日次サマリーを送る | `mcs settings plan --digest-skip-quiet off` |
| 朝のまとめ配信に要対応を載せない | `mcs settings plan --morning-brief off` |
| 朝のまとめ配信と日次サマリーを両方送る | `mcs settings plan --morning-brief-suppress-digest off` |

そのほかの設定は `--set KEY=JSON` で指定します。指定できるのは `SECTION.KEY` までです。通知先の接続範囲のように階層が深い設定には専用オプションを使ってください。`--set` で現在と同じ値を指定しても変更にはなりません。

値をJSONとして読み取れないときは、何個目の `--set` を直すかが表示されます。文字列は二重引用符で囲み、引数全体を単一引用符で囲んでください。認証情報に当たる名前（`token`、`secret`、`password`、`credential`、`api_key` を含む名前）のキーは、値のJSONの中にあっても `plan` と `apply` で拒否します。値は表示も保存もしません。実行方式（`runtime_mode`）の切り替えも `mcs settings` では扱いません。
`--set KEY=null` は、その項目を設定から削除します。値として `null` を保存するわけではありません。

```bash
mcs settings plan --set notify_max_age_h=24 --set notify.card_thread=false
mcs settings plan --set 'periodic_summary.sections=["pharmacy"]'
mcs settings plan --set periodic_summary.first_window_h=3 --set periodic_summary.max_late_min=45
```

## installerが担当するもの

新規のMacにMCS単独で導入すると、インストーラーがTailscaleも準備します。固定URLの有効化と管理者の本人確認は、[初期設定](EASY_SETUP.md#アカウント初期設定の分岐)で行います。中断した場合は `mcs setup accounts` で続けます。

`mcs settings list` で「停止済み」と表示された固定URLをTailscale専用HTTPSで再開するには、配信元のMacで `mcs setup accounts --local-staff` を実行します。接続範囲を確認し、同意すると固定URLが有効になります。

Tailscale、Yomitoku、llama-server、Hermes pluginの導入はインストーラーが行います。`mcs settings doctor` は導入時に選んだ項目と現在の設定を照合します。自動でソフトを追加したり削除したりすることはありません。

- Tailscaleを今後も導入対象にする: `./install.sh --with-tailscale`
- Tailscaleを導入対象から外す、または引き継ぎをやめる場合は `./install.sh --without-tailscale`
- Yomitokuを導入対象にする: `./install.sh --with-yomitoku`
- Yomitoku導入の引継ぎをやめる: `./install.sh --without-yomitoku`

導入時に `--no-llm` や `--no-services` などを付けた場合は、上のコマンドにも同じ指定を付けてください。この指定は引き継がれず、付けないと省いた項目も導入されます。

`--without-*` は導入済みソフトを削除しません。まちそいの公開を止めるだけなら `mcs settings apply --local-screen off` を使います。
