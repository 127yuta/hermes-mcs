"""会議に欠席する人への照会と回答（#797）。

問いは会議に結び版を持つ。改訂すると版が上がり、古い版への回答は歴史に残るが新しい版を閉じない——
改訂された問いを旧回答で閉じないため。回答内容と計画の見直しは独立の記録。会議の日付が変わっても
問いはそのまま残り、回答済み・未回答の内訳は変わらない。同じ照会を二度送らず、会議の開催を
訪問実施に変換しない。"""
from __future__ import annotations

import time

import homecare_store
from homecare_fields import InvalidFields


def _meeting(db, meeting_id):
    row = db.execute("SELECT * FROM patient_meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _inquiry(db, inquiry_id):
    row = db.execute("SELECT * FROM meeting_inquiries WHERE inquiry_id=?", (inquiry_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def ask(db, meeting_id, values, *, actor):
    """欠席する人への問いを1つ結ぶ。target・期限は任意。"""
    _meeting(db, meeting_id)
    question = str((values or {}).get("question") or "").strip()
    if not question or len(question) > 500:
        raise InvalidFields(["question"])
    target = str((values or {}).get("target") or "")[:100]
    due_on = str((values or {}).get("due_on") or "")
    now = time.time()
    cursor = db.execute(
        "INSERT INTO meeting_inquiries(meeting_id, question, target, due_on, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?)", (meeting_id, question, target, due_on, now, now))
    inquiry_id = cursor.lastrowid
    db.execute(
        "INSERT INTO meeting_inquiry_events(inquiry_id, kind, inquiry_version, body, actor_staff_id, at)"
        " VALUES(?,?,?,?,?,?)", (inquiry_id, "asked", 1, question, actor, now))
    return {"inquiry_id": inquiry_id, "version": 1}


def revise(db, inquiry_id, values, *, expected_version, actor):
    """問いを改訂して版を上げる。古い版への回答は閉じない。"""
    row = _inquiry(db, inquiry_id)
    if int(expected_version) != row["version"]:
        raise homecare_store.Conflict("stale_version")
    question = str((values or {}).get("question") or "").strip()
    if not question or len(question) > 500:
        raise InvalidFields(["question"])
    version = row["version"] + 1
    now = time.time()
    db.execute("UPDATE meeting_inquiries SET question=?, version=?, updated_at=? WHERE inquiry_id=?",
               (question, version, now, inquiry_id))
    db.execute(
        "INSERT INTO meeting_inquiry_events(inquiry_id, kind, inquiry_version, body, actor_staff_id, at)"
        " VALUES(?,?,?,?,?,?)", (inquiry_id, "revised", version, question, actor, now))
    return {"inquiry_id": inquiry_id, "version": version}


def answer(db, inquiry_id, values, *, expected_version, actor):
    """今の版への回答を記録する。版が合わない回答は受け付けない（改訂との行き違いを残すため）。"""
    row = _inquiry(db, inquiry_id)
    if int(expected_version) != row["version"]:
        raise homecare_store.Conflict("stale_version")
    body = str((values or {}).get("answer") or "").strip()
    if not body or len(body) > 500:
        raise InvalidFields(["answer"])
    db.execute(
        "INSERT INTO meeting_inquiry_events(inquiry_id, kind, inquiry_version, body, actor_staff_id, at)"
        " VALUES(?,?,?,?,?,?)", (inquiry_id, "answered", row["version"], body, actor, time.time()))
    return {"inquiry_id": inquiry_id, "version": row["version"]}


def of_meeting(db, meeting_id):
    """会議の問いの一覧。未回答は「今の版に対応する版の回答がない」こと。

    改訂された問いに旧版の回答しかなければ未回答に戻る（旧回答で閉じない）。"""
    _meeting(db, meeting_id)
    items = []
    for row in db.execute(
            "SELECT * FROM meeting_inquiries WHERE meeting_id=? ORDER BY inquiry_id", (meeting_id,)):
        events = [dict(event) for event in db.execute(
            "SELECT * FROM meeting_inquiry_events WHERE inquiry_id=? ORDER BY at, event_id", (row["inquiry_id"],))]
        answers = [event for event in events
                   if event["kind"] == "answered" and event["inquiry_version"] == row["version"]]
        stale = [event for event in events
                 if event["kind"] == "answered" and event["inquiry_version"] != row["version"]]
        items.append({
            "inquiry_id": row["inquiry_id"], "question": row["question"], "target": row["target"],
            "due_on": row["due_on"], "version": row["version"],
            "answered": bool(answers),
            "answer": answers[-1]["body"] if answers else "",
            "answered_at": answers[-1]["at"] if answers else None,
            "stale_answers": [{"body": event["body"], "inquiry_version": event["inquiry_version"]}
                              for event in stale],
            "open": not answers,
        })
    open_items = [item for item in items if item["open"]]
    return {"meeting_id": meeting_id, "items": items, "open": open_items,
            "open_count": len(open_items), "answered_count": len(items) - len(open_items)}


def history(db, inquiry_id):
    _inquiry(db, inquiry_id)
    labels = {"asked": "照会", "revised": "改訂", "answered": "回答"}
    return [{"kind": row["kind"], "kind_label": labels[row["kind"]], "inquiry_version": row["inquiry_version"],
             "body": row["body"], "actor_staff_id": row["actor_staff_id"], "at": row["at"]}
            for row in db.execute(
                "SELECT * FROM meeting_inquiry_events WHERE inquiry_id=? ORDER BY at, event_id", (inquiry_id,))]
