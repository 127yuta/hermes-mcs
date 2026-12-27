"""MCS snapshot 閲覧 CLI の引数パーサー定義。"""
from pathlib import Path

from cli_args import JapaneseArgumentParser
import mcs_requests as requests
from mcs_util import HOME


class _Parser(JapaneseArgumentParser):
    def error(self, message):
        self.exit(2, '{"ok":false,"error":"bad_arguments"}\n')


# Keep names, order and explanations together. Only the commands below ask
# for standard input and explicit approval. Other queries do not enqueue work.
_CONTROLS = {
    "scan": "指定した患者の記録を再取得するよう依頼します",
    "retry": "指定した処理を再試行するよう依頼します",
    "pause": "意味解析の一時停止を依頼します",
    "resume": "意味解析の再開を依頼します",
    "adopt_summary": "確認した要約の採用を依頼します",
    "signal_dismiss": "シグナルの却下を依頼します",
    "signal_policy": "シグナルの方針変更を依頼します",
    "refstat_approve": "参照統計の承認を記録するよう依頼します",
    "card_resolve": "通知カードの送信結果を照合し、解決を依頼します",
    "card_part_resolve": "通知の一部の送信結果について解決を依頼します",
    "card_part_tracking_ack": "長さ制限で拒否された過去の送信の確認を記録します",
    "attachment_identity_confirm": "保留中の添付の同一性を確認した記録を残します",
    "patient_notify_level_set": "患者ごとの通知レベルの変更を依頼します",
    "patient_context_recheck": "患者1人の患者コンテキストの解析保留を解き、再確認を依頼します。結果は消しません",
}
_REQUESTS = {
    "list": "依頼を一覧で確認します", "show": "指定した依頼を確認します",
    "create": "依頼の新規登録を申請します", "update": "依頼の変更を申請します",
}
_VIEWS = {
    "status": "取得状況と最終更新を確認します",
    "search": "保存済みの投稿を検索します",
    "timeline": "元投稿を時系列で読みます。返信は thread で確認します",
    "evidence": "投稿の内容と根拠を確認します",
    "thread": "指定した元投稿への返信を確認します",
    "attachments": "投稿に付いた添付の記録を確認します",
    "candidates": "確認の候補になった投稿を探します",
    "receipt": "申請した操作の受領記録を照合します",
    "notification_receipt": "通知で行った操作の受領記録を照合します",
    "requests": "依頼の一覧・詳細を確認します。登録と変更には人の承認が必要です",
    "staff": "ルームの職員と所属先を確認します",
    "qc": "解析結果の確認候補を調べます",
    "semantic": "投稿の意味解析の結果を読みます",
    "comparison": "同じ投稿の要約を比較します",
    "loops": "依頼と対応の記録をたどります",
    "operations": "患者ごとの処理状況を確認します",
    "control": "人が承認した運用操作を申請します。受理と反映は別に確認します",
    "stats": "集計の一覧を見るか、期間を指定して集計します",
    "signals": "確認が必要なシグナルの候補を調べます",
    "read_model": "連携用の集計または詳細をJSONで取得します",
    "project_metadata": "ルームに保存された情報を種類別に確認します",
    "cross_lists": "自分宛てやブックマークの一覧を確認します",
    "response_observations": "返信に関する取得済みの記録を確認します",
    "patient_context": "患者の背景、引き継ぎ、変化や原資料を確認します",
    "local_measurements": "この端末で患者の測定記録を確認します",
}
_APPROVAL = ("対象・内容・理由を人が確認し、明示的に承認した場合のみ指定します。"
             "操作に応じたJSONを標準入力で渡します。申請後は受領記録で結果を確認してください")


