# バックアップ・端末喪失・鍵回復の運用手順

> 導入済みのMacでは、コマンド例の `PY` にMCS用Pythonを指定します。standalone は `PY="$HOME/.mcs/venv/bin/python3"`、Hermes連携は `PY="<Hermesホーム>/hermes-agent/venv/bin/python"`（既定は `$HOME/.hermes`）です。macOS標準の `python3` とは区別します。**新しいMacへの復元は、導入前に[7節](#lost-terminal)から始めてください。**

この手順の対象は [mcs_backup.py](../../mcs/ops/mcs_backup.py) の
`keygen` / `offsite` / `verify` / `drill` / `restore` / `status` と、
[mcs_local_backup.py](../../mcs/ops/mcs_local_backup.py) の `list` / `restore` です。
定期実行を使う場合はサービスを配置し、登録と実行状態を確認してください。
予定時刻・猶予・保持数はオーナーが決め、既定値を補わない。

## 復元後の収集と配送保留

復元の受入は **collect-only（収集の再開まで）** です。通知は `hold_all` を維持し、
`doctor` と監視に `restore_delivery_held` を表示します。部品の照合が成功しても復元保留や
再送予算をまとめて解除しません。訓練記録には保留対象render件数と、この訓練が送信を
実行していないこと（`outbound_attempts: 0`）を残します。実サービスの送信監査の代用ではありません。

`offsite` 成功は `last_offsite_at`、独立した `verify` は `last_verify_at`、
訓練は `last_drill_at` です。`--keychain` の訓練を別保管鍵の回復証明には数えません。
`--key-fd` の訓練に `--independent-escrow --confirm-human --reason` を指定し、
独立した保管先から鍵を取り出したことを明示した場合だけ、`last_escrow_drill_at` を更新します。
FD入力だけの旧記録は保持しますが、独立保管の証拠がない日時を `status` で確定表示しません。
確認理由は本文を保存せず、訓練記録にSHA-256を残します。鍵の物理的な独立保管は
記録だけでは証明できないため、対象Keychain項目のない隔離環境・別保管SHA receiptで
訓練し、使用OSと結果を運用記録へ残してください。秘密値をログや報告書へ書かないでください。

`status` の `bundle_age_seconds` は保存bundle作成からの経過、`snapshot_data_lag_seconds` は
bundle作成とDB最終正常runの差です。過去bundleの検証は最新offsiteの鮮度を変更しません。
`max_rpo_seconds` は通常の verify / drill / restore でも検証されます。端末交換所要時間を含む上限を事前に決めてください。
期限を超えた世代を例外復旧する場合だけ、対象bundleと独立 receipt を明示し、
`--allow-expired-generation --confirm-human --reason "<理由>"` を付けます。`--confirm-human`・理由・
receipt条件が揃わない場合は、復元せずに構造化JSONの `expired_generation_preview` で作成時刻・最終正常run・
現在との経過・通常RPO・最終正常run以降が欠ける可能性のある範囲を示して拒否し、destinationも作りません。
承認後の結果 `expired_generation_override` にも同じ境界を残します。理由本文は保存せずSHA-256だけを記録し、
承認なしのbypassやpolicy書換えによる回避はありません。

## 1. 保存物と保証範囲

| 保存物 | 内容と用途 | 限界 |
|---|---|---|
| ローカル日次 backup | [daily_backup](../../mcs/core/local_backup.py) が静的な `ledger-YYYYMMDD.db` を PRAGMA quick_check と schema の検査を経て保存。検証が1回の保守時間に収まらないときは、完成した写しを検証待ち（staged）として残し、後の時間に検証して公開。まちそいの台帳 `data/homecare.db` があれば `homecare-YYYYMMDD.db` も同様に保存し、台帳で取り下げていない患者ファイルの実体を `backups/homecare_files/` へ写す（写す前に内容を確かめる。整理を見送る回を除き、どの写しでも使われていない実体を消す）。現行 `BACKUP_KEEP=3`。最新の世代以外はlzma圧縮（`ledger-YYYYMMDD.db.xz`、伸長バイト列のSHA-256をサイドカーで照合）で保存し、占有を縮小する。`mcs_local_backup.py restore` は圧縮済みの名前をそのまま指定でき、伸長は自動。一覧・検査・保留付き復元は[ローカル日次 backup の確認と復元](#local)。復元は足りない実体があっても止まらず件数を報告する | 同じ端末の平文 DB。端末喪失の対策ではない |
| 暗号化 offsite | 静的な ledger DB を gzip、固定 `/usr/bin/openssl`、encrypt-then-MAC で `.mcsb` へ。新規作成は v3。homecare 利用がある場合は同じ日付の `homecare-YYYYMMDD.db` を ledger と同じ grouped payload に入れ、現行保存形式の添付本体も入れる。公開前の復号検証と公開後の SHA 照合を実施 | 明示したディレクトリへ書くのみ。mount・同期先への転送完了・媒体の存続は別確認 |
| SHA receipt | `bundle`、全ファイル `sha256`、時刻、`policy_id`、最後の正常 run 時刻。v3 の stdout receipt では format、世代（あれば）、ledger/homecare/添付各 member の SHA も入る | 暗号化媒体と独立に保管しなければ、媒体ごとの置換や古い正当な世代への差替えを検出できない |
| 鍵 escrow | `keygen` が人の明示操作で表示する 64 桁の小文字 hex（32 バイト） | Keychain は端末と共に失われる。外部保管者・回復手段が必要 |
| ローカル運用記録 | `backup_state.json`、`drills/*.json`、`key_escrow.json`、世代証拠 `generation_receipts/*.json`、クラウド証拠 `cloud_objects/*.json` | 鍵値は保存しない。このディレクトリだけに receipt を置くと、端末喪失時に receipt も失う |

暗号化対象は DB と現行形式の添付本体。format v1 は ledger だけを持つ既存互換形式で、
grouped形式は修正後の format v3 に一本化しました（このPR内の中間 v2 は読みません）。
format v3 は固定 magic・uint32長・canonical inner JSON manifest の後、manifest 順に `ledger.db`、必要なら
`homecare.db`、`attachments/<attachment_id>` を連結し、全体をgzip・暗号化します。`generation` は、同じ日付の
ローカル日次コピー同士を組にしたことを示す運用上の世代であり、2つのDBをまたぐ単一のSQLite取引や
同時刻スナップショットではない。復元後に ledger・homecare 間の業務上の突合が必要かは別途確認する。
平文outer headerには format/version、suite、MAC salt、作成時刻、opaque policy id、暗号文SHA/サイズだけを置き、
件数・最終時刻・attachment id/size/hash・local path・member manifest・平文payload hashは置きません。
inner manifestは暗号化payload内にあり、2 MiB 上限を超える場合は暗号化前に `backup_inner_manifest_too_large` で失敗します。
この上限は添付1万件のmember metadataを許容しつつ、復号後のSQLite openやmember展開前にメタデータ量を束縛するためです。
鍵保持者は正当な MAC を作れるため、MAC だけで作成者の独立した本人確認はできない。
端末・OS・ローカルアカウントの侵害、未収集データ、失われた鍵・receipt・媒体は、
この機能では回復できない。

添付本体は、DB行が `state='downloaded'` で、現行の実在する保存形 `data/attachments/<attachment_id>` を
canonical 絶対パスで指し、記録された bytes・SHA-256と実ファイルが一致し、コピー前後で変わらない場合だけ含める
（`attachment_payloads_included:true`, `attachment_payload_scope:"downloaded_current_payloads"`）。
上限は `max_snapshot_bytes` と10,000件。形・hash・サイズが合わない行を黙って抜かず、backupを失敗させる。
homecare の記録DBは含まれるが、患者ファイルの実体（`data/homecare_files/`）はこの形式の対象外で、
v3 でも含めない。同じ端末の `data/backups/homecare_files/` には日次で写す（[ローカル日次 backup](#local)）。manifest と復元証拠には `homecare_files_included:false` と
`homecare_files_status:"unsupported_format_absent"` を記録する。
訪問の会話の録音（`data/homecare_audio/`）は、ローカル日次 backup にも暗号化 offsite にも写さない。保存期限（最長で確定から30日）が来たら消す音声を、複製に残さないためである。台帳の行（期限・削除の日時と理由）はバックアップに入る。古い台帳を戻しても、音声のファイルは戻らない。

会話の文字は導入先の Mac の日次・更新前の写しに残す。外部用の写しでは、暗号化する前に発言を削除し、空き領域も取り除く。復元時は削除後の件数・サイズ・ハッシュを照合する。外部の写しから戻すと、会話の文字を除いたことを表示し、文字起こしを再開しない。
認証情報、`config.json`、`.env`、Keychain、ブラウザ profile、配送 journal、
サービス設定も bundle の収集対象外。それぞれ別の回復手段を決める。暗号化媒体・鍵・
独立 SHA receipt の保管先、アクセス権、回復責任は三者それぞれについて確認する。

<a id="registration-proof"></a>
**薬局の登録証を別に保管する**

旧Macで薬局の登録を済ませている場合、同じ薬局の新しいMacに台帳を移すには旧Macの登録証が必要です。**日次の写しにも、暗号化バックアップにも登録証は含まれません。** 旧Macの専用Chromeで薬局の共有MCSアカウントを確認します。収集が成功したら、`~/.mcs/.machisoi-tenant.json` の写しを端末外の安全な場所に保管してください。本人IDを確認する前の写しは使えません。Mac全体で共有する端末の登録記録は移しません。

登録証とバックアップには個人情報が含まれます。施設が認めた保管先で管理し、外部の相手やAIに渡さないでください。内容をチャットや作業報告に貼り付けないでください。登録証、復元用の鍵、照合用の記録はそれぞれ役割が異なります。[引き継ぎの条件](#inherit-registration)も確認してください。

暗号化 backup の成功は、[DB 整合監査](../../mcs/core/ledger_audit.py)、
取得完全性や臨床判断の正しさの証明ではない。「記録が見つからない」を
「対応がなかった」と解釈しない。[安全境界](../../SECURITY.md)も参照。

<a id="local"></a>
## ローカル日次 backup の確認と復元

日次の `ledger-YYYYMMDD.db`（3世代）、更新前の `preupdate-*.db`、患者コンテキストの消去前の
`patient-context-reset-*.db`（自動では削除しません）は `data/backups` にあります。
OCR 失敗の受付と通知の取消が適用の前に作る `op-ocr_ack-*.db`・`op-notification_cancel-*.db` も同じ場所にあります。
操作を記録した実行のコピーは、作成から7日を過ぎると日次の保守が自動で削除します。`restore` では指定できません。
鍵・policy・外部媒体は使いません。在宅台帳（[まちそいの使い方](LOCAL_CHAT.md)の
`--homecare-db`）が `data/homecare.db` にあるときは、その日次の `homecare-YYYYMMDD.db`（3世代）と
更新前の `homecare-preupdate-YYYYMMDD-HHMMSS-<英数字と_>.db` も同じ場所にあります。更新が完了すると、新しい3世代と、直前の更新を元に戻すために必要なコピーを残します。`mcs recover` で更新が完了した場合も同じです。更新を元に戻すときに台帳も戻した場合は、戻す直前の台帳を `homecare-rollback-YYYYMMDD-HHMMSS-<英数字と_>.db` として残します。このコピーは自動では削除しません。この形でない名前の手作りのコピーは自動では削除せず、`restore` でも指定できません。台帳がほかの場所にあるときや
まだ作っていないときは、台帳のバックアップは作りません。

更新前には、標準の在宅台帳で利用中の患者ファイルも保管します。保管できない場合は、版を切り替える前に更新を中止します。取り下げた添付は保管の対象外です。

日次バックアップで時間切れなどにより写せなかった添付は、原本が残り、見つかったコピーのどれかで利用中と分かれば、次回以降も複写を試みます。

日次の整理では、日次コピー・更新前コピー・退避した `homecare-rollback-*.db` のどれかで利用中の添付を残します。どのコピーでも使われなくなった添付は、次の整理で `data/backups/homecare_files/` から削除を試みます。

- 日次コピーだけなら、取り下げた後の検証済みのコピーが3世代そろうまで残ります。毎日作れていれば3日ほどです。
- 更新前コピーは更新が成功したときに入れ替わるため、残る日数は決まっていません。
- `homecare-rollback-*.db` は自動では消えません。そのコピーで利用中の添付も残ります。
- どの添付が利用中か分からないコピーが1つでもあれば、その回は保管先の添付を整理しません。

日次・退避・更新前のコピーを一覧するときに読み取りエラーが起きると、その回は保管先の添付の整理を見送ります。日次コピーが1つでも見つかれば、確認できたコピーをもとに、まだ保管していない添付の複写を試みます。

日次コピーを新たに公開した回は収集の実行記録の `homecare_backup_skipped` を確認してください。コピーの一覧で読み取りエラーが起きると `files_failed`、どの添付が利用中か分からないコピーも見つかると `files_unreadable` が残ります。続く圧縮処理でエラーが起きたときは `errors` を確認してください。同日分を再利用した回は整理を見送っても記録に出ないことがあります。

まちそいの台帳では、日次コピーの一覧を読み切れなければ、古い世代の削除と圧縮も見送ります。更新前コピーの一覧を読み切れなければ、その入れ替えを見送ります。これらの見送りだけでは実行記録に残りません。システム状態の画面を開いたときに日次コピーの一覧を読み切れなければ、日次の写しは「日付未確認」と表示されます。

設置先のパスに `*`・`?`・`[`・`]` が含まれていても、整理するのはその設置先のファイルだけです。まちそいの台帳のコピーと添付に加え、収集台帳の日次コピー、更新前のコピー、作成途中で残った一時ファイル（`.db.tmp`）も対象です。

コピーごとの添付の一覧（`.files`）を再利用するときは台帳を読み直しません。エラーが出ずにコピーが一覧から抜けた場合や、添付の一覧が台帳と食い違う場合は、必要な添付が消えることがあります。

日次処理では、最新の日次コピーで利用中の添付に加え、ほかのコピーだけで使う添付も原本が残っていれば中身を確かめ直します。保管先の添付が同じ大きさのまま破損していた場合は、原本の内容を照合してから写し直します。コピーの一覧を読み取れなかったり、時間切れになったりして、原本の保持期限までに写し直せないと、添付を復元できないことがあります。

整理を見送る間は使われていない添付も残り、いつ消えるかは決まりません。空き容量が不足すると、次回の台帳の保存や更新・復元ができなかったり、添付の新規登録や同じ内容の再登録を拒否されたりすることがあります。

稼働中の `data/homecare_files/` では、同じ内容を利用中の記録がなく、過去の取り下げのどれかが「取り下げた患者ファイルの保持日数」（既定30日）を過ぎると原本が整理の対象になります。保管先に写せないまま原本が消えると、添付を復元できないことがあります。

原本の期限を待たずに `data/backups/` を読み取れるか、空き容量が十分かを確認してください。保管物を手で消したり空き容量の下限を下げたりせずに空きを確保し、拒否された登録はやり直して成功を確かめてください。

必要なら[台帳を戻す](#homecare-restore)の `restore` で、添付を利用中の世代を新しい私有ディレクトリに復元し、`files_restored` と `files_missing` を確認してください。確認時は稼働先を入れ替えません。台帳の検査に通っても、原本から補えて不足が0件でも、保管先にすべての添付がそろったとは限りません。

日次コピーは直近3世代の検証が済むまで、それより古い世代も残します。まちそいの台帳では、記録が参照する患者や職員などが台帳に存在することも確認します。日次コピーの横に SQLite の作業ファイル（`-wal`、`-shm`、`-journal`）がある間は、そのコピーを検証済みとして扱わず、上書きや削除も見合わせます。
残された日次コピーのうち最新の世代以外は、検証済みのバイト列であることを伸長と SHA-256 で確かめたうえで、lzma 圧縮の `ledger-YYYYMMDD.db.xz`（まちそいの台帳では `homecare-YYYYMMDD.db.xz`）に置き換わります。横の `.sha256` は伸長したバイト列の SHA-256 で、これが無い・壊れている世代は検証済みとして扱いません。最新の世代は圧縮されません。どちらの形も `list` と `restore` でそのまま指定できます。

原本 DB の日次 backup では、64 MiB 以上の台帳について、写しと検査に掛かった時間を `data/ledger-backup-performance.json` に記録し、次の開始可否の見積りに使います。検証待ちの写しは `.staged.db.tmp` で終わる一時ファイルとして同時1本だけ残り、`list` や `restore` の対象ではなく、公開済み backup としても数えません。検証が終わるまで台帳1本分の容量を使い、作成から1日を過ぎた写しは破棄します。

```bash
"$PY" "$REPO/mcs/ops/mcs_local_backup.py" list            # 名前・大きさ・時刻・検証記録の一致だけ
"$PY" "$REPO/mcs/ops/mcs_local_backup.py" list --verify   # 世代ごとに読取り専用で完全検査
```

`list` は DB を開きません。`--verify` は圧縮されていない各世代に `integrity_check`・`foreign_key_check`・
schema の照合を行い、`check`・`sha256`・`schema`・`last_successful_run` を返します。
圧縮された世代（`.db.xz`）は DB として開かず、伸長したバイト列の SHA-256 が `.sha256` の証明と一致することだけを確認し、`check` とその `sha256` を返します
（このバイト列は圧縮の前に完全検査を通過したものです。DB としての完全検査は復元のときに行います）。
台帳の世代は `schema`・`last_successful_run` の代わりに、適用済みの migration 番号（`migrations`）を返します。
1世代でも `check` が `ok` でなければ終了コード 1 です。患者名・本文・パスは出力しません。

稼働中の DB が壊れた・誤って変わったときは、1世代を新しい私有ディレクトリへ戻します。
`NEW_DATA_DIR` は未作成で、親が本人所有 `0700` の canonical な絶対パスであること。
`data/backups` の下や既存のディレクトリは指定できません。

```bash
"$PY" "$REPO/mcs/ops/mcs_local_backup.py" restore \
  --backup ledger-YYYYMMDD.db --destination "$NEW_DATA_DIR"
```

受け付けるのは `ledger-YYYYMMDD.db`・`preupdate-*.db`・`patient-context-reset-*.db` と、[台帳の世代](#homecare-restore)の名前だけです（`op-*.db` は受け付けません）。圧縮された日次の世代は `.db.xz` まで付けた名前を指定します。symlink・SQLite の
sidecar 付き・壊れたファイルは拒否します。復元先のボリュームには、伸長後の平文2つ分と保守の下限の空きが必要です（圧縮された世代は、証明と照合した伸長後の実サイズで判定します）。親ディレクトリ内の一時コピーで SHA-256 と完全検査を
行ってから（圧縮された世代は伸長・検証のうえで同じ完全検査を行います）、原本 DB の世代は同意待ちのマーカーと `restore.json` を DB より先に置き、`ledger.db` を排他的に配置します
（台帳の世代はマーカーを置きません。[台帳を戻す](#homecare-restore)を参照）。
稼働中の `data/ledger.db` と backup は置換・削除しません。サービスの停止・起動もしません。

日次 backup の時点から後の投稿・タスク・操作履歴・配送記録は戻した DB にありません。
結果の `inventory`（`last_successful_run` と件数）で失われる範囲を先に確かめます。

承認は配置先の絶対パスに対応します。承認後にディレクトリを移すと再び保留になるので、**承認前に**最終の場所へ配置します。

**収集台帳と在宅台帳の両方を戻す場合は、ここで止めてください。** 2つの台帳を同じ世代でまとめた[暗号化バックアップ（v3）](#lost-terminal)が必要です。日次の収集台帳だけを戻した場所に `homecare.db` や `attachments/` を追加すると、`mcs_restore.py plan` は計画を作成できません。元の台帳は付属ファイル（`-wal`、`-shm`）と一緒に保全します。`-wal` には確定済みの記録が残ることがあります。患者ファイル（`data/homecare_files/`）は暗号化バックアップの対象外です。別に保全し、復元後に参照できるか確認してください。

在宅台帳を使わず、同じMacの収集台帳だけを戻す場合は、台帳の登録と復元先の登録が一致することを確かめます。薬局が未登録の環境には未登録の写しを使います。薬局の登録後に、登録前の写しや別の登録の台帳は使えません。

1. 常駐サービスを人が止める。
2. `$MCS_ROOT/data` を別名（例 `data.before-restore`）へ移す。手元の `backups/` もそこに残る。
3. `NEW_DATA_DIR` を `$MCS_ROOT/data` へ移す。同じファイルシステム内で名前を変えられるように、`NEW_DATA_DIR` は `$MCS_ROOT` の直下に用意する。
4. 結果の `sha256` を `BUNDLE_SHA`、`$MCS_ROOT/data` を `DEST` として、
   [同意・稼働再開の境界](#consent)の `mcs_restore.py plan → approve → resume` を行う。

再開するのは収集だけで、配送は `hold_all` のままです。

<a id="homecare-restore"></a>
### まちそいの台帳を戻す

台帳は手入力の記録で MCS から取り直せません。壊れた・誤って変えたときは、台帳の1世代を
新しい私有ディレクトリへ戻します。条件は原本 DB と同じです。

```bash
"$PY" "$REPO/mcs/ops/mcs_local_backup.py" restore \
  --backup homecare-YYYYMMDD.db --destination "$NEW_DIR"
```

`homecare-YYYYMMDD.db`・`homecare-YYYYMMDD.db.xz`・`homecare-preupdate-YYYYMMDD-HHMMSS-<英数字と_>.db`・`homecare-rollback-YYYYMMDD-HHMMSS-<英数字と_>.db` を指定すると、完全検査と台帳の基盤 migration の
確認のあと、`NEW_DIR/homecare.db` を置きます。台帳で利用中の添付ファイルは、バックアップか稼働中の `data/homecare_files/` から取得できたものを `NEW_DIR/homecare_files/` に復元します。復元数は `files_restored`、不足数は `files_missing` で確認してください。取り下げた添付は復元せず、不足にも数えません。添付ファイルの一覧を読み取れないときは、復元先を作る前に停止します。配送とは関係しないので同意待ちのマーカーは置かず、
`mcs_restore.py` の承認も使いません。稼働中の `data/homecare.db` は置換・削除しません。

**確認だけならここで止めます。** 添付が不足しても台帳の復元は完了することがあります。写しを取った後の手入力はMCSから取り直せません。稼働中の台帳と添付を残し、復元先との記録の差と `files_missing` を確認します。担当者が不足分の扱いと再入力の方法を決め、台帳を入れ替える場合だけ次に進んでください。

以下は、同じMacで同じ登録の在宅台帳だけを戻す場合の手順です。未登録の環境には未登録の台帳を使います。登録の違う台帳や登録前の台帳は、登録済みのMacで開けません。別のMacに引き継ぐ場合は在宅台帳だけを移さず、[同じ世代の収集台帳と一緒に復元](#inherit-registration)してください。

1. まちそいの常駐処理と、`--homecare-db` 付きで起動したチャット表示を人が止める。停止までに増えた記録も確認する。
2. `data/homecare.db` と、あれば `homecare.db-wal`・`homecare.db-shm` を別名（例 `homecare.before-restore/`）へ移す。
3. `NEW_DIR/homecare_files/` がある場合は、`data/homecare_files/` の既存ファイルを残し、不足分を補う。`NEW_DIR/homecare.db` を `data/homecare.db` へ移してから、チャット表示を起動し直す。

訪問の会話の録音を使っている台帳を戻すと、録音の設定は自動で無効になり、録音の開始と音声の再生が止まります。同じ薬局の新しいMacに[登録と台帳を引き継いだとき](#inherit-registration)も同じです。戻した台帳には、その後に取り消した同意が入っていないことがあるためです。文字は読めます。保留の印を残せないときは、同意・取消し・辞退の記録も受け付けません。保存先を直してから改めて記録してください。止まった状態は、管理者が設定で録音を有効にし直すまで続きます。同意の記録を確かめてから、管理者が設定を有効に戻してください（[まちそいの手引き](LOCAL_CHAT.md#訪問の会話の録音)）。

旧版の移行番号を超えた台帳は旧版では開けません。古い世代は、新しい版のまちそいで開いたときに移行します。更新を元に戻す場合は、まず[更新の手引きの §7](UPGRADE_AGENT.md#7-失敗時巻戻し)に従います。`rollback` で台帳も戻せた場合は、手作業で入れ替える必要はありません。

台帳も戻す場合、`rollback` は今の台帳で利用中の添付を調べます。停止前に調べるのは、台帳に記録したハッシュ値（SHA-256）を名前とする通常ファイルの有無とサイズです。記録と同じサイズのファイルが原本にも保管先にもなければ、常駐処理を止める前に中止します。停止後に今の台帳を退避するときは添付の内容も照合します。照合できなければ台帳を置き換えません。

更新前の台帳に必要な添付が不足していても、手動の巻戻しは完了することがあります。巻戻しの画面や端末、通知には不足数が出ません。両方の世代の台帳と添付を残し、巻戻しに使った更新前のコピー（`homecare-preupdate-*.db`）を上の `restore` で新しい私有ディレクトリに復元してください。その結果の `files_restored` と `files_missing` を確認し、台帳の記録と照合します。

巻戻し直前の記録は `homecare-rollback-*.db` で確認します。1.5.1以前へ戻した後の通知には、台帳を戻したことや保存先は出ません。このコピーは台帳を置き換える前に作るため、コピーがあるだけでは巻戻しの完了は分かりません。更新記録を読み、戻した版のまちそいが開くことも確認します。更新後の入力を取り出すには、次の手順で台帳の形式に対応した版を導入先とは別の場所に用意します。

<a id="homecare-rollback-read"></a>
#### 元の版へ戻した後に、更新後の入力を確かめる

例はv1.5.3からv1.5.2へ戻した場合です。戻す直前の版が違う場合は、例の `v1.5.3` をその版に置き換えてください。`$WORK` には、まだないフォルダーを、所有者だけが読める（0700）フォルダーの中に指定します。`$REPO` はプログラムのフォルダーです。台帳のコピーは、データの保存先（`MCS_ROOT`。指定がなければ `~/.mcs`）から読みます。

```bash
mkdir -m 700 "$WORK"
git clone --depth 1 --branch v1.5.3 "file://$REPO" "$WORK/code"
"$PY" "$WORK/code/mcs/ops/mcs_local_backup.py" restore \
  --backup homecare-rollback-YYYYMMDD-HHMMSS-XXXX.db --destination "$WORK/restored"
"$PY" "$WORK/code/mcs/ops/mcs_local_chat.py" \
  --snapshot "${MCS_ROOT:-$HOME/.mcs}/data/snapshots/ledger-snapshot.db" --all-patients \
  --homecare-db "$WORK/restored/homecare.db"
```

表示されたURLをこのMacで開くと、戻す直前の台帳を読めます。必要な記録は、いつものまちそいで入力し直してください。この画面で入力しても、使用中の台帳には反映されません。

この画面で確かめられるのは、台帳の記録と、写真・書類の一覧（題名など）までです。写真・書類の中身は開けません。取り出した中身は `$WORK/restored/homecare_files/` にあり、ファイル名は内容から計算した64桁の英数字で、拡張子は付きません。復元できた数は `restore` の結果の `files_restored`、見つからなかった数は `files_missing` に出ます。題名とファイル名の対応は、まちそいを `Ctrl+C` で止めた後、同じ端末で次のコマンドを実行して確かめます。

```bash
sqlite3 "file:$WORK/restored/homecare.db?immutable=1" \
  "SELECT patient_id, title, format, sha256 FROM patient_files WHERE withdrawn_at IS NULL ORDER BY file_id"
```

`sha256` の列がファイル名です。開くときは `$WORK` の中で複写し、`format` に合わせて `.jpeg`・`.png`・`.pdf` を付けてください。必要なものは、いつものまちそいで登録し直します。

`$WORK` には患者情報が入っているので、不要になったら削除してください。元の `homecare-rollback-*.db` は `data/backups/` に残ります。

原本 DB の日次 backup が1件も公開されていない状態が2日を超えて続くとき、または最新の検証済み backup が2日を超えて古いとき、健康状態は `backup_local_overdue` で要確認になります。検証待ちの写し（staged）がある間は、収集の制限時間による見送りを `backup_deferred_deadline` の理由で要確認にせず、`backup.local.staged` で検証が進行中と分かるようにします。台帳の日次 backup はこれらの判定に含みません。
台帳のコピーの失敗は収集の実行記録のエラー（`homecare_backup: …`）、見送りは `homecare_backup_skipped` に残るので、
`list` で台帳の世代の日付も確かめます。

<a id="policy"></a>
## 2. オーナーが先に決めるもの

外部保存先と保存の許可、鍵の保管者と取出し手順、SHA receipt の独立した
信頼経路、復旧点と停止許容時間、保持・削除、平文 scratch の保管と清掃、
端末・媒体の物理暗号化、OS OpenSSL の利用を承認してから実データに使う。
暗号化したデータの外部保存も外部保存の承認が必要。

CLI の `--policy` はアプリの `config.json` とは別の、明示した JSON ファイル。
`BackupPolicy.validate()` が要求する全項目は次のとおり。
下表は入力契約であり、値を代わりに決めるテンプレートではない。

| 必須フィールド | 型・受入条件 | 決める内容 |
|---|---|---|
| `destination` | 絶対パスの文字列 | 承認済み暗号化媒体の既存ディレクトリ |
| `destination_device` | 整数。現在の `stat().st_dev` と一致 | 正しい mount を人が確認して固定 |
| `destination_inode` | 整数。現在の `stat().st_ino` と一致 | ディレクトリ identity を固定 |
| `scratch_dir` | 絶対パスの文字列 | 承認済みローカル平文作業ディレクトリ |
| `policy_id` | `[a-zA-Z0-9_-]{1,64}` | 患者情報を含まない承認方針の識別子 |
| `key_custody_confirmed` | JSON の `true` | 端末外の鍵保管と回復責任を確認済みであること |
| `allow_os_openssl` | JSON の `true` | 固定 OS OpenSSL の利用を承認済みであること |
| `max_snapshots` | 1 以上の整数 | 保存数の容量上限。自動削除する保持数ではない |
| `deletion` | `"manual"` | 既定の削除方針。`ssd_prune` を明示しない限り、削除は人が範囲を承認して実施 |
| `max_rpo_seconds` | 1 以上の整数 | bundle 作成時刻と最後の正常 run 時刻の鮮度上限 |
| `max_snapshot_bytes` | 1 以上の整数 | 元DB・復号DB・添付本体に許可する最大サイズ。v3ではledger・homecare・添付本体を加えた平文合計 |

共通の `load_policy(path)` は `(BackupPolicy, scheduled_bool)` を返す。
追加の `scheduled` は boolean に限定し、省略は `false`、定期実行の許可は
JSON の `true` だけ。文字列・整数・`null` などは拒否する。`offsite --scheduled` でも
不正値は無効扱いの正常終了（`status:disabled`）にせず、`backup_policy_required` で
非ゼロ終了する。省略または `false` だけが `status:disabled` の終了 0。これは `BackupPolicy` の
必須フィールドではなく、定期登録を作る操作でもない。他の未知フィールドは受理しない。

`destination` と `scratch_dir` は既存、所有者が実行ユーザー、mode が
正確に `0700`、symlink を経由しない canonical な絶対パスであること。
両者は同じ場所・親子関係にしない。policy ファイルは所有者本人の通常ファイル、
`0600`、64 KiB 以下で、親ディレクトリも私有 `0700` が必要。
自動で mount・ディレクトリ作成・既存の権限変更は行わない。

`--state-dir` も明示した既存の私有 `0700` ディレクトリで、暗号化媒体と
同一・親子関係にしない。記録は `0600` で原子的に保存される。
別 `policy_id` の既存 `backup_state.json` を使い回すと拒否する。
読取り専用の `plan` / `preflight` は、通常の `data` 記録先配下にある
`data/snapshots/ledger-snapshot.db` を検査できる。元DBと記録を同じ
ディレクトリへ置く配置、媒体・scratchとの重複は拒否する。
媒体の identity が変わった場合も拒否するため、エラー回避だけを目的に
pin を書き換えず、対象の確認と方針の再承認を行う。

### setupからpolicyを対話で作る

外付けSSDなどのローカル媒体を使う場合は、上記の保存方針を決めた本人が
非共有の対話端末で次を実行できる。

```bash
~/.local/bin/mcs setup backup
```

setupは保存先・scratch・policy親ディレクトリを既存の検査と同じ条件で確認し、
現在の `device` / `inode` をpolicyへ固定して、新しいpolicy JSONを `0600` で作る。
保持数・RPO・DBサイズ上限・cron時刻・verify / drill の鮮度、削除方針の
`manual` は画面で本人が入力する。setupが値を推測して補うことはなく、
既存ディレクトリの権限も変更しない。権限 `0700` でない、symlinkを経由する、
pinが一致しない場合はpolicyも `config.json.backup` も保存しない。
homecare台帳がある環境で固定ファイルを選ぶときは、同日の `ledger-YYYYMMDD.db` /
`homecare-YYYYMMDD.db` として世代を証明できる形にする。証明できない固定ファイルは
定期実行がfail-closedになるため、通常は日次backupディレクトリを選ぶ。

作成後の `config.json.backup` では `enabled:true`・policyパス・backup元・
`schedule`・verify / drill の鮮度を保存し、policy側は `scheduled:true` とする。
これは定期実行の許可と描画用の設定だけで、launchd / cron への登録は
従来どおり `mcs setup services` が行う。鍵の生成をその場で選んだ場合は、
既存の `keygen` が対話端末へ一度だけ鍵を表示し、紙への控えと外部escrow訓練を案内する。
鍵を生成しない場合は、後から下記のCLI手順を使える。

対話setupで「ローカル媒体とクラウド」を選ぶと、クラウドのendpoint・bucket・国内region・URL形式・
write専用/read専用の認証情報変数名・timeout・Object Lock条件もpolicyへ保存できます。認証情報の値そのものは
setupに入力せず、policyにも保存しません。施設の契約と承認を確認した本人が、`.env`（0600）へwrite専用・read専用の値を分けて登録します。

### アプリ側の接続設定

提供済みの `config.json.backup` は以下のキーだけを持つ object。
省略時は無効、明示する場合は boolean の `enabled` が必要。
`enabled:true` の場合、残りのフィールドも明示する（`snapshot` と `snapshot_dir` はちょうど一方）。

| キー | 提供済みの入力契約 |
|---|---|
| `enabled` | boolean。アプリ接続の opt-in。`false` はその接続を無効化する |
| `policy` | 明示した絶対パス。上記の私有 JSON policy を指す |
| `snapshot` | 明示した絶対パス。固定の静的 DB ファイル。`snapshot_dir` と排他 |
| `snapshot_dir` | 明示した絶対パス。私有の静的日次 backup ディレクトリ。`snapshot` と排他 |
| `schedule` | オーナー指定の毎日の cron 式 `M H1,H2,... * * *`。minute（M）は0〜59 の1つ、hour は0〜23 を1〜24個、重複なしのカンマ区切り（例 `15 3 * * *`、`15 3,15 * * *`） |
| `verify_interval_s` | 明示した正の整数。最終 verify 記録に許す経過秒数 |
| `drill_interval_s` | 明示した正の整数。最終 drill 記録に許す経過秒数 |

`enabled:true` では `snapshot` と `snapshot_dir` のちょうど一方を指定する
（両方・どちらも無しは拒否）。

設定検証・`_service_subs` の `BACKUP_ENABLED` / `BACKUP_POLICY` /
`BACKUP_SNAPSHOT_DIR` 供給と、health の `load_policy` + `status` 読取りが
実装されている。health は proof 不在、失敗した試行、RPO 超過、
verify / drill 記録の期限超過を正常扱いにせず、理由を分ける。
鍵・receipt・私有パスは health へ転記しない。

health は `run_check.HOME/data` の記録、描画 wrapper は `DATA` の記録を使う。
手動 CLI で別の `--state-dir` を選んでも、health の読取り先が自動で変わるわけではない。
`last_drill_at` や health の正常判定だけでは、外部 escrow 鍵を人が取り出した
証明にはならない。実施方法も非機密の証拠として確認する。

policy JSON の任意項目 `independent_escrow_interval_seconds` は独立した保管先から
鍵を取り出す訓練の証拠に許す経過秒数です。正の整数を明示した場合だけ、
`last_escrow_drill_at` が無い・古いことを `backup_escrow_drill_overdue` として
健康監視の degraded 理由にします。規程ひな形の例は年1回ですが、コードに既定値はなく、
間隔と実施判断は施設の規程で決めます。未設定なら期限切れ判定はしません。
通知・記録へ出るのは理由コードと非機密の時刻・間隔だけで、鍵の値は保存・通知しません。
間隔の既定値、grace、登録済み job の存在はこの設定契約から推定しない。
`verify_interval_s` / `drill_interval_s` は証拠の鮮度条件であり、
それだけで別の verify / drill job を登録するものではない。

## 3. CLI の準備と鍵の初回 escrow

以下の shell 変数は、担当者が確認した値を指定する。
`PY` は動作確認済み Python 3.14 以上（導入済みのMacでは install.sh が用意した venv）、`REPO` は対象コードの絶対パス、
`POLICY` は承認済み policy、`STATE_DIR` はローカル記録先、
`SNAPSHOT_DIR` は私有の日次 backup ディレクトリ。
ここでは保存先、日付、閾値、予定時刻の具体値を仮定しない。
新規の私有ディレクトリを準備する場合は本人が `umask 077` と mode `0700` を
用い、既存ディレクトリを黙って chmod して流用しない。

初回だけ、オーナー本人が非共有の対話端末で実行する。
`ESCROW_REASON` は非機密の操作理由（2000文字以内）で、承認の記録として
`key_escrow.json` に保存される。鍵値を agent・チャット・画面例・
共有ログへ渡さず、端末の画面記録と出力保存先も本人が管理する。

```bash
"$PY" "$REPO/mcs/ops/mcs_backup.py" keygen \
  --state-dir "$STATE_DIR" \
  --show-escrow --confirm-human --reason "$ESCROW_REASON"
```

成功 JSON の `escrow_key_hex` だけが鍵。専用 service `mcs-backup` への保存と
read-back を行い、新規 account を使う。既存 service の鍵や
`key_escrow.json` があれば置換しない。通常の各コマンドは鍵を表示しない。

`key_escrow.json` の `escrow_displayed:true` は表示操作の記録であり、
端末外に保管できた証明ではない。`custody_confirmed` はこの操作では
`false` のまま。オーナーは外部保管と [escrow-key drill](#escrow-drill) を
確認してから、policy の `key_custody_confirmed` を承認する。
失敗・中断で `status:pending` が残った場合、鍵が保存されていないとは
断定できない。記録や Keychain を削除して再実行せず、本人が保管状態を照合する。

鍵の import・置換・rotation・既存鍵の再表示を行う CLI はない。
端末喪失時に `keygen` で新しい鍵を作っても、過去 bundle の復号鍵にはならない。

## 4. 手動 offsite、receipt の退避、status

稼働中の原本 `ledger.db` ではなく、検証済みの静的な日次 backup を指定する。
WAL / SHM / journal の sidecar があるファイル、symlink、容量超過、
鮮度不明・超過の復旧点は拒否する。

```bash
"$PY" "$REPO/mcs/ops/mcs_backup.py" offsite \
  --policy "$POLICY" --state-dir "$STATE_DIR" --keychain \
  --snapshot-dir "$SNAPSHOT_DIR"
```

`--snapshot-dir` は日付名の降順で valid な静的日次 ledger DB を選ぶ。
特定世代を選ぶ場合はこれを `--snapshot "$STATIC_SNAPSHOT"` に替える。
両方は指定しない。保存上限に達すると失敗し、旧世代を自動で消さない。

ledger が `ledger-YYYYMMDD.db` で、同じ backup ディレクトリに homecare の
日次 backup があるか、その親の data ディレクトリに live DB が見える場合は、
同じ日付の `homecare-YYYYMMDD.db` を必須の pair として v3 bundle に入れる。
同じ日付のものがない、日付が違う、homecare DB の検証に失敗する場合は、
ledger だけの新しい backup を作らず失敗する。
無関係な世代を黙って組み合わせない。明示するときは `--homecare-snapshot` を使えるが、
名前と日付は `homecare-YYYYMMDD.db` で ledger と一致している必要がある。
定期実行では `--state-dir` が data ディレクトリなので、そこに live `homecare.db` が
ある限り、日付名を持たない固定 `--snapshot` では世代を証明できず失敗する。
homecare を使う環境では `--snapshot-dir` の日次backup形を使う。
v3 では ledger・homecare・添付本体の平文サイズ合計を `max_snapshot_bytes` に対して検査する。

成功の receipt は stdout と `backup_state.json` に保存される。stdout receipt には member ごとの SHA が入るが、
`backup_state.json` と drill の運用記録は読取り上限内に保つため member 一覧や member ごとの SHA を複写しない。
member 証拠は暗号化 bundle の inner manifest と、復元・訓練先の `bundle_members.json` が持つ。
世代ごとの検証済み `sha256` とクラウド HEAD の証拠は、それぞれ1世代ずつ `generation_receipts/`・`cloud_objects/`
の小さなJSONへ分け、読めない・一致しないものは世代数の証拠にしない。
過去の証拠1件が壊れていても新しい保存やクラウド送信の成功記録は止めないが、
世代数や間引きは証拠を読めない状態として fail closed になり、健康監視は `backup_generation_evidence_invalid` を返す。backup CLI は通知先へ
直接送信せず、保存ごとの控えだけを私有の `backup_receipt_notices/` へ原子的に残す。
この控えを私有記録へ残せない場合は、backup を成功として記録しない。
定期実行では `--state-dir` が data ディレクトリなので、通知処理はこの控えを既存の
通知 outbox へ登録し、運用の通知先（`notify_system_target`）へ bundle 名・SHA-256・
作成日時・`policy_id` だけを送る。患者名・件数・ローカルパスは含めない。
手動で data ディレクトリ以外の `--state-dir` を使った場合、通知処理はその控えを
読まない。通知へ乗せる手動実行でも、稼働中の data ディレクトリを `--state-dir` に
指定する。
同じSHAの控えが同日に重複したときだけ運用通知の日次まとめに乗り、重複分は省略され得る。
SHAが違う保存は別の復旧証拠なので、同日でも控えを送る。通知処理へ登録された日ではなく、
receipt の作成日時で保存日を分ける。復元後の配送保留が残る間は、復元DBに残った控えを
承認なしに再送しない。通知が欠けていないか確認するときは私有の `backup_state.json` か、
承認済みの独立した保管先を使う。

媒体側の `.mcsb` と照合できる SHA と世代情報を、承認済みの独立した保管先へ
退避し、その保管が読めることを本人が確認する。鍵と receipt を暗号化媒体だけに
同居させない。転送・同期を使う場合、その権限と移送完了確認は別工程。
receipt の hash は検証時に媒体上のファイルから作り直して代用しない。

通知に届いた控えは、`verify --sha256` へ渡す値の写しとして使える。
通知の bundle 名・作成日時・`policy_id` が対象の保存に一致することを確認し、
`SHA-256:` の64桁の小文字 hex を `TRUSTED_SHA256` へ写して次を実行する。

```bash
"$PY" "$REPO/mcs/ops/mcs_backup.py" verify \
  --policy "$POLICY" --state-dir "$STATE_DIR" --keychain \
  --bundle "$BUNDLE" --sha256 "$TRUSTED_SHA256"
```

ただし、この通知先を SHA の控えの正式な独立保管先として認めるかは
オーナーの運用決定である。通知は控えの写しであり、MCS はその通知先を
オーナー承認済みの独立保管先とはみなさない。認めない運用では、通知の値だけを
正式な trusted receipt にせず、別の承認済み保管先へ退避した値と一致するかを
確認してから使う。

```bash
"$PY" "$REPO/mcs/ops/mcs_backup.py" status \
  --policy "$POLICY" --state-dir "$STATE_DIR"
```

`status` は鍵・SQLite・サービスへアクセスせず記録を読むが、policy の
私有ディレクトリと媒体 pin は検査する。`within_rpo:null` は復旧点不明、
`false` は許可された鮮度範囲外。成功した時刻だけでなく
`last_attempt_failed` も確認する。これは直近の操作の失敗に加え、直近の offsite
試行の失敗（`last_offsite_attempt_at` の試行）も示し、後続の verify / drill の成功では
解除されない。次の offsite 成功で解除される。失敗は過去の成功 receipt を取り消さないが、
新しい復旧点を作れたことにもならない。媒体・policy・記録が読めない場合は
正常な status を装わず非ゼロ終了する。

## 5. 自動 verify と人手 drill を分ける

自動 verify の対象は、担当者が事前に固定した `BUNDLE` と、
暗号化媒体とは別の信頼経路で得た `TRUSTED_SHA256`。鍵は Keychain のものを使う。

```bash
"$PY" "$REPO/mcs/ops/mcs_backup.py" verify \
  --policy "$POLICY" --state-dir "$STATE_DIR" --keychain \
  --bundle "$BUNDLE" --sha256 "$TRUSTED_SHA256"
```

全ファイル SHA と HMAC を復号前に検査し、復号・展開後に平文 SHA、
`valid_mcs_db`、`integrity_check`、`foreign_key_check`、schema と inventory の
一致を確認する。v3 では ledger・homecare それぞれの member SHA と完全性、添付本体の member SHA も確認し、
homecare は適用済み migration の連番・hash と、保存時の目録（inventory）にある対象表ごとの行数も照合する。
照合する表は版によって異なる。現行の目録で、まだ移行していない表の件数は `null`、移行済みで空の表は `0` になる。旧版の目録に後から追加した表の件数がなくても、その表をまだ作っていない世代なら検証できる。件数は台帳の一部の表で照合する。更新前のMacには台帳のDB全体を退避する。暗号化バックアップに含めない[患者ファイルや訪問の録音など](#1-保存物と保証範囲)は別に確認する。
Keychain の鍵で成功しても、外部 escrow から回復できる証明にはならない。
通常 verify の一時平文は終了時に掃除するが、クラッシュ・電源断後の残留と
安全消去は別の owner policy が必要。

<a id="escrow-drill"></a>
### 人の手入力 escrow-key drill

実施間隔はオーナーが決める。Keychain を使わず、外部保管した鍵を本人が
取り出して検証する。`--key-fd` が読むのは**改行なしの 32 バイトの binary**。
64 桁の hex 文字列、JSON、任意のパスフレーズをそのまま渡すと拒否する。

以下は Bash の対話端末で、hex を非表示で入力し、復号した 32 バイトを
そのコマンドの FD 3 だけへ渡す補助関数。鍵を argv・shell 変数・環境変数・
平文ファイルへ置かない。端末で非表示入力できなければ失敗させる。
関数の出力や FD をログ収集対象にしない。

```bash
backup_with_escrow() {
  "$PY" "$REPO/mcs/ops/mcs_backup.py" "$@" --key-fd 3 \
    3< <("$PY" -c '
import getpass, re, sys, warnings
warnings.simplefilter("error", getpass.GetPassWarning)
if not sys.stdin.isatty():
    raise SystemExit("private interactive terminal required")
value = getpass.getpass("Escrow key (64 lowercase hex): ")
if re.fullmatch(r"[0-9a-f]{64}", value) is None:
    raise SystemExit("expected exactly 64 lowercase hex characters")
sys.stdout.buffer.write(bytes.fromhex(value))
')
}

backup_with_escrow drill \
  --independent-escrow --confirm-human --reason "独立保管先からの鍵取得を確認" \
  --policy "$POLICY" --state-dir "$STATE_DIR" \
  --bundle "$BUNDLE" --sha256 "$TRUSTED_SHA256" \
  --destination "$NEW_DRILL_DIR"
```

`NEW_DRILL_DIR` はまだ存在せず、policy の `scratch_dir` の直下に置く。
結果は `ledger.db`、`drill.json`、同意待ちマーカーを保持し、v3 では
`homecare.db`（pairがある場合）と grouped member の証拠 `bundle_members.json` も保持し、添付本体を `attachments/` に保持する。
`STATE_DIR/drills/*.json` と `backup_state.json` にも記録する。
訓練用 DB を原本や稼働対象へ流用しない。

## 6. 訓練の証拠・保持・平文 cleanup

成功 inventory には schema、テーブル件数、状態別件数、取得・返信の集計、
最後の正常 run 時刻が入る。schema・hash・件数の一致と所要時間を記録し、
`requests` と `command_receipts` の件数は担当者が必ず確認する。
v3 の `bundle_members.json` には generation、pairing、各 member の file・SHA・sizeに加え、
DB memberのinventory（homecare は migration・固定対象テーブル件数）と、添付ごとの attachment_id が入る。
これは一般の command receipt ではなくbackup member evidenceなので、2 MiB+4 KiB の独立上限を持ち、
canonical JSONでなければ採用ゲートが拒否する。原本側の未取得・未保存情報まで復元できたとは記録しない。

共有する手書き証拠は件数・hash・時刻・所要時間だけにする。患者名、本文、
添付内容、鍵、認証情報、PHI を含むパス・自由記述・実投稿の匿名化例を
repo や共有ログへ入れない。運用 JSON は私有ローカル記録のまま保管する。

外付けSSDの自動間引きは既定OFFです。policy に次のような `ssd_prune` を明示した場合だけ、
offsite 成功後に日次・ISO週次・月次の残す世代数へ間引きます。世代順と日/週/月の判定には、媒体側で書き換え可能なmtimeではなく、
厳密に形を検証したgeneration receiptの `created_at` を使います。最新receiptの世代は常に残し、媒体上の全 `.mcsb` に
作成時の検証記録があり、現在 bytes のSHA-256が一致することを確認できなければ1件も消しません。
失敗はローカル保存の成功を取り消さず、クラウド側のObject Lock・ライフサイクルにも触れません。

```json
"ssd_prune": {"enabled": true, "daily": 30, "weekly": 12, "monthly": 12}
```

この値は設定例ではなく所有者決定の推奨世代です。policyに書かなければ判定も削除もしません。

scratch 内の一時作業ディレクトリと保持された訓練 DB は平文である。
クラッシュ残留、訓練コピー、移送中の平文を対象別に確認し、オーナー指定の
期限・保管先・削除方式で cleanup する。一律の `rm -rf` や無断の自動清掃は行わない。
unlink は安全消去の証明ではなく、ファイル暗号化・媒体暗号化と保管管理が必要。

## 6.5 S3互換クラウド保存（policy opt-in）

クラウドへ出すのは Mac 上で暗号化・認証済みの `.mcsb` だけです。平文DB、平文添付、
患者情報を含む未暗号化メタデータ、独立receipt、鍵は送りません。オブジェクト名は
既存の `snapshot-<32hex>.mcsb` のままです。保存先は施設の自前契約で、provider固有の
endpoint・bucket・アカウントをコードや既定値へ書きません。

policy に次の形を明示した場合だけアップロードします。`region_jurisdiction` は `jp`、
region は東京・大阪等の国内リージョンを明示し、国外リージョンは拒否します。
`endpoint` は HTTPS（loopback HTTP は合成検証専用）で、redirectは追わず、OS/環境変数のproxyは使いません。
`write_*` と `read_*` は別々の `.env`（0600）変数名です。write-only鍵をrestoreに使わず、
read-only鍵をuploadに使いません。値はログ・receipt・healthへ出しません。

```json
"cloud": {
  "endpoint": "https://<施設が契約したendpoint>",
  "bucket": "<施設が契約したbucket>",
  "region": "ap-northeast-1",
  "region_jurisdiction": "jp",
  "url_style": "path",
  "write_access_key_env": "MCS_CLOUD_WRITE_ACCESS_KEY",
  "write_secret_key_env": "MCS_CLOUD_WRITE_SECRET_KEY",
  "read_access_key_env": "MCS_CLOUD_READ_ACCESS_KEY",
  "read_secret_key_env": "MCS_CLOUD_READ_SECRET_KEY",
  "timeout_seconds": 10,
  "require_object_lock": true,
  "min_retention_seconds": 3024000
}
```

送信は SigV4 の PUT で、Content-MD5 と SHA-256 checksum を付けます。bundle は symlinkを辿らず、regular fileかつ
policyのbundle上限以内のものだけを開き、checksumとupload bodyの読取りも同じ上限で止めます。offsiteで確定したreceipt SHAと同じ開いたファイルを
checksumとuploadに使い、PUT後にも同一ファイルのSHA・サイズ・metadataを再照合して、checksum後・upload前後の置換や書換えを
成功証拠にしません。送信後に read-only 資格情報の HEAD で size・checksum・Object Lock保持期限を確認し、
`x-amz-object-lock-mode` が `COMPLIANCE` でない応答（missingまたは `GOVERNANCE` を含む）は immutable evidence として扱わず失敗にします。
この失敗は既に完了したローカルoffsite成功を取り消しません。PUT後のHEADや通信が失敗した場合、
クラウド側にオブジェクトが残っているか不明なことがありますが、MCS はクラウド側を削除しません。
保持は Object Lock と事業者側ライフサイクルに任せ、推奨は日次35日・月次13か月です。
事業者、account、bucket名、契約書面、ライフサイクル設定、MFAは運用上の未決値として施設が決めます。

`status` と健康監視の `backup.methods` には、同一Mac・外付けSSD・クラウドごとの最新日時、
世代数、書き換え不可世代数、日/週/月の世代数を出します。`generation_retention` を
policyへ明示した場合だけ不足を判定します。値を補いません。クラウドの世代数は
status 実行時にLISTせず、アップロード成功を独立記録したローカル証拠に基づくため、
`evidence_basis:"successful_upload_records_not_remote_listing"` を表示します。外付けSSD側は
`strict_receipt_created_at_and_file_existence_not_byte_revalidation` で、厳密なgeneration receiptとファイル存在だけを
保持・棚卸しの証拠にします。proofの無いファイルは世代に数えず、scan失敗や証拠不明は健康監視を `ok` にしません。
これは毎tickのbyte-level再検証ではないため、復元可能性は verify/drill が担い、pruneは削除前にhashを再照合します。
クラウドの実在性はクラウド復元訓練とHEAD確認で個別に検証してください。

```json
"generation_retention": {"daily": 30, "weekly": 12, "monthly": 12}
```

<a id="lost-terminal"></a>
## 7. 端末喪失後の鍵回復と held restore

<a id="inherit-registration"></a>
**薬局の登録を新しいMacに引き継ぐ場合**

薬局の登録を引き継げるのは、同じ薬局で使う**未登録の新しいMac**へ台帳を移す場合だけです。通常の初期登録や常駐サービスの起動より先に行います。同じ登録のMacに戻す場合や、未登録の台帳を未登録のMacに戻す場合は、登録の引き継ぎは不要です。

- 旧Macで本人IDを確認した後の[登録証](#registration-proof)と、その登録に対応するバックアップを用意します。登録証のMCS本人IDは正の整数で、収集台帳にある最新の本人記録と一致する必要があります。最新の記録がMCSの `users/self` から直接取得したものでない場合や、過去に直接取得した本人IDに別の値がある場合は引き継げません。
- 収集台帳の薬局の登録が登録証と一致することを確かめます。在宅台帳を使っている場合は、同じ登録の収集台帳と在宅台帳を同梱した世代を選んでください。別の薬局や別の登録の台帳は引き継げません。登録を確認できない場合や、登録後の環境に登録前の台帳を戻そうとしている場合は中止してください。
- 新しいMacでは、実行する本人が所有する空のフォルダー `~/.mcs`（権限 `0700`）だけを用意します。`data` と `config.json` は作りません。`MCS_ROOT` が別の場所を指していないことを確認してください。すでに設定やデータがある場合は、削除や上書きをせずに管理担当者に知らせてください。
- 登録証の写しは `~/.mcs` の外に置きます。`~/.mcs/.machisoi-tenant.json` に直接配置しないでください。実行する本人が所有する通常ファイルで、権限は `0600` にします。リンクは使いません。`REGISTRATION` にはそのファイルの絶対パスを指定してください。承認と再開が終わるまで、同じファイルを動かしたり差し替えたりしないでください。

**復元の順序**

1. オーナーと影響範囲を確認し、旧端末の扱い・認証情報失効を別の承認手順で決める。
   暗号化媒体、対応する独立 SHA receipt、外部 escrow 鍵、承認方針の記録を揃える。
   いずれかが欠ければ暗号化 bundle があってもこの経路は進めない。
2. 新しいMacに、検証対象のコード、Python 3.14、OSのOpenSSLを用意します。
   コードは `~/.mcs` の外に置き、`REPO` にそのフォルダーの絶対パスを指定します。`PY` には、導入前から使えるPython 3.14の実行ファイルの絶対パスを指定してください。以降は `cd "$REPO"` で移動して作業します。
   **`resume` が成功するまで `install.sh`（`--no-services` を付けた場合も含む）と `mcs setup` は実行しないでください。**
   先に導入すると `data` ができ、`restore` が配置を拒否します。設定ファイルに旧MacのログインIDがない場合は、登録を引き継ぐ `plan` も照合に失敗します。
   収集、通知、外部サービスとの接続、定期処理、復旧監視は停止したままにします。設定、認証情報、配送記録、添付ファイルの回復計画と、稼働再開の承認は別に確認します。
3. 本人が新端末上の媒体を識別し、既存の私有 `destination` と新しいローカル
   scratch・記録先を用意する。device/inode は新端末で再確認・承認する。
   元 bundle と同じ `policy_id` を用い、旧端末の pin・ローカルパスを無検証で
   再使用しない。鍵は `keygen` で作り直さず、外部 escrow を使う。
4. 上の `backup_with_escrow` 関数で、まず `drill` を行う。
   鍵・receipt・DB の検証が成功し、schema・件数・hash・正常 run 時刻を
   人が確認できてから、次の新規配置へ進む。
5. `NEW_DATA_DIR` は未作成で、親だけが既存の本人所有 `0700` の canonical
   絶対パスであることを確認する。暗号化媒体の下に置かない。
   稼働中や既存の `data/ledger.db` があるディレクトリは指定しない。
   登録を引き継ぐ場合は、新しいMacの最終配置先 `~/.mcs/data` を `NEW_DATA_DIR` に指定する。
   既存の保存先には上書きしない。

```bash
backup_with_escrow restore \
  --policy "$POLICY" --state-dir "$STATE_DIR" \
  --bundle "$BUNDLE" --sha256 "$TRUSTED_SHA256" \
  --destination "$NEW_DATA_DIR"
```

6. 成功時は `restore.json` と `awaiting_consent` のマーカーを DB 配置より先に
   永続化し、新規ディレクトリにだけ `ledger.db` を配置する。v3 では
   `bundle_members.json` も先に永続化し、pairがある場合は `homecare.db` を同じ新規ディレクトリへ配置し、
   現行形式の添付本体を `attachments/<attachment_id>` に配置する。
   新しい暗号化bundleの `restore.json` は version 2 で `backup_format` を持ち、member 内訳は
   `bundle_members.json` と stdout で確認する。`restore_pending:true`、plain SHA・
   inventory の一致、私有権限を確認する。配置競合が起きても既存 ledger を置換せず、
   競合ファイルと hold を保持する。サービス起動・配送照合・通知・原本へのコピーは
   この CLI は行わない。`mcs_restore` のplan/approve/初回resumeは ledger に加え、grouped bundleでは
   `homecare.db` のSHA・inventoryと添付全件のSHA・size・欠落を `bundle_members.json` と照合し、
   認証されたmemberに無い `homecare.db`・添付・中間 `attachments/` symlinkもfail closedにします。
   採用後の `writers_resumed`・重複 `resume` では、通常の書込みで台帳の内容が変わるため、復元時のDB全体のハッシュとの一致は求めません。台帳の所属は引き続き確認します。
   添付は欠落している場合だけ通常pruneとして許し、存在する添付はmember evidenceのSHA・sizeに一致することを確認します。
   ledgerに加えてhomecareもinode/deviceで束縛し、削除・別DBへの置換は拒否します。添付にはpruneを許すためinode/device束縛を付けません。
7. [同意・稼働再開の境界](#consent)で停止する。成功した復号・配置を
   通知再開や原本上書きの許可として扱わない。

既存のv1形式は引き続き `verify`・`drill`・`restore` を行えますが、収集台帳だけを含みます。在宅台帳を使う場合は、両方を同梱したv3形式のバックアップを選びます。復元先に別の在宅台帳を後から追加しても、承認には進めません。在宅台帳を使う環境では、同じ世代の2つの台帳がそろわないと、新たな暗号化バックアップの作成も失敗します。

`max_rpo_seconds` は offsite 作成だけでなく通常の verify / drill / restore にも適用される。
端末喪失から時間が経った世代や最後の正常 run が古い世代は、通常経路では
`backup_rpo_exceeded_or_unknown` で拒否され得る。例外復旧は、対象世代を `--bundle` と
独立receiptで指定し、失われる範囲の表示を確認したうえで
`--allow-expired-generation --confirm-human --reason` を付ける場合だけ許可される。
承認なしのbypassはなく、値を勝手に増やして通さない。

<a id="consent"></a>
## 8. 同意・稼働再開の境界

新端末 restore は**配置後も同意待ち**で終わる。
[notify_reconcile](../../mcs/notify/notify_reconcile.py) は
`awaiting_consent` を解除せず、照合を skip する。
run_check の同意待ち経路も通常の収集・derive・送信を凍結する。
マーカーを手で消したり、phase を書き換えたりして迂回しない。
`--no-notify` だけでは outbox への登録防止や復元承認にはならない。

更新の巻戻しでDBを復元するときは、[ops.restore_approve](../../mcs/ops/commands/mcs_operations.py) で
人の確認、承認者（actor）、理由（reason）を受け付け、受付票（receipt）をDBに保存します。
[更新ツール](../../mcs/ops/mcs_update.py)は損失報告の `report_id`、`backup_sha256`、`backup_schema` が
すべて一致する受付票だけを使います。過去の更新承認では代用できません。

チャットからの承認は受付時とDBを置き換える直前に開発者の登録を確認します。
チャットで `developer_unverified` と表示されたら、設定が読めるようになってから、もう一度操作してください。
送信後の取込みで設定を読めなかった場合は、依頼を残して次の取込みで登録を確認し直します。
その間もMacの端末から届いた別の復元承認を処理できます。
登録を解除する前に受付が済んだ承認は、同じ人を登録し直しても使えません。
基準は受付票を保存した時刻です。チャットで承認してから受付までに登録を解除して登録し直すと、その承認が使われることがあります。
DBを置き換えた後の照合には再承認は不要です。

提供元設定が分割形式（v2）か単一形式（v3）で確定した導入先では、独立復旧ツールは巻戻しを保留します
（`provider_rollback_hold`）。承認済みでも更新ツールが必要です。起動できないときは修復してから
`"$PY" mcs/ops/mcs_update.py recover` を実行してください。

チャットと承認の取込みが動いていれば、登録した開発者は `/mcs` で承認できます。
単独運用（standalone）で復元の保留中にホストが再起動すると、`/mcs` も承認の取込みも動きません。
未承認の場合は、下記の手順でMacの端末から承認してください。

独立復旧ツールが巻戻しを進められる場合も、設定を検証し、開発者の登録を確認します。
職員と結び付けた登録は、在宅台帳と照合できる更新ツールだけが使います。
旧版の受付票に承認元の記録がなければ、承認者IDの先頭を見て、画面やチャットでの承認か、端末での承認かを区別します。

設定や在宅台帳を読めず登録を確認できない間は承認を残し、復元を保留します。
単独運用で保留が続くときは、設定と在宅台帳が読めるようになってから
`"$PY" mcs/ops/mcs_update.py recover` を実行してください。受付済みの承認をもう一度確認します。

登録を確認できないときも、Macの端末で復元を承認できます。`data/restore_report.json` で損失を確認し、次のコマンドで承認してください。
報告の3つの値を順に `REPORT_ID`、`BACKUP_SHA256`、`BACKUP_SCHEMA` に設定します。
`ACTOR` には端末で承認する人を識別できる値を、`REASON` には理由を指定します。チャットのIDや以前の `--command-id` は使わないでください。

```bash
"$PY" mcs/ops/mcs_update.py restore-approve \
  --report-id "$REPORT_ID" --backup-sha256 "$BACKUP_SHA256" \
  --backup-schema "$BACKUP_SCHEMA" --confirm-human --actor "$ACTOR" --reason "$REASON"
```

この操作でDB全体がバックアップ時点に戻るため、タスクの状態・改訂・操作履歴も巻き戻ります。
損失報告の件数は投稿と添付の2表、配送履歴の7表が対象です。内容のハッシュには `artifacts` の履歴も含みます。
意味解析の保留・未保存の記録があるときは、同じ内容がバックアップにない件数も別に示します。
タスクや操作履歴を含む全DBの差分は分かりません。
損失報告の件数は対象表の行数差です。同数の追加と削除は相殺されます。
本文の訂正、配送状態の変更、対象外の表は件数に現れません。
表示件数が0でも損失がないとは判断できません。
承認前にバックアップ時点とその後のタスク・操作を含め、DB全体への影響を確認してください。
backup CLI の `restore.json` はこの損失報告には使えません。このモジュールには offsite 配置後の hold を
解除する汎用 CLI もありません。

専用の[mcs_restore.py](../../mcs/ops/mcs_restore.py)で、復元DB・bundle・報告・
マーカー・配置先identityを束縛した`plan → approve → resume`を行う。
人のactor・reason・鍵保管の参照は明示入力で、既定値はない。
DBの置換・改変・承認との不一致・公開中断は保留を維持する。
実データでの実行は別途確定した人の同意が必要で、サービスは開始しない。

`DEST` は最終配置先の絶対パスです。暗号化バックアップの `BUNDLE_SHA` には独立した記録と照合した `TRUSTED_SHA256` を使います。

通常の復元でも登録を引き継ぐ場合でも、`plan`・`approve`・`resume` は**すべてのオプション名を省略せず**に指定してください。従来のオプションも略称では受け付けません。再開済みかどうかを調べる `resumed` の使い方は変わりません。

**[同じ薬局の新しいMacへ登録を引き継ぐ](#inherit-registration)場合**は `DEST` を `"$HOME/.mcs/data"` にします。下の `plan`・`approve`・`resume` の3つすべてで、`--destination "$DEST"` の直後に `--inherit-registration "$REGISTRATION"` を追加してください。引き継ぎにも人の承認が必要です。通常の復元や確認用の `resumed` にはこの引数を付けません。

```bash
"$PY" mcs/ops/mcs_restore.py plan \
  --destination "$DEST" --source-sha256 "$BUNDLE_SHA"

"$PY" mcs/ops/mcs_restore.py approve \
  --destination "$DEST" --source-sha256 "$BUNDLE_SHA" \
  --plan-sha256 "$PLAN_SHA" --confirm-human \
  --actor "$ACTOR" --reason "$REASON" \
  --custody-ref "$CUSTODY_REF" --delivery-policy hold_all

"$PY" mcs/ops/mcs_restore.py resume \
  --destination "$DEST" --receipt-sha256 "$RECEIPT_SHA" \
  --confirm-human --actor "$ACTOR" --reason "$REASON"
```

`PLAN_SHA`と`RECEIPT_SHA`は対応する直前の結果から取得する。actorとreasonは
receiptと一致させる。別の配置先や古い承認の値を流用しない。
採用後の通常のDB更新は許容するが、DB identityと元の復元証拠を継続検証する。

**登録の引き継ぎが途中で止まった場合**

`plan` と `approve` ではまだ端末を登録しません。`resume` の途中で止まったり、`restore_resume_blocked` と表示されたりしたら、保留のまま管理担当者に知らせてください。保留や登録の記録を手で削除しないでください。

責任者が、引き継ぎの保留（`~/.mcs/data/backup_restore_blocked.json`）が計画・承認と一致し、再開の記録（`~/.mcs/data/backup_restore_resume.json`）がないことを確認します。別の保留がある場合や、一致を確認できない場合、再開の記録と保留が両方ある場合は、ここで止めてください。

- **登録途中の記録（`~/.mcs/.machisoi-tenant.pending`）が残っている場合**は、責任者が同じ `resume` を再実行できます。`--inherit-registration "$REGISTRATION"` を付け、同じ登録証の写し、承認の `RECEIPT_SHA`、確認者、理由を使い、人がもう一度確認します。照合に失敗したら保留のまま止めます。
- **登録途中の記録が消え、本登録だけが残った場合**は、同じ引き継ぎを繰り返せません。責任者が端末の登録と薬局の登録証の一致を確かめ、復元した台帳に書き込みがないことを確認します。責任者が復元のやり直しを承認した場合に限り、次の順に進みます。
  1. 常駐処理を止めたまま、保留と承認の記録を含む `data` 全体を本人だけが扱える別の場所に退避します。端末と薬局の登録は残します。
  2. 同じバックアップを再検証して、未作成の `~/.mcs/data` へ復元し直します。
  3. 登録済みのMacへの復元として、`--inherit-registration` を付けずに `plan`・`approve`・`resume` を最初から行います。前の計画や承認は流用できません。

<a id="after-handover"></a>
**新しいMacで `resume` が成功した後（薬局の単独運用）**

`resume` の結果に `"writers_resumed": true` と `"delivery_policy": "hold_all"` があることを確認します。`resume` は常駐サービスを起動しません。責任者が稼働再開を承認してから、[導入手順](SETUP_AGENT.md)で必要な機能と権限を確かめ、次の順に一つずつ進めてください。

1. 検証したコードのフォルダーで `./install.sh --mode standalone --no-services` を実行します。定期収集などの常駐サービスの登録と初期設定は後で行います。復旧監視は別に導入されます。
2. `~/.local/bin/mcs setup` で旧Macと同じMCSログインIDを入力し、専用Chromeで薬局の共有アカウントを確認します。確認を後で行う場合は `~/.local/bin/mcs setup browser` を使います。職員のログインや固定URLなど、必要な設定も確認してください。
3. 設定と本人確認が済んだら `~/.local/bin/mcs setup services` で常駐サービスを登録します。初回の収集を確認し、新しいバックアップと[登録証の写し](#registration-proof)を用意します。

この経路が再開するのは**収集のみ**で、`hold_all`による配送・照合の保留は残る。
添付実体と配送journalの欠落、失われた範囲、初回tickの再通知範囲は別に確認し、
配送を再開する許可にはしない。
既存の `notify_max_age_h` は正の有限値を要求するが、ここで時間数を推定しない。
配送済みか不明なものを未配送扱いで再送しない。

古い offsite 世代からの復元では、圧縮済み journal や失われた配送証拠を
復元 DB が補えるとは限らない。DB の件数・暗号の成功で配送履歴の完全性を
主張せず、必要な通知を人が照合する。[ライフサイクル仕様](../specs/lifecycle-spec.md)参照。

## 9. 定期登録の実装と実機での確認

定期 [wrapper](../../deployment/scripts/mcs_offsite.sh) は既定無効。
現行 wrapper は描画時の明示 opt-in（または `--enable`）と、私有 policy の
`scheduled:true` の両方を要求し、更新中の marker があれば起動しない。
`services`は明示した毎日の時刻でHermes cronへ追加し、独立runtimeは同じjob定義を
単一host内で実行する。backupを無効にすると、追加したバックアップ用のジョブだけを外す。
描画済み wrapper が既にあり、一回の offsite 実行を明示承認した場合だけ、
次の明示呼出しを使える。`RENDERED_WRAPPER` は private な配備候補の絶対パスで、
未置換の source template をそのまま実行しない。この操作は定期登録を作らない。

```bash
/bin/bash "$RENDERED_WRAPPER" --enable \
  --policy "$POLICY" --snapshot-dir "$SNAPSHOT_DIR"
```

登録が完了したとの親側の確認と、実機の承認・検証が揃うまでは、
定期 job・外部媒体への退避・警報が継続して動いているとは主張しない。

非ゼロ終了時は秘密値や本文を含めずエラートークンを報告する。
鍵・MAC・receipt 不一致なら同じ媒体から hash を取り直して通さない。
媒体 pin 変更・RPO 超過・保存上限・私有権限の不足はオーナー判断に戻す。
途中の keygen、既存 destination、競合 ledger を無断で削除して再実行しない。
原本や端末外の保存物を変える前に、対象・復旧手段・承認範囲を確定する。


## 定期保存後の隔離復元訓練

既存の定期保存を有効にしている場合でも、復元訓練は自動で有効になりません。
オーナーが平文の保持に同意した場合だけ、既存policyへ次の任意項目を追加します。
値は設定例です。周期・検査予算・証跡上限は運用条件に合わせて決めてください。

```json
"periodic_drill": {
  "interval_seconds": 604800,
  "max_steps": 100000000,
  "max_seconds": 120,
  "max_records": 24,
  "retain_plaintext": true,
  "source": "offsite"
}
```

`offsite --scheduled` の保存成功後、期限が来ていれば、その保存の独立したローカルreceiptを
固定して既存の復号・DB検証・同意待ち配置を実行します。媒体側の隣接receiptへは切り替えません。
`source:"cloud"` を明示した場合は read-only 資格情報で同名オブジェクトを取得し、
独立receiptのSHA-256と一致した場合だけ復号・検査・隔離配置へ進みます。receiptと違う取得物は使いません。
`max_steps` はSQLite検査ごとの上限、`max_seconds` は暗号処理と検査で共有する期限です。
停止したファイルシステムI/Oまで厳密な時間内に中断できる保証はありません。

保持先は `scratch_dir/periodic-drill` の1枠です。`held/` に同意待ちの復元DBを置き、
v3 では `homecare.db`（pairがある場合）と `bundle_members.json`、`attachments/` も置きます。`work/` に認証済み束・
復号途中の作業ファイルを保持します（v3 の展開前 payload は `payload.gz`）。
中断・失敗もこの枠に含め、自動削除も別枠の追加も行いません。容量確認には束上限の3倍と
平文上限を用い、ファイルシステム管理領域や他の処理の消費は別途余裕を見込んでください。
実サービスの起動・通知・本番DBへの復元は行いません。添付本体はv3 bundleにある範囲で隔離配置まで検証しますが、
認証情報・配送journal・`data/homecare_files/` の復旧、独立保管鍵による復旧を証明する訓練とは分けます。

`status` の `periodic_drill_due` と `periodic_drill_status` で、期限と枠の占有を別々に確認します。
前回の枠が残っていれば期限超過のまま停止します。更新・復元の保留中も新しい訓練は行いません。
成功日時は訓練と証跡の確定後だけ更新し、保存の成功記録を訓練失敗で巻き戻しません。
証跡上限へ達した場合は停止し、履歴を自動で削除しません。

成功した枠を確認して手動で整理すると、次の期限到来時に再実行できます。
失敗・中断した枠は、原因と残骸を確認して手動で整理したうえで、`status` の
`periodic_attempt_id` を指定して確認を記録します。この操作自体はファイルを削除せず、
成功日時や復号結果を作りません。鍵も不要です。

```bash
"$PY" mcs/ops/mcs_backup.py review-drill \
  --policy "$POLICY" --state-dir "$STATE_DIR" \
  --attempt-id "$OBSERVED_ATTEMPT_ID" \
  --confirm-human --reason "原因と保持物を確認して整理した"
```

訓練中・枠が残っている場合・試行IDが変わった場合は確認を受け付けません。
失敗履歴と確認理由のSHA-256を証跡へ残します。policyの内容を変更して不明な試行を
回避することもできません。旧版へ戻す場合は元policyを保持し、旧版が知らない
`periodic_drill` 項目を戻してください。復元物と証跡の削除は版の切戻しに含めません。
