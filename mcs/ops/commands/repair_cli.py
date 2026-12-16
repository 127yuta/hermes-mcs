"""復旧の調査と確認記録に使うコマンドの引数と端末向けの案内をまとめる。"""
from cli_args import JapaneseArgumentParser


class RepairParser(JapaneseArgumentParser):
    error_title = "指定した操作と引数を確認してください（repair_arguments_invalid）。"


PLAN_NOTE = "stages の commands は計画の説明です。コピーして実行しないでください。"


def build_parser(stages, reasons):
    parser = RepairParser(
        prog="mcs_repair.py",
        description="保存済みの写し（snapshot）を調べ、確認結果を記録します。\n"
                    "どの操作も、原本DBの修復や添付の再取得は行いません。",
        epilog="最初に mcs_repair.py plan --help で写しの指定方法を確認してください。")
    subs = parser.add_subparsers(dest="command", required=True, metavar="操作名")
    snapshot = "計画を作る時点の静的な写し。稼働中のDBは指定しないでください"
    scope = "対象範囲の設定ファイル。プロジェクトを限定した計画では同じ範囲を指定します"
    output = "本人専用のフォルダ（0700）に作る新規ファイル。上書きはしません"
    p = subs.add_parser("plan", help="写しを調べ、確認する順序を表示します",
                        description="確認候補と取得状態をJSONで表示します。" + PLAN_NOTE)
    p.add_argument("--snapshot", required=True, help=snapshot)
    p.add_argument("--nonce", help="計画を区別するUUID。省略すると新しく発行します")
    p.add_argument("--scope-config", help=scope)
    p.add_argument("--max-steps", type=int, default=10_000_000, help="調査の処理量の上限（既定は1000万ステップ）")
    p.add_argument("--out", help=output)
    p = subs.add_parser("attachments", help="保存済みの添付を照合します",
                        description="端末には集計を表示します。個別のIDと次の開始位置を残すには --out を指定してください。")
    p.add_argument("--snapshot", required=True, help=snapshot)
    p.add_argument("--attachment-root", required=True, help="対象の写しに対応する添付保存先の絶対パス")
    p.add_argument("--limit", type=int, default=1000, help="今回調べる件数（既定は1000件、最大10万件）")
    p.add_argument("--max-seconds", type=float, default=30.0,
                   help="調査と前後の照合それぞれの制限時間（既定は各30秒、最長で指定の3倍）")
    p.add_argument("--after-id", type=int, default=0,
                   help="前回の非公開ファイルの next_after_id。初回は省略します")
    p.add_argument("--out", help=output)
    shared = {
        "plan": "plan で保存した計画",
        "snapshot": snapshot,
        "current-snapshot": "今回の確認に使う新しい静的な写し",
        "log": "確認結果を順に記録する本人専用のファイル（0600）",
        "nonce": "計画の nonce（UUID）",
        "plan-digest": "計画の plan_digest",
        "backup-db": "別の記憶装置に保存し、元の写しと一致することを確認したバックアップ",
        "backup-sha256": "照合に使うバックアップのSHA256",
    }
    for name, title in (("record", "確認した段階を1つだけ記録します"),
                        ("finalize", "記録済みの段階と残りの段階を集計します")):
        p = subs.add_parser(name, help=title, description=title + "。記録がそろっても修復の完了を意味しません。")
        for field, text in shared.items():
            p.add_argument("--" + field, required=True, help=text)
        p.add_argument("--scope-config", help=scope)
        if name == "record":
            p.add_argument("--stage", choices=stages, required=True, help="計画にある順序で指定します。最初は backup です")
            p.add_argument("--status", choices=("observed", "skipped", "blocked"), required=True,
                           help="確認済み、対象なしで省略、条件不足などで中断のいずれか")
            p.add_argument("--confirm-human", action="store_true", help="人が内容を確認した場合のみ指定します。記録には必須です")
            p.add_argument("--reason", choices=reasons, required=True, help="記録する理由。対象なしで省略する場合は no_candidates")
            p.add_argument("--operator-sha256", required=True, help="操作者を識別するSHA256。氏名を直接入れないでください")
            p.add_argument("--code-version", required=True, help="確認に使った版番号（数字3組）またはコミットの識別子")
            p.add_argument("--errors", type=int, default=0, help="エラー件数。1件以上なら次の段階へ進めません")
            p.add_argument("--receipt-sha256", help="すでに適用済みの操作を参照する場合に指定する payload_hash")
        else:
            p.add_argument("--out", help=output)
    return parser


def result_hint(command, result, out):
    if command == "plan":
        if not result["audit"]["ok"]:
            return "写しの検査を通過していません。audit の内容を確認し、ここで止めてください。"
        return "計画を作成しました。" + PLAN_NOTE
    if command == "attachments":
        if result["partial"]:
            if not result["checked"]:
                return "照合を開始できないまま時間切れになりました。未確認の添付を欠落と見なさず、制限時間と対象を確認してください。"
            if out:
                return "調査は途中です。保存したファイルの next_after_id を --after-id に指定して続けてください。"
            return "調査は途中です。次の開始位置を残すには、同じ範囲に --out を付けて調べ直してください。"
        return "今回の指定範囲を調べました。添付の再取得はしていません。"
    if command == "record":
        if result["status"] == "blocked":
            return "中断を記録しました。次の段階には進めません。"
        return "確認結果を記録しました。修復の実行や承認はしていません。"
    return ("計画の全段階が記録されています。" if result["record_sequence_complete"] else
            "全段階の確認は済んでいません。recorded_stages と pending_stages を確認してください。") + "修復の完了は判定していません。"


def refusal_hint(error):
    # Match only internal codes. Input values, SQL errors and paths stay private.
    if isinstance(error, FileExistsError):
        return "保存先にはすでにファイルがあります。既存の内容を確認し、別のファイル名を指定してください。"
    code = error.args[0] if type(error) is ValueError and error.args else None
    if code in ("static_snapshot_required", "snapshot_changed", "current_snapshot_changed"):
        return "調査中に変わらない静的な写しが必要です。稼働中のDBは指定しないでください。"
    if code in ("private_path_required", "private_audit_log_required"):
        return "本人専用のフォルダ（0700）とファイル（0600）を指定してください。リンクは使えません。"
    if code in ("plan_incompatible", "plan_tampered_or_snapshot_changed", "plan_scope_required"):
        return "元の計画、対象範囲、写し、nonce と plan_digest の組み合わせを確認してください。"
    if code in ("stage_order_required", "previous_stage_blocked"):
        return "段階を飛ばしたり、同じ記録を繰り返したりすることはできません。直前の記録と中断の有無を確認してください。"
    if code in ("stage_prerequisites_unverified", "skip_prerequisites_unverified", "plan_prerequisites_unverified"):
        return "次に進む条件を確認できません。計画と写しの検査結果、取得範囲、未確認の候補を照合してください。"
    if code == "independent_backup_required":
        return "元の写しとは別の記憶装置に保存したバックアップを指定してください。"
    if code in ("backup_proof_required", "backup_snapshot_mismatch", "backup_hash_unverified",
                "backup_evidence_changed", "backup_audit_unverified"):
        return "バックアップを照合できません。元の写し、保存先、SHA256 と検査結果を確認してください。"
    if code in ("stage_reason_invalid", "operator_metadata_invalid"):
        return "確認結果とその理由、操作者の識別情報、記録に必要な人の確認がそろっているか確かめてください。"
    return "結果を確認できません。写しと計画の一致、入力条件、保存先の権限と既存の記録を確認してください。"