def _recovery_queries(subs):
    for command, title in (
        ("card_part_plan", "通知の復旧可否を確認します。送信や承認はしません"),
        ("card_part_tracking_plan", "長さ制限で拒否された過去の通知を確認します"),
        ("attachment_identity_plan", "保留中の添付が同じ資料か確認します。承認は行いません"),
        ("card_part_check", "通知の送信記録を読み取り専用で確認します"),
    ):
        plan = subs.add_parser(command, help=title, description=title)
        plan.add_argument("--delivery-id", required=True, help="確認する配信のID")
        plan.add_argument("--part-id", required=True, help="配信内の対象部分のID")
        if command == "card_part_plan":
            plan.add_argument("--include-related", action="store_true",
                              help="同じSlack更新で送信結果が未確定の添付も確認します")
        elif command == "card_part_check":
            plan.add_argument("--data-dir", type=Path, required=True,
                              help="稼働中の通知の送信記録があるデータフォルダ。自動では選びません")
    worklist = subs.add_parser("recovery_parts", help="復旧の確認が必要な通知を一覧で読みます",
                               description="復旧の確認が必要な通知を指定の位置から表示します。")
    worklist.add_argument("--offset", type=int, default=0, help="先頭から読み飛ばす件数（既定は0件）")
    worklist.add_argument("--limit", type=int, default=20, help="表示件数の上限（既定は20件）")


