"""保存済みの解析結果を圧縮形式へ移す（または元に戻す）コマンドの引数と端末向けの案内をまとめる。"""
from cli_args import JapaneseArgumentParser


class CompressParser(JapaneseArgumentParser):
    error_title = "指定した引数を確認してください（artifact_compress_arguments_invalid）。"


def build_parser(default_kinds):
    kinds = "、".join(default_kinds) if default_kinds else "なし（--kinds の指定が必要）"
    parser = CompressParser(
        prog="mcs_artifact_compress.py",
        description="台帳に保存済みの解析結果の本文を圧縮形式へ書き換えます（--decode で元の形式へ戻します）。\n"
                    "既定は試行で、対象の件数と保存バイト数だけを表示し、台帳は変更しません。\n"
                    "書き換えるのは --apply、--confirm-human、--reason をすべて指定した場合だけです。\n"
                    "実行前に台帳のバックアップを取ってください。空いた容量は台帳の中で再利用され、"
                    "ファイルの大きさは変わりません。",
        epilog=f"既定の対象: {kinds}。圧縮はこの版が新しい行を圧縮して書く種類だけに使えます。")
    parser.add_argument("--kinds", help="対象の種類をカンマ区切りで指定します（既定は上の一覧）")
    parser.add_argument("--decode", action="store_true",
                        help="圧縮した行を元の形式へ戻します。圧縮に対応する前の版へ戻す前に使います")
    parser.add_argument("--apply", action="store_true", help="試行ではなく、台帳を書き換えます")
    parser.add_argument("--confirm-human", action="store_true",
                        help="人が試行の結果を確認した場合のみ指定します。書き換えには必須です")
    parser.add_argument("--reason", help="書き換える理由（患者情報・本文・秘密を含めない、2000文字以内）")
    parser.add_argument("--after-id", type=int, default=0,
                        help="前回の記録の next_after_id。途中から続けるときに指定します（既定は先頭から）")
    parser.add_argument("--max-seconds", type=float, default=300.0,
                        help="今回の書き換えに使う最長の秒数（既定は300秒、最長3600秒）。続きは再実行します")
    return parser


def result_hint(result):
    if result["dry_run"]:
        return ("試行のため台帳は変更していません。内容を確認し、バックアップを取ったうえで "
                "--apply --confirm-human --reason を指定して実行してください。")
    if result["status"] == "complete":
        totals = result["totals"]
        message = "対象の行をすべて確認しました。結果は record に記録しています。"
        if totals["unreadable"] or totals["conflict"]:
            message += (f'読み取れない行が{totals["unreadable"]}件、競合した行が{totals["conflict"]}件あり、'
                        "これらは書き換えていません。")
        if result["mode"] == "decode":
            message += "圧縮に未対応の版を起動する前に、--decode の試行で圧縮行が0件になったことを確認してください。"
        return message
    if result["status"] == "lock_busy":
        return ("ほかの保存処理が続いているため途中で止めました。少し待ってから、"
                "record の next_after_id を --after-id に指定して続けてください。")
    return "制限時間に達したため途中で止めました。record の next_after_id を --after-id に指定して続けてください。"


def refusal_hint(code):
    # Only internal codes are matched; SQL errors and paths stay private.
    if code in ("artifact_compress_kinds_invalid", "artifact_compress_kinds_required"):
        return "--kinds に対象の種類をカンマ区切りで指定してください。"
    if code == "artifact_compress_kind_not_enabled":
        return "この版が圧縮して書かない種類は圧縮できません。書込みを有効にした版を適用してから実行してください。"
    if code == "artifact_compress_confirmation_required":
        return "書き換えには --confirm-human と、患者情報を含まない --reason（2000文字以内）が必要です。"
    if code in ("artifact_compress_cursor_invalid", "artifact_compress_time_invalid"):
        return "--after-id は0〜9223372036854775807の整数、--max-seconds は1〜3600秒で指定してください。"
    if code in ("ledger_unavailable", "update_in_progress", "restore_in_progress"):
        return "台帳を書き換えられる状態ではありません。更新や復元の状態と台帳の場所を確認してください。"
    if code == "artifact_content_roundtrip_mismatch":
        return "圧縮した内容が元と一致しないため止めました。その回の書き換えは取り消しています。担当者に連絡してください。"
    return "結果を確認できません。台帳の状態と記録を確認し、同じ指定で繰り返す前に担当者に確認してください。"
