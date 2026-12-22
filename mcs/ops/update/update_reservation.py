"""ケアボードからの更新の承認（今すぐ・翌朝）と取消し: 実行できる時間帯と、承認が今どの状態かを決める。

``ops.update_apply`` ではなく別の命令にする。旧版は知らない項目を無視するため、同じ命令に時刻を足すと、
ロールバックした後の旧版が時刻の来ていない予約をすぐに実行する。知らない命令なら旧版は何もしない。"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import time

import update_policy
from mcs_requests import read_scheduled_receipt
from mcs_util import valid_uuid

SCHEDULE = "ops.update_schedule"
CANCEL = "ops.update_cancel"
NOW, MORNING = "now", "morning"
NOW_WINDOW_S = 3600                 # "now" must have started within the hour, or it is not "now"
MORNING_HOURS = (5, 7)              # JST; the daily check at 05:10 starts it
LOOKBACK_S = 3 * 86400              # no window ends later than about a day after its approval
UNFINISHED = ("waiting", "starting", "running")
_JST = timezone(timedelta(hours=9))
_SHA = re.compile(r"[0-9a-f]{40}")


def window(start, now) -> tuple[int, int]:
    """(not_before, not_after) of an approval given at ``now``."""
    if start == NOW:
        return int(now), int(now) + NOW_WINDOW_S
    day = datetime.fromtimestamp(now, _JST).replace(hour=MORNING_HOURS[0], minute=0, second=0, microsecond=0)
    if day.timestamp() <= now:
        day += timedelta(days=1)
    return int(day.timestamp()), int(day.replace(hour=MORNING_HOURS[1]).timestamp())


def error(req) -> str | None:
    """The fixed reason a schedule or cancel command (or its receipt) is unusable, or None."""
    if req.get("cmd") == CANCEL:
        return None if valid_uuid(req.get("reservation_id")) else "bad_reservation_id"
    if not update_policy.release_tag(req.get("tag")):
        return "bad_tag"
    if not all(isinstance(req.get(key), str) and _SHA.fullmatch(req[key]) for key in ("target_sha", "base_sha")):
        return "bad_sha"
    begin, end = req.get("not_before"), req.get("not_after")
    if type(begin) is not int or type(end) is not int or not 0 < begin < 1e11:
        return "bad_window"
    # Both starts have one exact shape, so a command can never carry a window nobody was shown.
    if req.get("start") == NOW:
        usable = end - begin == NOW_WINDOW_S
    elif req.get("start") == MORNING:
        usable = window(MORNING, begin - 1) == (begin, end)
    else:
        return "bad_start"
    return None if usable else "bad_window"


def launches_updater(receipt) -> bool:
    """Whether a committed receipt starts the updater at once; a morning start waits for the daily check."""
    return receipt.get("cmd") in ("ops.update_apply", "ops.update_rollback", "ops.restore_approve", CANCEL) \
        or receipt.get("cmd") == SCHEDULE and receipt.get("start") == NOW


def _recent(db, now):
    """(command_id, receipt, committed_at) of recent schedule and cancel receipts, newest first."""
    for cid, raw, at in db.execute("SELECT command_id,receipt_json,processed_at FROM command_receipts"
                                   " WHERE outcome='applied' ORDER BY rowid DESC"):
        if type(at) in (int, float) and at < now - LOOKBACK_S:
            return
        if not isinstance(raw, str) or SCHEDULE not in raw and CANCEL not in raw:
            continue
        receipt = read_scheduled_receipt(raw, cid)
        if receipt is not None and receipt.get("cmd") in (SCHEDULE, CANCEL) and error(receipt) is None:
            yield cid, receipt, at


def _status(cid, receipt, cancelled, state, now) -> tuple[str, str | None]:
    applying, done = state.get("applying") or {}, (state.get("executed") or {}).get(cid)
    if applying.get("command_id") == cid:
        return "running", None
    if isinstance(done, dict):
        return str(done.get("result")), done.get("detail")
    if cid in cancelled:
        return "cancelled", None
    if now > receipt["not_after"]:
        return "expired", None
    return ("waiting" if now < receipt["not_before"] else "starting"), None


def latest(db, state, *, now=None) -> dict | None:
    """The newest approval given from the care board, with its ``status`` against the update journal.

    ``UNFINISHED`` statuses still hold the place; the others are the journal's result, or
    ``cancelled``/``expired`` before the updater recorded it."""
    now = time.time() if now is None else now
    cancelled = set()
    for cid, receipt, at in _recent(db, now):
        if receipt["cmd"] == CANCEL:
            cancelled.add(receipt["reservation_id"])
            continue
        status, detail = _status(cid, receipt, cancelled, state, now)
        return {"command_id": cid, "status": status, "detail": detail, "at": at,
                **{key: receipt.get(key) for key in ("tag", "target_sha", "base_sha", "start", "not_before",
                                                     "not_after", "actor", "reason")}}
    return None


def read(path, state, *, now=None) -> dict | None:
    """``latest`` from the ledger file over a read-only connection. Raises sqlite3.Error when unreadable."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        return latest(db, state, now=now)


def refusal(db, req, state, *, now=None) -> str | None:
    """Why this schedule or cancel command cannot be accepted now, or None. Runs in the receipt transaction."""
    now = time.time() if now is None else now
    if state.get("_corrupt"):
        return "update_state_unreadable"
    current = latest(db, state, now=now)
    held = current is not None and current["status"] in UNFINISHED
    if req["cmd"] == CANCEL:
        if not held or current["command_id"] != req["reservation_id"]:
            return "reservation_not_found"
        return "update_already_started" if current["status"] == "running" else None
    if state.get("applying") or state.get("stages"):
        return "update_in_progress"
    if held:
        return "update_already_reserved"
    return "reservation_window_passed" if now > req["not_after"] else None


def cancelled(path, command_id, *, now=None) -> bool:
    """Whether a committed cancel names this approval. Raises sqlite3.Error when the ledger is unreadable."""
    now = time.time() if now is None else now
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        return any(receipt["cmd"] == CANCEL and receipt["reservation_id"] == command_id
                   for _cid, receipt, _at in _recent(db, now))


def approved_tag(path, command_id) -> str | None:
    """The version an approval named, however old it is. Raises sqlite3.Error when the ledger is unreadable."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        row = db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?", (command_id,)).fetchone()
    receipt = read_scheduled_receipt(row[0], command_id) if row else None
    return receipt.get("tag") if receipt else None


__all__ = ["CANCEL", "MORNING", "NOW", "SCHEDULE", "UNFINISHED", "approved_tag", "cancelled", "error", "latest",
           "launches_updater", "read", "refusal", "window"]
