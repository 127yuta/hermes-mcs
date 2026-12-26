"""まちそいからの更新の承認（今すぐ・翌朝）と取消し: 実行できる時間帯と、承認が今どの状態かを決める。

``ops.update_apply`` ではなく別の命令にする。旧版は知らない項目を無視するため、同じ命令に時刻を足すと、
ロールバックした後の旧版が時刻の来ていない予約をすぐに実行する。知らない命令なら旧版は何もしない。
``ops.update_undo``（直前の更新を戻す）も同じ理由で ``ops.update_rollback`` と分ける。残った承認を旧版が実行すると、2つ前の版まで戻るため。"""
from __future__ import annotations

from contextlib import closing, contextmanager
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
UNDO = "ops.update_undo"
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
    """The fixed reason one of these commands (or its receipt) is unusable, or None.

    An undo has a schedule's fields: ``base_sha`` is the version to leave, ``target_sha`` the one to return to
    and ``tag`` names the update being undone. ``homecare_loss`` (undo only) agrees to give up what was entered
    into the home-care records since the update."""
    if req.get("cmd") == CANCEL:
        return None if valid_uuid(req.get("reservation_id")) else "bad_reservation_id"
    if not update_policy.release_tag(req.get("tag")):
        return "bad_tag"
    if not all(isinstance(req.get(key), str) and _SHA.fullmatch(req[key]) for key in ("target_sha", "base_sha")):
        return "bad_sha"
    if "homecare_loss" in req and (req["homecare_loss"] is not True or req["cmd"] != UNDO):
        return "bad_homecare_loss"
    begin, end = req.get("not_before"), req.get("not_after")
    if type(begin) is not int or type(end) is not int or not 0 < begin < 1e11:
        return "bad_window"
    # Both starts have one exact shape, so a command can never carry a window nobody was shown.
    if req.get("start") == NOW:
        usable = end - begin == NOW_WINDOW_S
    elif req.get("start") == MORNING and req.get("cmd") == SCHEDULE:
        usable = window(MORNING, begin - 1) == (begin, end)
    else:
        return "bad_start"
    return None if usable else "bad_window"


def _too_far(req, at) -> bool:
    """Whether the window starts later than an approval taken in at ``at`` can ask for: an hour from
    now or the next morning. A later one would outlive ``LOOKBACK_S`` and could not be seen or cancelled."""
    return req["not_before"] > window(req["start"], at)[0]


def receipt_error(receipt, at) -> str | None:
    """``error`` of a committed receipt, whose window must also fit the time it was taken in."""
    refused = error(receipt)
    if refused or receipt["cmd"] == CANCEL:
        return refused
    return "bad_window" if type(at) not in (int, float) or _too_far(receipt, at) else None


def launches_updater(receipt) -> bool:
    """Whether a committed receipt starts the updater at once; a morning start waits for the daily check."""
    return receipt.get("cmd") in ("ops.update_apply", "ops.update_rollback", "ops.restore_approve", CANCEL) \
        or receipt.get("cmd") in (SCHEDULE, UNDO) and receipt.get("start") == NOW


