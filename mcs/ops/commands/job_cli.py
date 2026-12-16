"""失敗ジョブの理由と対策を確認し、人の確認後に再試行を予約します。"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import uuid

from cli_args import JapaneseArgumentParser, print_guidance, terminal_text
import cloud_cli
import job_diagnostics
import locked_command
import mcs_requests
import mcs_util


def _config():
    from mcs_config import validate_config
    cfg = mcs_util.load_config_checked()
    if cfg is None or validate_config(cfg)[0]:
        raise ValueError("config_invalid")
    return cfg


def _operator(text):
    # Keep JSON on stdout and unattended output unchanged.
    if sys.stderr.isatty() and sys.stdout.isatty():
        print(terminal_text(text), file=sys.stderr, flush=True)


def _show_failed(db, cfg, args):
    if args.job_id is None:
        report = job_diagnostics.list_failed(db, cfg, args.limit)
        if report["jobs"]:
            hint = "ジョブごとの確認には mcs jobs failed --job-id JOB_ID を使い、JOB_ID を一覧の job_id に置き換えてください。"
            if report["truncated"]:
                hint = "一覧は一部です。--limit で表示できるのは最大100件です。\n" + hint
        else:
            hint = "失敗状態のジョブはありません。"
    else:
        job, exhausted = job_diagnostics.diagnose_retry(db, cfg, args.job_id)
        report = {"jobs": [job], "truncated": False}
        if job["blockers"]:
            hint = "この状態では再試行できません。blockers にある条件を確認してください。"
        elif exhausted:
            hint = "試行上限に達しています。対策後に再試行を承認する場合は --additional-attempts で追加する回数（1〜3）を指定してください。"
        else:
            hint = "試行上限には達していません。再試行の際は --additional-attempts を省いてください。"
    for job in report["jobs"]:
        job.pop("project_id", None)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    _operator(hint)


_INPUT_ERRORS = {
    "bad_job_id": "--job-id に一覧の job_id を指定してください。1以上の整数です。",
    "bad_payload_hash": "--expected-payload-hash に同じジョブの expected_payload_hash をそのまま指定してください。",
    "bad_diagnosis_hash": "--diagnosis-hash に同じジョブの diagnosis_hash をそのまま指定してください。",
    "bad_actor": "--actor は空欄にせず120文字以内で指定してください。",
    "bad_command_id": "--command-id には小文字のUUIDを指定してください。結果の照合には初回と同じIDを使います。",
    "bad_min_age_days": "--min-age-days には1〜3650の日数を指定してください。",
    "bad_reason": "--reason に、患者情報・本文・秘密を含まない理由を1〜2000文字で指定してください。",
}
_READ_ERRORS = {
    "config_invalid": "設定を確認できません。mcs setup check で設定を確認してください。",
    "job_limit_invalid": "mcs jobs failed の --limit は1〜100件です。",
    "retirable_limit_invalid": "mcs jobs retirable の --limit は1〜200件です。",
    "bad_min_age_days": _INPUT_ERRORS["bad_min_age_days"],
    "job_id_invalid": _INPUT_ERRORS["bad_job_id"],
    "job_not_found": "指定したジョブの記録が見つかりません。一覧の job_id を確認してください。",
    "ledger_unavailable": "ジョブの保存先を開けません。導入先と台帳の状態を確認してください。",
    "update_in_progress": "更新中か、起動後にプログラムが変わりました。更新の完了を確認してください。",
    "restore_in_progress": "復元に伴い保存が止まっています。復元の状態を確認してください。",
}


def _save(req):
    command_id = req["command_id"]
    _operator(f"今回の操作ID（--command-id）\n{command_id}")
    try:
        # Reload under the writer lock: a changed scope must invalidate the diagnosis.
        receipt = locked_command.apply_locked(req, under_lock=lambda: {"cfg": _config()})
    except (ValueError, OSError, sqlite3.Error) as error:
        # These checks run before apply_command, even under the writer lock.
        if isinstance(error, ValueError) and str(error) in (
                "ledger_unavailable", "config_invalid", "update_in_progress", "restore_in_progress"):
            raise
        print_guidance("操作の結果を確認できません。新しいIDで繰り返さないでください。"
                       "同じ内容と同じIDで照合できます。記録がない場合は操作が実行されるため、続ける前に対象を確認してください。\n"
                       f"今回の操作ID（--command-id）\n{command_id}")
        return 1
    if receipt is None:
        print_guidance("ほかの保存処理が終わってから再実行してください。")
        return 3
    print(json.dumps({key: receipt.get(key) for key in ("command_id", "outcome", "error", "control")},
                     ensure_ascii=False), flush=True)
    if receipt["outcome"] == "applied":
        _operator("再試行を予約した記録を確認しました。処理結果は別途確認してください。"
                  if req["cmd"] == "ops.retry" else "このジョブの退役記録を確認しました。")
        return 0
    if receipt.get("error") == "command_id_conflict":
        _operator("この操作IDには別の内容が記録されています。初回と同じ引数か確認してください。")
    elif req["cmd"] == "ops.retry":
        _operator(f"再試行の予約は拒否されました。現在の状態を確認してください。\n  mcs jobs failed --job-id {req['job_id']}")
    else:
        _operator("退役は拒否されました。mcs jobs retirable で対象と日数を確認してください。")
    return 1


def _write_options(command):
    command.add_argument("--job-id", type=int, required=True, help="対象の job_id")
    command.add_argument("--expected-payload-hash", required=True, help="同じ行の expected_payload_hash")
    command.add_argument("--confirm-human", action="store_true", help="必須。対象と理由の確認後に指定")
    command.add_argument("--reason", help="必須。確認した理由と対策（患者情報・本文・秘密は含めない）")
    command.add_argument("--command-id", help="操作ID（小文字のUUID）。照合時は内容もIDも同じにする")
    command.add_argument("--actor", default="local-operator", help="操作者の識別名（既定 local-operator）")


def _parser():
    parser = JapaneseArgumentParser(
        prog="mcs jobs", description="失敗したジョブを調べて再試行を予約するか、古い未実行の解析ジョブを退役させます。",
        epilog="まず mcs jobs failed または mcs jobs retirable で対象を確認してください。")
    commands = parser.add_subparsers(dest="action", required=True)
    failed = commands.add_parser("failed", help="失敗理由と対策を表示（変更しない）",
                                 description="失敗の記録を調べます。理由を確認できない場合は unknown と表示します。")
    failed.add_argument("--job-id", type=int, help="このジョブの現在の状態だけを調べる")
    failed.add_argument("--limit", type=int, default=50, help="一覧に表示する件数（1〜100、既定50）")
    retry = commands.add_parser("retry", help="対策を確認したジョブの再試行を予約",
                                description="mcs jobs failed で対象を調べ、原因を確認し対策を済ませたうえで予約します。")
    _write_options(retry)
    retry.add_argument("--diagnosis-hash", required=True, help="同じ行の diagnosis_hash")
    retry.add_argument("--remediation", required=True, help="同じ行の remediation_code",
                       choices=("permission", "scope", "source", "budget", "quality", "model", "jev", "investigate"))
    retry.add_argument("--additional-attempts", type=int, choices=(1, 2, 3), help="試行上限に達した場合だけ追加する回数")
    retirable = commands.add_parser("retirable", help="退役候補の古い未実行ジョブを表示（変更しない）")
    retirable.add_argument("--min-age-days", type=int, default=30, help="作成からの最低日数（1〜3650、既定30）")
    retirable.add_argument("--limit", type=int, default=50, help="一覧に表示する件数（1〜200、既定50）")
    retire = commands.add_parser("retire", help="古い未実行の解析ジョブを退役させる",
                                 description="mcs jobs retirable で確認したジョブを実行対象から外し、退役の記録を残します。")
    _write_options(retire)
    retire.add_argument("--min-age-days", type=int, default=30, help="候補の確認時と同じ最低日数（1〜3650、既定30）")
    return parser


def main(argv=None):
    """失敗理由の確認と、診断状態を照合する再試行を行います。"""
    args = _parser().parse_args(argv)
    try:
        if args.action in ("retry", "retire"):
            # Reject unconfirmed or malformed input before opening even a reader.
            req = {"version": 1, "cmd": "ops.retry" if args.action == "retry" else "ops.semantic_retire",
                   "command_id": args.command_id if args.command_id is not None else str(uuid.uuid4()),
                   "actor": args.actor, "human_confirmed": args.confirm_human, "project_id": 1,
                   "job_id": args.job_id, "expected_payload_hash": args.expected_payload_hash,
                   "reason": args.reason}
            if args.action == "retry":
                req.update(diagnosis_hash=args.diagnosis_hash, remediation=args.remediation)
                if args.additional_attempts is not None:
                    req["additional_attempts"] = args.additional_attempts
            else:
                req["min_age_days"] = args.min_age_days
            error = mcs_requests.validate(req)
            if error:
                print_guidance(_INPUT_ERRORS.get(error, "対象と理由を人が確認し、--confirm-human と --reason を指定してください。"))
                return 1
        cfg = _config()
        with cloud_cli._reader() as (db, _deadline):
            if args.action == "failed":
                _show_failed(db, cfg, args)
                return 0
            if args.action == "retirable":
                if not 1 <= args.min_age_days <= 3650:
                    raise ValueError("bad_min_age_days")
                if not 1 <= args.limit <= 200:
                    raise ValueError("retirable_limit_invalid")
                cutoff = time.time() - args.min_age_days * 86400
                from semantic_policy import RETIRE_PROGRESS_KINDS as kinds
                marks = ",".join("?" for _ in kinds)
                query = (
                    "SELECT job_id,project_id,payload,created_at FROM main.fetch_jobs WHERE kind='semantic' "
                    "AND state='pending' AND attempts=0 AND created_at=updated_at AND created_at<=? "
                    "AND json_valid(main.fetch_jobs.payload) "
                    f"AND NOT EXISTS (SELECT 1 FROM json_each(main.fetch_jobs.payload,'$.targets') target "
                    f"JOIN main.artifacts artifact ON artifact.project_id=main.fetch_jobs.project_id "
                    f"AND artifact.message_id=target.value WHERE artifact.kind IN ({marks})) "
                    "ORDER BY created_at,job_id LIMIT ? OFFSET ?")
                jobs = []
                offset = 0
                chunk = max(100, args.limit + 1)
                while len(jobs) <= args.limit:
                    rows = db.execute(query, (cutoff, *kinds, chunk, offset)).fetchall()
                    if not rows:
                        break
                    offset += len(rows)
                    for row in rows:
                        try:
                            payload = mcs_util.strict_json(row["payload"])
                            if not isinstance(payload, dict):
                                raise ValueError
                            digest = mcs_util.payload_hash(payload)
                        except (TypeError, ValueError, RecursionError, OverflowError):
                            continue
                        targets = payload.get("targets")
                        if not isinstance(targets, list) or not targets or any(type(mid) is not int or mid <= 0 for mid in targets):
                            continue
                        jobs.append({"job_id": row["job_id"], "expected_payload_hash": digest,
                                     "age_days": int((time.time() - row["created_at"]) // 86400)})
                    if len(rows) < chunk:
                        break
                truncated = len(jobs) > args.limit
                print(json.dumps({"jobs": jobs[:args.limit], "truncated": truncated,
                                  "min_age_days": args.min_age_days}, ensure_ascii=False, indent=2))
                return 0
            row = db.execute("SELECT project_id FROM main.fetch_jobs WHERE job_id=?", (args.job_id,)).fetchone()
            if row is None:
                raise ValueError("job_not_found")
            req["project_id"] = row[0]
        if mcs_requests.validate(req):
            raise ValueError("job_invalid")
        return _save(req)
    except (OSError, ValueError, sqlite3.Error) as error:
        print_guidance(_READ_ERRORS.get(str(error), "ジョブの状態を確認できません。設定と保存記録を確認してください。"))
        return 1