def build_parser(description):
    parser = _Parser(prog="mcs_view.py", description=description,
                     epilog="操作名に --help を付けると、対象や期間の指定方法を確認できます。\n"
                            "例  mcs_view.py patient_context --help")
    parser.add_argument("--snapshot", type=Path, help="閲覧するデータの写し（既定は data/snapshots/ledger-snapshot.db）",
                        default=Path(HOME) / "data/snapshots/ledger-snapshot.db")
    parser.add_argument("--cmd-dir", type=Path, default=Path(HOME) / "data/cmd",
                        help="承認済みの操作の受付先（既定は data/cmd）")
    subs = parser.add_subparsers(dest="kind", required=True, metavar="操作名")
    for kind, title in _VIEWS.items():
        sub = subs.add_parser(kind, help=title, description=title)
        if kind in ("control", "requests"):
            actions = sub.add_subparsers(dest="action", required=True, metavar="操作名")
            options = _CONTROLS if kind == "control" else _REQUESTS
            parsers = {name: actions.add_parser(name, help=text, description=text)
                       for name, text in options.items()}
            if kind == "requests":
                parsers["list"].add_argument("--status", choices=requests.STATUSES, help="依頼の状態で絞り込みます")
                parsers["show"].add_argument("--request-id", type=int, required=True, help="依頼のID")
            for name, write in parsers.items():
                if name not in ("list", "show"):
                    explanation = _APPROVAL + ("。登録と変更には reason が必要です" if kind == "requests" else "")
                    write.add_argument("--confirm-human", action="store_true", required=True, help=explanation)
        else:
            parsers = {None: sub}
        for name, child in parsers.items():
            if kind == "stats":
                break  # stats carries its own arg set below
            # card_resolve derives its project set from the stored
            # render/coverage — a --project input would be meaningless
            # and wrong; notification_receipt keys on command_id only
            projectless = (kind in ("status", "signals", "cross_lists", "response_observations",
                                    "notification_receipt", "read_model")
                           or (kind == "control" and name in ("card_resolve", "card_part_resolve",
                                                             "card_part_tracking_ack", "attachment_identity_confirm")))
            child.add_argument("--project", type=int,
                               required=not projectless, help="対象のMCSプロジェクトID")
            if kind == "read_model":
                child.add_argument("--scope", default="aggregate",
                                   choices=("aggregate", "detail"), help="集計（既定）または詳細")
                # machine output defaults to COMPLETE records — an
                # explicit --limit bounds honestly via 'truncated'
                child.add_argument("--limit", type=int, default=None, help="出力件数の上限。省略すると全件")
            elif kind not in ("evidence", "receipt", "notification_receipt", "project_metadata", "cross_lists",
                            "control", "patient_context", "local_measurements") and (kind != "requests" or name == "list"):
                child.add_argument("--limit", type=int, default=50, help="表示件数の上限（既定は50件）")
                if kind != "signals":
                    child.add_argument("--cursor", help="続きの表示に使う位置情報")
        if kind == "search":
            sub.add_argument("--query", required=True, help="投稿本文・投稿者名の検索語。複数の語は空白で区切ります")
        if kind == "patient_context":
            views = (
                "background", "changes", "replies", "previsit", "timeline", "care_events", "observations",
                "discrepancies",
                "handoff", "search", "transition_course", "participants", "status")
            sub.add_argument("--view", required=True, choices=views, metavar="種類",
                             help="原資料検索は search。選べる種類は " + "、".join(views))
            sub.add_argument("--since", type=int, help="changes の開始時刻。UNIX秒で指定し、その時刻を含みます（既定は7日前）")
            sub.add_argument("--query", help="search の検索語。複数の語は空白で区切ります")
            sub.add_argument("--cursor", help="search の続きは前回の next_cursor をJSONで指定します")
            from patient_context_view import ROLE_ORDER
            sub.add_argument("--role", choices=tuple(sorted(ROLE_ORDER)),
                             help="status は職種に関連する項目に絞り、background は順番だけを変更します。閲覧権限は変わりません")
        if kind == "response_observations":
            sub.add_argument("--publication", action="store_true", help="取得済みの記録をこの端末に表示します")
            sub.add_argument("--max-age-s", type=float, help="経過時間の上限（秒）")
        if kind == "local_measurements":
            sub.add_argument("--cursor", help="前回の続きの位置情報")
        if kind in ("project_metadata", "cross_lists"):
            from project_metadata_contract import DATASETS
            sub.add_argument("--dataset", required=True, choices=(
                DATASETS if kind == "project_metadata" else ("mentioned", "bookmarked")))
            sub.add_argument("--publication", action="store_true",
                             help="取得済みの記録をこの端末に表示します。新たに取得しません")
            if kind == "project_metadata":
                sub.add_argument("--item-id", type=int, help="項目のIDで絞り込みます")
                sub.add_argument("--include-chat", action="store_true",
                                 help="未確認の投稿由来の候補を分けて表示します")
            else:
                sub.add_argument("--unread-only", action="store_true", help="未読の記録だけを表示します")
        if kind == "stats":
            group = sub.add_mutually_exclusive_group(required=True)
            group.add_argument("--stat", help="集計名を指定します")
            group.add_argument("--preset", help="登録済みの集計の組み合わせを指定します")
            group.add_argument("--list", action="store_true", help="選べる集計を表示します")
            # dates: YYYY-MM-DD = JST midnight of that day; the scope is
            # half-open [since, until) — pass the next day for a whole day;
            # datetimes must carry an explicit offset (A-6)
            sub.add_argument("--since", help="集計の開始。日付は日本時間の0時、日時は時差も指定します")
            sub.add_argument("--until", help="集計の終了。この時刻は含みません。1日分は翌日の日付を指定します")
            sub.add_argument("--as-of", dest="as_of", help="集計の基準日時")
            sub.add_argument("--project", type=int, help="対象のMCSプロジェクトID")
            sub.add_argument("--limit", type=int, default=20, help="表示件数の上限（既定は20件）")
        if kind in ("search", "timeline", "thread", "candidates"):
            sub.add_argument("--since", type=int, help="開始時刻（UNIX秒）を含みます。投稿時刻が不明なものは除きます")
            sub.add_argument("--until", type=int, help="終了時刻（UNIX秒）を含みます")
        if kind in ("evidence", "thread", "attachments", "semantic", "comparison"):
            sub.add_argument("--message-id", type=int, required=True, help="確認する投稿のID")
        if kind == "qc":
            sub.add_argument("--message-id", type=int, help="投稿のIDで絞り込みます")
            sub.add_argument("--needs-confirmation", action="store_true",
                             help="確認候補だけを表示します")
        if kind in ("receipt", "notification_receipt"):
            sub.add_argument("--command-id", required=True, help="申請時のコマンドID")
            sub.add_argument("--payload-hash", required=kind == "receipt", help="申請した内容を照合するハッシュ値")
    _recovery_queries(subs)
    title = "患者1人の解析保留を解く前に、対象の件数と種類を確認します。変更はしません"
    plan = subs.add_parser("patient_context_recheck_plan", help=title, description=title)
    plan.add_argument("--project", type=int, required=True, help="対象のMCSプロジェクトID")
    return parser
