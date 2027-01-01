"""外部AI送信の施設確認と、患者情報への閲覧・操作記録の確認・改ざん検査を行います。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _mcs_path  # noqa: E402, F401
import access_log  # noqa: E402
import access_replication  # noqa: E402
from cli_args import JapaneseArgumentParser  # noqa: E402
import external_transfer  # noqa: E402
import log_review  # noqa: E402
from log_review import verify_outputs  # noqa: E402
from site_time import JST  # noqa: E402
import mcs_util  # noqa: E402
from mcs_util import safe_error_code  # noqa: E402

OFF_HOURS = (20, 7)  # JST 20:00-06:59 is reviewed as outside usual hours


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _patients_of(entry) -> set:
    ids = {pid for pid in entry.get("patients") or () if type(pid) is int}
    if type(entry.get("project_id")) is int:
        ids.add(entry["project_id"])
    return ids



def _replica_config_path(data_dir):
    return os.path.join(data_dir, "access-replica.json")


def _configured_replica_dir(data_dir):
    """The external medium chosen on the first replicate, or None before/without one."""
    try:
        with open(_replica_config_path(data_dir), encoding="utf-8") as handle:
            value = json.load(handle).get("dir")
    except (FileNotFoundError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


def _remember_replica_dir(data_dir, replica_dir):
    tmp = _replica_config_path(data_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"dir": os.fspath(replica_dir)}, handle)
    os.replace(tmp, _replica_config_path(data_dir))


_NEWER = "external_transfer_newer_unpublished"


def _ledger_view(command_id):
    """(the applied receipt of ``command_id`` or None, the newest applied acknowledgement still waiting for the record)."""
    import cloud_cli
    with cloud_cli._reader() as (db, _deadline):
        row = None if command_id is None else db.execute(
            "SELECT outcome,receipt_json FROM command_receipts WHERE command_id=?", (command_id,)).fetchone()
        waiting = external_transfer.unpublished(db)
    return (json.loads(row["receipt_json"]) if row is not None and row["outcome"] == "applied" else None,
            waiting)


def _replay_hint(waiting: dict) -> dict:
    """What the operator repeats with --command-id to finish the waiting review."""
    return {"replay_command_id": waiting["command_id"], "replay_by": waiting["actor"],
            "replay_reason": waiting["reason"], "replay_services": waiting["services"]}


def transfer_status() -> dict:
    """The review state plus whether its record is backed by the newest applied command receipt."""
    state = external_transfer.status()
    if state["state"] not in ("pending", "acknowledged"):
        return state
    command_id = (state.get("acknowledged") or {}).get("command_id")
    receipted = isinstance(command_id, str)
    try:
        stored, waiting = _ledger_view(command_id if receipted else None)
    except (OSError, ValueError, sqlite3.Error):
        # nothing is sent while pending, and a fresh install has no ledger yet
        return state if state["state"] == "pending" else {**state, "receipt": "unverified"}
    if waiting is not None:
        return {**state, "receipt": _NEWER, **_replay_hint(waiting)}
    if state["state"] == "pending":
        return state
    if not receipted:
        # recorded by an earlier version that wrote the file without a receipt
        return {**state, "receipt": "unreceipted"}
    return {**state, "receipt": "receipt_file_mismatch" if stored is None
            else external_transfer.receipt_state(stored)}


def _apply_human(req, *, no_ledger=""):
    """(the receipt, 0), or (None, the exit code) after telling the operator why there is none."""
    import locked_command
    import mcs_requests
    error = mcs_requests.validate(req)
    if error:
        _print({"command_id": req["command_id"], "outcome": "rejected", "error": error})
        return None, 1
    try:
        receipt = locked_command.apply_locked(req)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as failure:
        if str(failure) == "ledger_unavailable":
            print("保存記録（data/ledger.db）がまだありません。セットアップと初回収集（run_check）を終えてから、"
                  "同じ確認を記録してください。" + no_ledger)
            return None, 1
        # The receipt may or may not have been kept: the same command id replays it safely.
        _print({"command_id": req["command_id"], "outcome": "unknown", "error": safe_error_code(failure)})
        return None, 1
    if receipt is None:
        _print({"command_id": req["command_id"], "outcome": "busy", "error": None})
        print("ほかの保存処理が終わってから、同じ --command-id で再実行してください。")
        return None, 3
    return receipt, 0


def record_review(args) -> int:
    """Record a review of both logs; it fails while either log does not match the last recorded review."""
    receipt, code = _apply_human({
        "version": 1, "cmd": log_review.CMD, "command_id": args.command_id or str(uuid.uuid4()),
        "actor": args.by.strip(), "human_confirmed": args.confirm_human is True, "project_id": None,
        "reason": args.reason.strip(), "days": args.days, "restart": sorted(set(args.restart)),
        **({} if args.homecare_db is None else {"homecare_db": str(args.homecare_db.absolute())})})
    if receipt is None:
        return code
    _print(log_review.shown(receipt))
    return 0 if receipt.get("outcome") == "applied" and receipt["ok"] else 1


def show_reviews(limit) -> int:
    import cloud_cli
    with cloud_cli._reader() as (db, _deadline):
        for entry in log_review.history(db, limit):
            _print(entry)
    return 0


def acknowledge(args) -> int:
    """Record the review through the receipted human command; replays print the stored outcome."""
    req = {"version": 1, "cmd": external_transfer.CMD,
           "command_id": args.command_id or str(uuid.uuid4()), "actor": args.by.strip(),
           "human_confirmed": args.confirm_human is True, "project_id": None,
           "reason": args.reason.strip(),
           # one canonical spelling, so a retry with the same command id replays instead of conflicting
           "services": sorted({name.strip() for name in args.services.split(",") if name.strip()})}
    receipt, code = _apply_human(req, no_ledger="確認待ちの間は外部AIへ自動送信しません。")
    if receipt is None:
        return code
    result = {key: receipt.get(key) for key in ("command_id", "outcome", "error", "actor", "reason",
                                                 "services", "acknowledged_at") if key in receipt}
    if receipt.get("outcome") != "applied":
        _print(result)
        return 1
    # A stored receipt is success only while the published record is the one it approved
    # and no later committed review is still waiting to reach the file.
    try:
        waiting = _ledger_view(None)[1]
    except (OSError, ValueError, sqlite3.Error):
        result["file_check"] = "unverified"
    else:
        if waiting is not None and waiting["command_id"] != receipt["command_id"]:
            result.update(file_check=_NEWER, **_replay_hint(waiting))
        else:
            result["file_check"] = external_transfer.receipt_state(receipt)
    _print(result)
    return 0 if result["file_check"] == "matched" else 1


def review(entries, *, max_patients: int) -> list[dict]:
    """Summarize each actor so a person can spot unusual access without reading every line."""
    actors = defaultdict(lambda: {"records": 0, "denied": 0, "off_hours": 0, "patients": set(),
                                   "widest": 0, "partial": False})
    for entry in entries:
        row = actors[(entry.get("via"), entry.get("actor"))]
        row["records"] += 1
        if entry.get("outcome") != "ok":
            row["denied"] += 1
        hour = datetime.fromtimestamp(entry.get("ts", 0), JST).hour
        if hour >= OFF_HOURS[0] or hour < OFF_HOURS[1]:
            row["off_hours"] += 1
        ids = _patients_of(entry)
        more = entry.get("patients_more") or 0
        row["patients"].update(ids)
        # IDs past the per-record limit are only counted, so they cannot be deduplicated across
        # records: the widest single access is a lower bound, never a sum of overflows.
        # project_id may itself be among the omitted IDs, so do not add it twice.
        listed = {pid for pid in entry.get("patients") or () if type(pid) is int}
        row["widest"] = max(row["widest"], len(listed) + more)
        row["partial"] = row["partial"] or more > 0
    result = []
    for (via, actor), row in sorted(actors.items(), key=lambda item: str(item[0])):
        patients = max(len(row["patients"]), row["widest"])
        flags = [name for name, hit in (
            ("many_patients", patients > max_patients),
            ("denied", row["denied"] > 0),
            ("off_hours", row["off_hours"] > 0)) if hit]
        result.append({"via": via, "actor": actor, "records": row["records"],
                       "patients": patients, "patients_at_least": row["partial"],
                       "denied": row["denied"], "off_hours": row["off_hours"], "flags": flags})
    return result


def _checkpoint(value):
    if not value:
        return None
    records, _, head = value.partition(":")
    if not records.isdigit() or len(head) != 64 or set(head) - set("0123456789abcdef"):
        raise ValueError("checkpoint_invalid")
    return int(records), head


def main(argv=None) -> int:
    parser = JapaneseArgumentParser(prog="mcs_compliance.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="外部AI送信の確認状態と記録の改ざん検査結果を表示する")
    ack = sub.add_parser("acknowledge", help="施設として外部AIへの送信を確認したことを記録する")
    ack.add_argument("--by", required=True, help="確認した責任者の氏名・役職（120文字まで）")
    ack.add_argument("--reason", required=True, help="確認の根拠（契約・同意・規程の版など、500文字まで）")
    ack.add_argument("--services", required=True,
                     help="送信を認めるサービス（カンマ区切り）: " + ",".join(external_transfer.SERVICES))
    ack.add_argument("--confirm-human", action="store_true", required=True)
    ack.add_argument("--command-id", help="同じ確認を再実行するときは、前回表示された command_id（UUID）を指定")
    log = sub.add_parser("access-log", help="閲覧・操作記録を表示・検査する")
    log.add_argument("action", choices=("show", "verify", "review", "replicate", "reconcile"))
    log.add_argument("--days", type=int, default=30, help="対象期間（日、既定30）")
    log.add_argument("--project", type=int, help="show: 患者（project）IDで絞る")
    log.add_argument("--checkpoint", help="verify: 前回の点検記録に書いた 件数:head（末尾の削除・改変の検出）")
    log.add_argument("--replica-dir", type=Path,
                     help="replicate/reconcile: 複製先の外部媒体の場所（暗号化外部保存のマウント先）")
    outputs = sub.add_parser("output-log", help="在宅台帳の出力記録（印刷・CSV）の改ざんを検査する")
    outputs.add_argument("action", choices=("verify",))
    outputs.add_argument("--checkpoint", help="前回の点検記録に書いた 件数:head（末尾の削除・記録全体の消去の検出）")
    outputs.add_argument("--homecare-db", type=Path,
                         help="まちそいを --homecare-db で起動している場合の台帳の場所（省略時は data/homecare.db）")
    log.add_argument("--max-patients", type=int, default=20,
                     help="review: この人数を超えて閲覧した利用者に印を付ける")
    reviews = sub.add_parser("log-review", help="閲覧記録と出力記録を点検したことを記録する・表示する")
    actions = reviews.add_subparsers(dest="action", required=True)
    done = actions.add_parser("record", help="両方の記録を前回の点検と照合し、結果と確認者を残す")
    done.add_argument("--by", required=True, help="点検した責任者の氏名・役職（120文字まで）")
    done.add_argument("--reason", required=True,
                      help="点検の結果（印のある利用者の確認結果など、500文字まで）。患者の氏名や記録の内容は書かない")
    done.add_argument("--days", type=int, default=31, help=f"点検した期間（日、1〜{log_review.MAX_DAYS}、既定31）")
    done.add_argument("--restart", action="append", default=[], choices=log_review.LOGS,
                      help="台帳の復元など、照合できない理由が分かっている記録を今の値から数え直す（理由は --reason に書く）")
    done.add_argument("--homecare-db", type=Path,
                      help="まちそいを --homecare-db で起動している場合の台帳の場所（省略時は data/homecare.db）")
    done.add_argument("--confirm-human", action="store_true", required=True)
    done.add_argument("--command-id", help="同じ点検を再実行するときは、前回表示された command_id（UUID）を指定")
    past = actions.add_parser("show", help="これまでの点検の記録を新しい順に表示する")
    past.add_argument("--limit", type=int, default=12, help="表示する件数（既定12）")
    args = parser.parse_args(argv)
    data_dir = os.path.join(mcs_util.HOME, "data")
    try:
        if args.command == "status":
            replica = _configured_replica_dir(data_dir)
            _print({"external_transfer": transfer_status(),
                    "access_log": access_log.verify(data_dir),
                    "access_replication": access_replication.status(data_dir, replica) if replica
                    else {"replicating": False, "reason": "never_replicated", "last_replicated_at": None}})
            return 0
        if args.command == "acknowledge":
            return acknowledge(args)
        if args.command == "log-review":
            return record_review(args) if args.action == "record" else show_reviews(max(args.limit, 1))
        if args.command == "output-log":
            result = verify_outputs(mcs_util.HOME, checkpoint=_checkpoint(args.checkpoint),
                                    ledger=args.homecare_db)
            _print(result)
            return 0 if result["ok"] else 1
        if args.command == "access-log" and args.action == "replicate":
            replica = args.replica_dir or _configured_replica_dir(data_dir)
            if replica is None:
                _print({"ok": False, "error": "replica_dir_required"})
                return 1
            try:
                result = access_replication.replicate(data_dir, replica)
            except access_replication.ReplicationError as error:
                _print({"ok": False, "error": str(error)})
                return 1
            _remember_replica_dir(data_dir, replica)
            _print(result)
            return 0 if result["ok"] else 1
        if args.command == "access-log" and args.action == "reconcile":
            replica = args.replica_dir or _configured_replica_dir(data_dir)
            if replica is None:
                _print({"ok": False, "error": "replica_dir_required"})
                return 1
            result = access_replication.reconcile(data_dir, replica)
            _print({**result, "replication": access_replication.status(data_dir, replica)})
            return 0 if result["ok"] else 1
        if args.action == "verify":
            result = access_log.verify(data_dir, checkpoint=_checkpoint(args.checkpoint))
            _print(result)
            return 0 if result["ok"] else 1
        since = time.time() - max(args.days, 0) * 86400
        entries = access_log.read(data_dir, since=since)
        if args.action == "show":
            for entry in entries:
                if args.project is None or args.project in _patients_of(entry):
                    _print(entry)
            return 0
        for row in review(entries, max_patients=args.max_patients):
            _print(row)
        return 0
    except (ValueError, OSError, sqlite3.Error, access_log.AccessLogError) as error:
        code = str(error) if isinstance(error, access_log.AccessLogError) else safe_error_code(error)
        _print({"ok": False, "error": code})
        return 1


if __name__ == "__main__":
    sys.exit(main())