@contextmanager
def _receipt_snapshot(path, *, timeout):
    """Keep the newest receipts and the rest of the window on one read-only snapshot."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)) as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        yield db


def _recent_rows(db, cutoff):
    """Read in commit order even if the clock went backwards or a legacy cancellation has no time."""
    before = None
    # A recent approval can answer the query without gathering the whole window.
    # Without a caller-owned snapshot, keep the single-statement read instead.
    if db.in_transaction:
        for before, cid, raw, at in db.execute("""
            SELECT rowid, command_id, receipt_json, processed_at FROM command_receipts
            WHERE rowid > (SELECT max(rowid) - 16 FROM command_receipts)
              AND outcome='applied' AND (processed_at >= ? OR processed_at IS NULL)
            ORDER BY rowid DESC
        """, (cutoff,)):
            yield cid, raw, at
    # Select older candidates by time (idx_receipts_processed), excluding only
    # the part already read. No limit on the number of approvals or cancellations.
    yield from db.execute("""
        SELECT command_id, receipt_json, processed_at FROM command_receipts
        WHERE outcome='applied' AND (? IS NULL OR rowid < ?) AND rowid IN (
            SELECT rowid FROM command_receipts WHERE processed_at >= ?
            UNION ALL
            SELECT rowid FROM command_receipts WHERE processed_at IS NULL
        )
        ORDER BY rowid DESC
    """, (before, before, cutoff))


def _recent(db, now, lookback=LOOKBACK_S):
    """(command_id, receipt, committed_at) of care-board receipts taken in within ``lookback`` seconds, newest first."""
    for cid, raw, at in _recent_rows(db, now - lookback):
        if not isinstance(raw, str) or (SCHEDULE not in raw and CANCEL not in raw and UNDO not in raw):
            continue
        receipt = read_scheduled_receipt(raw, cid)
        if receipt is not None and receipt.get("cmd") in (SCHEDULE, CANCEL, UNDO) and receipt_error(receipt, at) is None:
            yield cid, receipt, at


def _status(cid, receipt, at, cancelled, state, now) -> tuple[str, str | None]:
    applying, done = state.get("applying") or {}, (state.get("executed") or {}).get(cid)
    if applying.get("command_id") == cid:
        return "running", None
    if isinstance(done, dict):
        return str(done.get("result")), done.get("detail")
    if cid in cancelled:
        return "cancelled", None
    if receipt["cmd"] == SCHEDULE and returned_since(state, at):
        return "vetoed", None
    if now > receipt["not_after"]:
        return "expired", None
    return ("waiting" if now < receipt["not_before"] else "starting"), None


def latest(db, state, *, now=None, lookback=LOOKBACK_S) -> dict | None:
    """The newest update or undo approved from the care board, with its ``status`` against the update journal.

    ``UNFINISHED`` statuses still hold the place; the others are the journal's result, or
    ``cancelled``/``expired`` before the updater recorded it."""
    now = time.time() if now is None else now
    cancelled = set()
    for cid, receipt, at in _recent(db, now, lookback):
        if receipt["cmd"] == CANCEL:
            cancelled.add(receipt["reservation_id"])
            continue
        status, detail = _status(cid, receipt, at, cancelled, state, now)
        return {"command_id": cid, "status": status, "detail": detail, "at": at,
                "undo": receipt["cmd"] == UNDO,
                **{key: receipt.get(key) for key in ("tag", "target_sha", "base_sha", "start", "not_before",
                                                     "not_after", "actor", "reason")}}
    return None


def read(path, state, *, now=None, lookback=LOOKBACK_S) -> dict | None:
    """``latest`` from the ledger file over a read-only connection. Raises sqlite3.Error when unreadable.

    Only telling how an approval ended needs a longer ``lookback``; nothing that old can still run."""
    with _receipt_snapshot(path, timeout=2) as db:
        return latest(db, state, now=now, lookback=lookback)


def returned_at(attempt):
    """When this version was last left by a rollback, or None. A later failed try keeps it as ``returned_at``."""
    if not isinstance(attempt, dict):
        return None
    return attempt.get("at") if attempt.get("result") == "rolled_back" else attempt.get("returned_at")


def went_back(state, tag) -> bool:
    """Whether a rollback has left this version, so offering it again needs a warning."""
    return returned_at((state.get("attempts") or {}).get(tag)) is not None


def _returns(state) -> list:
    """When each version was last left by a rollback, over every way to roll back."""
    return [returned_at(attempt) for attempt in (state.get("attempts") or {}).values()
            if isinstance(attempt, dict) and (attempt.get("result") == "rolled_back" or "returned_at" in attempt)]


def returned_since(state, approved_at) -> bool:
    """Whether a rollback finished after this update was approved. It ends the approval, whoever rolled back and
    from where: the installed version is again the one approved from, so nothing else would stop it."""
    return type(approved_at) in (int, float) and any(
        type(when) in (int, float) and when >= approved_at for when in _returns(state))


def undone_from(state) -> tuple | None:
    """(installed, previous) commits when the last thing the updater finished is an update, so it can be
    undone once. After any rollback there is nothing here: a second one would reach the version before."""
    applied = state.get("applied") or []
    last = applied[-1] if applied and isinstance(applied[-1], dict) else {}
    at = last.get("at")
    if type(at) not in (int, float) or not last.get("sha") or not last.get("prev_sha"):
        return None
    if any(type(when) not in (int, float) or when >= at for when in _returns(state)):
        return None
    return last["sha"], last["prev_sha"]


def refusal(db, req, state, *, now=None) -> str | None:
    """Why this command cannot be accepted now, or None. Runs in the receipt transaction."""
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
    if req["cmd"] == UNDO and undone_from(state) != (req["base_sha"], req["target_sha"]):
        return "undo_not_available"
    if _too_far(req, now):
        return "bad_window"
    return "reservation_window_passed" if now > req["not_after"] else None


def cancelled(path, command_id, *, now=None) -> bool:
    """Whether a committed cancel names this approval. Raises sqlite3.Error when the ledger is unreadable."""
    now = time.time() if now is None else now
    with _receipt_snapshot(path, timeout=30) as db:
        return any(receipt["cmd"] == CANCEL and receipt["reservation_id"] == command_id
                   for _cid, receipt, _at in _recent(db, now))


def approved(path, command_id) -> dict:
    """The receipt an expired approval came from, however old it is. Raises sqlite3.Error when the ledger is unreadable."""
    with _receipt_snapshot(path, timeout=30) as db:
        row = db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?", (command_id,)).fetchone()
    return (read_scheduled_receipt(row[0], command_id) if row else None) or {}


__all__ = ["CANCEL", "MORNING", "NOW", "SCHEDULE", "UNDO", "UNFINISHED", "approved", "cancelled", "error", "latest",
           "launches_updater", "read", "receipt_error", "refusal", "returned_at", "returned_since", "undone_from", "went_back", "window"]
