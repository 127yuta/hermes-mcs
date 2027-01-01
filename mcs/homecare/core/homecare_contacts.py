"""患者ごとの連絡の記録（#655）。

行は足すだけで、誤りは打ち消しの行で直す。同じ用件の連絡は ``thread_id`` でつなぎ、打ち消していない最後の行がその用件の
今の状態になる。不在・留守電・折り返し待ち・返事待ちの用件は、返事を記録するか、元のお知らせの条件が台帳の変更で
消えるまで残る。日がたっただけでは閉じない。お知らせが消えて終わった用件には、消した書込みの直後に終わりの行を足す。
同じ番号のお知らせが後で再び出ても、終わった用件は戻らず、そのお知らせに前の連絡として示す。お知らせが消えた後に人が
続きを記録した用件は、返事を記録するまで残る。取り下げた照会の用件も、同じ終わりの行で終わる。

連絡を記録しても、お知らせと照会の状態は変えない。記録と文面は事業所の中に残るだけで、どこへも送らない。

訪問前の連絡（#1205）は、連絡した時点の日付・時刻・担当の控えと一緒に訪問へ結ぶ。連絡の状態は保存せず、控えと今の予定を
比べて ``visit_contact_state`` が求める。連絡で決まったことは訪問の書込み（``homecare_visits.update_tx``）を通し、
連絡済みの印は ``visits.time_confirmed`` だけに持つ。
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
import json

import homecare_contact_texts as texts
import homecare_facilities
import homecare_keypersons
import homecare_links as links
import homecare_notices
import homecare_organizations
import homecare_outputs
import homecare_records as records
import homecare_rounds
import homecare_settings
import homecare_visits as visits
from homecare_modules import read_hook
from homecare_store import Conflict, audit, transaction
from mcs_util import positive

CHANNELS = {"phone": "電話", "fax": "FAX", "visit": "訪問", "ict": "ICT", "other": "その他"}
DIRECTIONS = {"out": "こちらから", "in": "相手から", "missed": "着信あり（出られず）"}
RESULTS = {"replied": "返事があった", "reached": "伝えた", "absent": "不在", "voicemail": "留守電",
           "callback": "折り返し待ち", "waiting": "返事待ち"}
OPEN = ("absent", "voicemail", "callback", "waiting")
DECISIONS = {"": "", "confirmed": "日時確定", "changed": "変更", "declined": "見送る", "undecided": "未定"}
RECIPIENT_KINDS = ("patient", "keyperson", "facility", "organization")
CHOICES = {"channels": CHANNELS, "directions": DIRECTIONS, "results": RESULTS, "open_results": list(OPEN),
           "decisions": {code: label for code, label in DECISIONS.items() if code}}

# 用件を始める行だけが持つ項目。続きの行は、前の行から引き継ぐ。
_SUBJECT = ("purpose", "notice_key")
_FOLLOW = ("next_staff_id", "due_date", "due_time")
FIELDS = (*_SUBJECT, "recipient_kind", "recipient_id", "channel", "direction", "result", "decision", "contacted_at",
          "visit_id", *_FOLLOW, "memo")
_AUDITED = ("patient_id", "thread_id", "visit_id", "purpose", "recipient_kind", "recipient_id", "channel", "direction",
            "result", "decision", "contacted_at", *_FOLLOW, "notice_key", "inquiry_module", "inquiry_kind",
            "inquiry_id", "inquiry_version", "reverses_id", "settles_id")
_INQUIRY = ("inquiry_module", "inquiry_kind", "inquiry_id", "inquiry_version")
THREADS_SHOWN = 50
FOLLOWUPS_SHOWN = 200
REPORT = "contact-text"

# 訪問前の連絡の状態。記録がないことは、連絡していないことを意味しない。
PENDING_TEXTS = {"none": "訪問前の連絡の記録がありません", "in_progress": "訪問前の連絡がまだ確定していません",
                 "changed": "連絡した後に予定が変わっています"}
PENDING_STATES = tuple(PENDING_TEXTS)
_AGREED = ("confirmed", "changed")
_VISIT_PURPOSE = "core.previsit"
_VISIT_FIELDS = ("recipient_kind", "recipient_id", "channel", "direction", "result", "decision", "contacted_at", *_FOLLOW,
                 "memo")
_MOVE = ("visit_date", "start_time")
# 連絡の確定がないまま実施を記録するときの理由。
SKIP_REASONS = {"told": "伝えてある（記録なし）", "later": "記録は後でする", "urgent": "急な訪問", "other": "その他"}

# 連絡そのものの行のうち、打ち消していないもの。
_LIVE = ("SELECT * FROM contact_logs c WHERE c.reverses_id IS NULL AND c.settles_id IS NULL "
         "AND NOT EXISTS (SELECT 1 FROM contact_logs r WHERE r.reverses_id=c.contact_id)")
# 用件ごとの最後の連絡。お知らせが消えて終わった後に続きの連絡がなければ ended が 1 になる。
_LATEST = (f"SELECT l.*, EXISTS (SELECT 1 FROM contact_logs s WHERE s.thread_id=l.thread_id AND s.settles_id>=l.contact_id) "
           f"AS ended FROM ({_LIVE}) l WHERE contact_id IN (SELECT max(contact_id) FROM ({_LIVE}) GROUP BY thread_id)")

# 実施・取消しで予定が終わった訪問に結んだ連絡。返事を待つ用件には残さない。
_VISIT_OVER = ("SELECT l.contact_id FROM contact_log_visits l JOIN visits v USING(visit_id) WHERE v.status<>'planned'")


# ---- 相手 ----

def _named(*parts):
    return " ".join(part for part in parts if part)


def _recipient(kind, ident, where, role, name, phone, hours="", group=texts.GENERAL):
    # 担当者名のない窓口は「御中」、人には「様」を付ける。
    addressee = f"{_named(where, role, name)}様" if name else f"{_named(where, role)} 御中"
    return {"kind": kind, "id": ident, "name": _named(where, role, name), "phone": phone, "hours": hours, "group": group,
            "addressee": addressee, "role": role}


def _site_minutes():
    now = visits.site_now()
    return now.hour * 60 + now.minute


def recipients(db, patient_id, *, today=None, minutes=None):
    """Whom staff may contact about the patient: the patient, the active key persons, the contacts of the facility
    the patient lives in today, and those of the related offices linked today. Nothing is taken from posts."""
    today = today or visits.site_today()
    patient = records.get(db, "patient", patient_id)
    out = [_recipient("patient", patient_id, "", "", patient["name"], patient["phone"])]
    out += [{**_recipient("keyperson", row["keyperson_id"], "", "", row["name"], row["phone"]), "note": row["relation"],
             **({"urgent": True} if "urgent" in row["roles"] else {})}
            for row in homecare_keypersons.active_ordered(db, patient_id)]
    residency = homecare_facilities.residencies_on(db, [patient_id], today).get(patient_id)
    if residency:
        minutes_now = minutes if minutes is not None else _site_minutes()
        out += [{**_recipient("facility", row["contact_id"], residency["facility_name"], row["role"], row["name"],
                              row["phone"], row["time_band"]),
                 "starts_at": row["starts_at"], "ends_at": row["ends_at"],
                 "in_shift": homecare_facilities.in_shift(row, minutes_now)}
                for row in db.execute("SELECT * FROM facility_contacts WHERE facility_id=? AND active=1 ORDER BY contact_id",
                                      (residency["facility_id"],))]
    offices = [row[0] for row in db.execute(
        "SELECT DISTINCT organization_id FROM patient_organizations WHERE patient_id=? AND started_on<=? "
        "AND (ended_on IS NULL OR ended_on>=?) ORDER BY organization_id", (patient_id, today, today))]
    for organization_id in offices:
        office = db.execute("SELECT * FROM organizations WHERE organization_id=? AND active=1", (organization_id,)).fetchone()
        if office is None:
            continue
        # 施設と同じ相手として結んだ機関は、医療機関の区分でも施設として扱う。
        medical = office["kind"] == "medical" and office["facility_id"] is None
        out += [_recipient("organization", row["contact_id"], office["name"], row["role"], row["name"],
                           row["phone"] or office["phone"], row["hours"], texts.MEDICAL if medical else texts.GENERAL)
                for row in homecare_organizations.contacts_of(db, organization_id)]
    return out


def _chosen(db, patient_id, values):
    """The recipient the request names, as the register holds it now; the browser never sends a name or a number."""
    kind, ident = values.get("recipient_kind"), values.get("recipient_id")
    if kind in RECIPIENT_KINDS and positive(ident):
        for row in recipients(db, patient_id):
            if (row["kind"], row["id"]) == (kind, ident):
                return row
    raise records.InvalidFields(["recipient_id"])


# ---- 記録 ----

def _choice(values, bad, field, known, default=None):
    value = values.get(field, default)
    if not isinstance(value, str) or value not in known:
        bad.append(field)
    return value


def _minute(value):
    return (isinstance(value, str) and len(value) == 16 and value[10] == "T"
            and records.calendar_date(value[:10]) and records.clock_time(value[11:]))


def _follow_up(db, values, bad, result, last):
    """Who follows up and by when. A row that leaves them out keeps the previous ones; a settled one has none."""
    if result not in OPEN:
        bad.extend(field for field in _FOLLOW if values.get(field) not in (None, ""))
        return {"next_staff_id": None, "due_date": "", "due_time": ""}
    kept = {field: last[field] if last and field not in values else values.get(field) for field in _FOLLOW}
    staff_id = records.optional_positive_id(kept, bad, "next_staff_id")
    if (staff_id is not None and (last is None or staff_id != last["next_staff_id"])
            and not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone()):
        bad.append("next_staff_id")
    due_date, due_time = kept["due_date"] or "", kept["due_time"] or ""
    if due_date and not records.calendar_date(due_date):
        bad.append("due_date")
    if due_time and (not due_date or not records.clock_time(due_time)):
        bad.append("due_time")
    return {"next_staff_id": staff_id, "due_date": due_date, "due_time": due_time}


def _clean(db, registry, patient_id, values, last):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    # 続きの行で用件は変えられない。
    bad = records.unknown_fields(values, [field for field in FIELDS if last is None or field not in _SUBJECT])
    row = {"channel": _choice(values, bad, "channel", CHANNELS), "direction": _choice(values, bad, "direction", DIRECTIONS),
           "result": _choice(values, bad, "result", RESULTS), "decision": _choice(values, bad, "decision", DECISIONS, ""),
           "contacted_at": values.get("contacted_at"), "memo": records.text_field(values, bad, "memo", 200)}
    if row["direction"] == "missed":
        # 出られなかった着信は電話だけで、こちらからの折り返しが残る。
        bad.extend(field for field, only in (("channel", "phone"), ("result", "callback")) if row[field] != only)
    if (not _minute(row["contacted_at"]) or row["contacted_at"] > visits.site_now().strftime("%Y-%m-%dT%H:%M")
            or last and row["contacted_at"] < last["contacted_at"]):
        bad.append("contacted_at")
    row["visit_id"] = records.optional_positive_id(values, bad, "visit_id")
    if row["visit_id"] and not db.execute("SELECT 1 FROM visits WHERE visit_id=? AND patient_id=?",
                                          (row["visit_id"], patient_id)).fetchone():
        bad.append("visit_id")
    row.update(_follow_up(db, values, bad, row["result"], last))
    if last is None:
        row["purpose"] = _choice(values, bad, "purpose", registry.contact_purposes)
        row["notice_key"] = records.text_field(values, bad, "notice_key", 200)
        if row["notice_key"] and not any(
                notice["notice_id"] == row["notice_key"] and notice["patient_id"] == patient_id
                for notice in homecare_notices.compute(db, registry, visits.site_today())):
            bad.append("notice_key")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def _insert(db, row, *, actor):
    # 追記だけの表なので番号は戻らない。最初の行は、自分の番号をそのまま用件の番号にする。
    ident = db.execute("SELECT COALESCE(max(contact_id),0)+1 FROM contact_logs").fetchone()[0]
    row = {"visit_id": None, "decision": "", "memo": "", "notice_key": "", "inquiry_module": "", "inquiry_kind": "",
           "inquiry_id": None, "inquiry_version": None, "reverses_id": None,
           "settles_id": None, **row, "contact_id": ident, "thread_id": row.get("thread_id") or ident, "actor": actor,
           "created_at": visits.site_now().timestamp()}
    db.execute(f"INSERT INTO contact_logs({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()))
    # メモと相手の名前は、変更の履歴へ写さない。
    kind = ("contact.reverse" if row["reverses_id"] else "contact.record" if not row["settles_id"]
            else "contact.settle" if row["notice_key"] else "contact.withdraw")
    audit(db, actor, kind, ident, None, {field: row[field] for field in _AUDITED})
    return row


def _end(db, last, *, actor):
    """The row that says a matter ended after its record ``last``: its notice was gone, or without a notice, its
    inquiry was withdrawn."""
    _insert(db, {**{field: last[field] for field in last if field != "ended"}, "memo": "",
                 "settles_id": last["contact_id"]}, actor=actor)


def _last(db, thread_id):
    row = db.execute(f"SELECT * FROM ({_LIVE}) WHERE thread_id=? ORDER BY contact_id DESC LIMIT 1", (thread_id,)).fetchone()
    return None if row is None else dict(row)


def _require_write(db, actor):
    if not db.in_transaction:
        raise RuntimeError("contact write outside transaction")
    records.require_actor(db, actor)


def inquiry_reference(module, kind, ident, version):
    """The composite key of one module-owned inquiry: occupation, target kind, ID and version."""
    return {"inquiry_module": module, "inquiry_kind": kind, "inquiry_id": ident, "inquiry_version": version}


def _checked_inquiry(registry, inquiry):
    """The composite reference a module gives when it binds one of its inquiries to a contact."""
    empty = {"inquiry_module": "", "inquiry_kind": "", "inquiry_id": None, "inquiry_version": None}
    if inquiry is None:
        return empty
    if not isinstance(inquiry, dict) or set(inquiry) != set(_INQUIRY):
        raise ValueError("bad_inquiry")
    module, kind, ident, version = (inquiry[key] for key in _INQUIRY)
    if (module not in {m.name for m in registry.modules} or not isinstance(kind, str) or not 1 <= len(kind) <= 60
            or type(ident) is not int or ident < 1 or type(version) is not int or version < 1):
        raise ValueError("bad_inquiry")
    return dict(inquiry)


def record_tx(db, registry, patient_id, values, *, actor, after=None, inquiry=None):
    """Add one contact. ``after`` is the last contact the screen showed for the same matter; without it a new matter
    starts. ``inquiry`` is set only by the module whose inquiry this contact carried."""
    _require_write(db, actor)
    records.get(db, "patient", patient_id)
    last = None
    if after is not None:
        shown = db.execute("SELECT thread_id FROM contact_logs WHERE contact_id=? AND patient_id=?",
                           (records.record_id(after), patient_id)).fetchone()
        if shown is None:
            raise ValueError("not_found")
        last = _last(db, shown["thread_id"])
        if last is None or last["contact_id"] != after:
            raise Conflict("version_conflict")
    elif isinstance(values, dict) and values.get("purpose") == _VISIT_PURPOSE:
        # 訪問の画面から記録しないと、訪問の番号があっても訪問は「連絡の記録なし」のまま残る。
        raise records.InvalidFields(["purpose"])
    visit = _continued_visit(db, registry, last, values, actor=actor)
    return _add(db, registry, patient_id, values, last, actor=actor, inquiry=inquiry, visit=visit)


def _add(db, registry, patient_id, values, last, *, actor, inquiry=None, visit=None, call_id=None):
    """One checked contact row, and with ``visit`` the note of the appointment it was about."""
    if visit is not None:
        values = {**values, "visit_id": visit["visit_id"]}
    row = _clean(db, registry, patient_id, values, last)
    if last:
        row.update({field: last[field] for field in _INQUIRY})
    else:
        row.update(_checked_inquiry(registry, inquiry))
    recipient = _chosen(db, patient_id, values)
    if last:
        if row["result"] in OPEN and _settled_by_ledger(db, registry, [last], visits.site_today()):
            _end(db, last, actor=actor)  # お知らせはもう消えている。続きの記録まで一緒に終わらせない
        row.update({field: last[field] for field in (*_SUBJECT, "thread_id")})
    saved = _insert(db, {**row, "patient_id": patient_id, "recipient_kind": recipient["kind"],
                         "recipient_id": recipient["id"], "recipient_name": recipient["name"]}, actor=actor)
    if visit is not None:
        db.execute("INSERT INTO contact_log_visits(contact_id,visit_id,call_id,visit_date,start_time,staff_id) "
                   "VALUES(?,?,?,?,?,?)", (saved["contact_id"], visit["visit_id"], call_id or saved["contact_id"],
                                           visit["visit_date"], visit["start_time"], visit["staff_id"]))
    return saved


def _open_inquiry_threads(db, patient_id, inquiry, *, versioned):
    condition = " AND (inquiry_version=? OR inquiry_version IS NULL)" if versioned else ""
    args = (patient_id, inquiry["inquiry_module"], inquiry["inquiry_id"], inquiry["inquiry_kind"])
    if versioned:
        args += (inquiry["inquiry_version"],)
    return [row[0] for row in db.execute(
        "SELECT DISTINCT thread_id FROM contact_logs WHERE patient_id=? AND inquiry_module=? AND inquiry_id=? "
        "AND (inquiry_kind=? OR inquiry_kind='')" + condition, args)]


def _open_inquiry_rows(db, patient_id, inquiry, *, versioned):
    threads = _open_inquiry_threads(db, patient_id, inquiry, versioned=versioned)
    rows = []
    for thread_id in threads:
        last = _last(db, thread_id)
        if not last or last["result"] not in OPEN:
            continue
        # A live reply earlier in the same thread is the boundary of the answered matter. A later open row is a
        # follow-up after that answer, not the inquiry waiting to be answered again by a correction.
        answered_before = db.execute(
            f"SELECT 1 FROM ({_LIVE}) live WHERE live.thread_id=? AND live.contact_id<? AND live.result='replied' LIMIT 1",
            (thread_id, last["contact_id"])).fetchone()
        if answered_before is None:
            rows.append(last)
    return rows


def open_inquiry_reference(db, patient_id, inquiry):
    """The reference carried by the inquiry's one open matter, or ``inquiry`` when none is unambiguous.

    An answer correction names the ledger's current version, while the matter keeps the version sent to the window.
    The module uses this lookup only after the ledger write itself succeeded, so a stale or wrong version never widens
    the match; it only reuses the version the open matter already carries."""
    rows = _open_inquiry_rows(db, patient_id, inquiry, versioned=False)
    if len(rows) != 1:
        return dict(inquiry)
    row = rows[0]
    return {"inquiry_module": inquiry["inquiry_module"],
            "inquiry_kind": row["inquiry_kind"] or inquiry["inquiry_kind"],
            "inquiry_id": inquiry["inquiry_id"],
            "inquiry_version": row["inquiry_version"] if row["inquiry_version"] is not None else inquiry["inquiry_version"]}


def _open_of_inquiry(db, patient_id, inquiry):
    """The one matter of the inquiry that still waits for a reply, matched by its composite reference.

    Legacy rows may not carry the inquiry's kind or version. A new row must match both; when several open matters
    claim the same reference, none is closed automatically because choosing one by arrival order is how matters are lost."""
    rows = _open_inquiry_rows(db, patient_id, inquiry, versioned=True)
    return rows if len(rows) == 1 else []


def record_reply_tx(db, patient_id, inquiry, answered_at, *, actor):
    """Close the matter of an inquiry whose answer staff just recorded, so that they do not enter it twice.
    Without exactly one open matter there is nothing to add."""
    _require_write(db, actor)
    for last in _open_of_inquiry(db, patient_id, inquiry):
        kept = ("thread_id", "patient_id", "purpose", "recipient_kind", "recipient_id", "recipient_name", "channel",
                "notice_key", *_INQUIRY)
        _insert(db, {**{field: last[field] for field in kept}, "direction": "in", "result": "replied",
                     "contacted_at": answered_at, "next_staff_id": None, "due_date": "", "due_time": ""}, actor=actor)


def end_inquiry_tx(db, patient_id, inquiry, *, actor):
    """End the matter of an inquiry staff just withdrew: nobody waits for its answer, and none is said to have come."""
    _require_write(db, actor)
    for last in _open_of_inquiry(db, patient_id, inquiry):
        _end(db, last, actor=actor)


def reverse_tx(db, registry, contact_id, reason, *, actor):
    """Take the last record of a matter back with a reversal row that says why; the original stays. A record is
    reversed once, and a reversal or the end of a matter never is. The matter returns to its previous record.

    One call about a round's visits is one record per resident: all of them are taken back or none. The answer names
    every visit, so a launch that may not see one of them is refused (``_require_answer_scope``)."""
    _require_write(db, actor)
    bad = []
    memo = records.text_field({"reason": reason}, bad, "reason", 200, required=True)
    linked = db.execute("SELECT call_id FROM contact_log_visits WHERE contact_id=?", (contact_id,)).fetchone()
    call = [contact_id] if linked is None else [row[0] for row in db.execute(
        "SELECT contact_id FROM contact_log_visits WHERE call_id=? ORDER BY contact_id", (linked["call_id"],))]
    rows = [_reversible(db, ident) for ident in call]
    if bad:
        raise records.InvalidFields(bad)
    undone = [_insert(db, {**row, "memo": memo, "reverses_id": row["contact_id"]}, actor=actor) for row in rows]
    answer = next(row for row in undone if row["reverses_id"] == contact_id)
    if linked is None:
        return answer
    return {**answer, "visits": [_mark_again(db, registry, row, actor=actor) for row in rows]}


def _reversible(db, contact_id):
    row = db.execute("SELECT * FROM contact_logs WHERE contact_id=?", (contact_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["reverses_id"] is not None or row["settles_id"] is not None:
        raise Conflict("not_reversible")
    if db.execute("SELECT 1 FROM contact_logs WHERE reverses_id=?", (contact_id,)).fetchone():
        raise Conflict("already_reversed")
    last = _last(db, row["thread_id"])
    if last is None or last["contact_id"] != contact_id:
        raise Conflict("version_conflict")  # 続きの記録がある。先にそれを取り消す
    return dict(row)


# ---- 訪問前の連絡（#1205） ----

def _decided(rows):
    """The last of one visit's live records that decided anything; it speaks for the visit."""
    return next((row for row in reversed(rows) if row["decision"]), None)


def visit_contact_state(visit, rows, exempt=frozenset()):
    """How far the contact about one visit has got, from its plan and its live records, the oldest first.

    The last record that decided anything speaks. What was agreed holds while the date, the time and the staff are
    still the ones noted then. A mark without such a record is the staff's own word and counts as confirmed; so does
    one set by hand after the visit moved. A mark is kept when only the staff changes, so that is asked here."""
    if visits.is_errand(visit["kind"]) or visit["kind"] in exempt:
        return "not_required"
    decided = _decided(rows)
    marked = bool(visit["time_confirmed"])
    if decided is None or decided["decision"] not in _AGREED:
        return "confirmed" if marked else "in_progress" if rows else "none"
    if any(decided[field] != visit[field] for field in _MOVE):
        return "confirmed" if marked else "changed"
    if decided["staff_id"] != visit["staff_id"]:
        return "changed"
    # The agreed record speaks for the very time it settled: no mark is needed on top of it,
    # so a plan that returns to what was agreed is confirmed again (#1161).
    return "confirmed"


def _linked(db, visit_ids):
    """The live contacts of each visit, the oldest first."""
    found = {}
    for row in db.execute(
            "SELECT l.visit_id,l.visit_date,l.start_time,l.staff_id,c.contact_id,c.thread_id,c.result,c.decision,"
            f"c.contacted_at,c.recipient_name FROM contact_log_visits l JOIN ({_LIVE}) c USING(contact_id) "
            "WHERE l.visit_id IN (SELECT value FROM json_each(?)) ORDER BY l.contact_id", (json.dumps(list(visit_ids)),)):
        found.setdefault(row["visit_id"], []).append(dict(row))
    return found


def _setting(db, name):
    key = f"core.visit_contact.{name}"
    saved = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, key)
    return homecare_settings.CORE_SCHEMA[key]["default"] if saved is None else saved


def visit_contacts(db, visit_ids):
    """The contact state of the visits, and the last record behind it, for every screen and rule that shows it."""
    ids = [ident for ident in visit_ids if ident > 0]  # ルート案の未保存の予定は0より小さい番号
    if not ids:
        return {}
    exempt, ask = set(_setting(db, "exempt_kinds").split(",")), _setting(db, "confirm_before_done")
    linked, out = _linked(db, ids), {}
    for visit in db.execute("SELECT visit_id,kind,visit_date,start_time,staff_id,time_confirmed FROM visits "
                            "WHERE visit_id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)):
        rows = linked.get(visit["visit_id"], [])
        state = visit_contact_state(visit, rows, exempt)
        out[visit["visit_id"]] = {"state": state, "recorded": bool(rows),
                                  "ask_before_done": bool(ask) and state in PENDING_STATES}
        if rows:
            last = rows[-1]
            out[visit["visit_id"]].update(last_id=last["contact_id"], result_label=RESULTS.get(last["result"], ""),
                                          contacted_at=last["contacted_at"],
                                          recipient_name=last["recipient_name"])
    return out


def attach_visit_contacts(db, rows):
    """Put ``contact`` on each planned or finished visit row a screen shows."""
    found = visit_contacts(db, [row["visit_id"] for row in rows])
    for row in rows:
        if row["visit_id"] in found:
            row["contact"] = found[row["visit_id"]]
    return rows


def pending_visits(db, first_day, last_day, *, patients=None):
    """The planned visits of the days whose contact is not confirmed, in time order.

    ``patients`` limits the rows as in ``open_followups``."""
    clause, args = links.patients_clause(patients, "v.patient_id")
    rows = [dict(row) for row in db.execute(
        "SELECT v.visit_id,v.patient_id,v.staff_id,v.kind,v.visit_date,v.start_time,v.version,v.round_id,"
        "p.name AS patient_name,s.name AS staff_name,f.name AS facility_name "
        f"FROM {visits.CARE_VISITS} v JOIN patients p USING(patient_id) LEFT JOIN staff s USING(staff_id) "
        "LEFT JOIN visit_rounds r ON r.round_id=v.round_id LEFT JOIN facilities f ON f.facility_id=r.facility_id "
        f"WHERE v.status='planned' AND v.visit_date BETWEEN ? AND ?{clause} "
        "ORDER BY v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id", (first_day, last_day, *args))]
    return [row for row in attach_visit_contacts(db, rows) if row["contact"]["state"] in PENDING_STATES]


def overdue_visits(db, today):
    """The visits from ``today`` on whose contact deadline has passed without a confirmation. A visit whose day has
    passed is the business of ``core.overdue_visit``."""
    last = date.fromisoformat(today) + timedelta(days=_setting(db, "due_days") - 1)
    return pending_visits(db, today, last.isoformat())


def reassigned(db, rows):
    """``{visit_id: contact_id}`` of the visits among ``pending_visits`` rows that only another member of staff makes
    ``changed``, each with the record that agreed on its day and time."""
    changed = {row["visit_id"]: row for row in rows if row["contact"]["state"] == "changed"}
    out = {}
    for visit_id, found in (_linked(db, changed).items() if changed else ()):
        visit, decided = changed[visit_id], _decided(found)
        if decided["staff_id"] != visit["staff_id"] and all(decided[field] == visit[field] for field in _MOVE):
            out[visit_id] = decided["contact_id"]
    return out


def _planned_visits(db, target, patients):
    """The planned visits a contact is about, still as the screen showed them: one visit, or all of a round."""
    version = target.get("expected_version")
    if ("visit" in target) == ("round" in target):
        raise ValueError("bad_request")
    if "visit" in target:
        visit = visits.visit(db, records.record_id(target["visit"]))
        records.require_same_version(visit, version)
        found = [visit]
    else:
        parent = homecare_rounds.round_row(db, records.record_id(target["round"]))
        records.require_same_version(parent, version)
        shown = next(row for row in homecare_rounds.for_day(db, parent["round_date"], facility_id=parent["facility_id"])
                     if row["round_id"] == parent["round_id"])
        if patients is not None and any(visit["patient_id"] not in patients for visit in shown["visits"]):
            raise ValueError("project_not_allowed")  # 1回の連絡は巡回の全員に及ぶ
        if target.get("expected_digest") != shown["visits_digest"]:
            raise Conflict("version_conflict")
        found = sorted(shown["visits"], key=lambda visit: visit["visit_id"])
    found = [visit for visit in found if visit["status"] == "planned"]
    if not found:
        raise ValueError("visit_not_planned")
    return found


def _decide(db, registry, visit, decision, move, *, actor, expected_leaves_round=None):
    """Write what the contact decided to the plan, through the visit's own checked write."""
    if decision == "changed":
        start = move.get("start_time", visit["start_time"]) or None
        change = {"visit_date": move.get("visit_date", visit["visit_date"]), "start_time": start}
        if all(change[field] == visit[field] for field in _MOVE):
            raise records.InvalidFields(["visit_date"])
        change["time_confirmed"] = int(bool(start))
    elif decision == "declined":
        change = {"status": "cancelled"}
    else:
        mark = {"confirmed": int(bool(visit["start_time"])), "undecided": 0}.get(decision, visit["time_confirmed"])
        if mark == visit["time_confirmed"]:
            return visit
        change = {"time_confirmed": mark}
    return visits.update_tx(db, registry, visit["visit_id"], change, expected_version=visit["version"], actor=actor,
                            expected_leaves_round=expected_leaves_round)


def record_visits_tx(db, registry, target, values, *, actor, patients=None):
    """Record one contact about a planned visit, or about every planned visit of a round, and what it decided.

    All of the round's visits get their record in the caller's transaction or none does. Each visit keeps one matter:
    the next contact about it continues the last one."""
    _require_write(db, actor)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    decision = values.get("decision") or ""
    move = {field: values[field] for field in _MOVE if field in values}
    bad = records.unknown_fields(values, (*_VISIT_FIELDS, *_MOVE))
    if decision not in DECISIONS or decision not in ("", "undecided") and values.get("result") in OPEN:
        bad.append("decision")
    elif bool(move) != (decision == "changed"):
        bad.append("visit_date")
    if "round" in target and decision not in ("", "confirmed", "undecided"):
        bad.append("decision")  # 日時の変更と見送りは、訪問を1件ずつ確かめて決める
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    contact = {field: values[field] for field in _VISIT_FIELDS if field in values}
    saved, call_id = [], None
    planned = _planned_visits(db, target, patients)
    linked = _linked(db, [visit["visit_id"] for visit in planned])
    latest = {ident: _last(db, rows[-1]["thread_id"]) for ident, rows in linked.items()}
    # An undecided call need not change the visit version. Bind every displayed tail, including no call yet.
    if "expected_contacts" in target:
        expected = target["expected_contacts"]
        if (not isinstance(expected, dict) or set(expected) != {str(v["visit_id"]) for v in planned}
                or any(type(value) is not int or value < 0 for value in expected.values())):
            raise records.InvalidFields(["expected_contacts"])
        for visit in planned:
            last = latest.get(visit["visit_id"])
            if expected[str(visit["visit_id"])] != (last["contact_id"] if last else 0):
                raise Conflict("version_conflict")
    for visit in planned:
        last = latest.get(visit["visit_id"])
        after = _decide(db, registry, visit, decision, move, actor=actor,
                        expected_leaves_round=target.get("expected_leaves_round"))
        row = _add(db, registry, visit["patient_id"], contact if last else {**contact, "purpose": _VISIT_PURPOSE}, last,
                   actor=actor, visit=after, call_id=call_id)
        call_id = call_id or row["contact_id"]
        saved.append(after)
    return call_id, saved


def _continued_visit(db, registry, last, values, *, actor):
    """The visit a matter is about, when its next contact is recorded without opening the visit. What that contact
    may decide is only that the date is open again: a date is agreed where the visit itself is on the screen."""
    linked = last and db.execute("SELECT visit_id FROM contact_log_visits WHERE contact_id=?",
                                 (last["contact_id"],)).fetchone()
    if not linked or not isinstance(values, dict):
        return None
    visit, decision = visits.visit(db, linked["visit_id"]), values.get("decision") or ""
    if visit["status"] != "planned":
        return visit
    if decision not in ("", "undecided"):
        raise records.InvalidFields(["decision"])
    return _decide(db, registry, visit, decision, {}, actor=actor)


def _mark_again(db, registry, undone, *, actor):
    """After a contact was taken back, the mark says again what the remaining records say. The date and the state of
    the visit stay: moving it back is a decision of its own."""
    visit = visits.visit(db, undone["visit_id"])
    if visit["status"] == "planned" and undone["decision"]:
        rows = _linked(db, [visit["visit_id"]]).get(visit["visit_id"], [])
        decided = _decided(rows)
        agreed = (decided is not None and decided["decision"] in _AGREED
                  and all(decided[field] == visit[field] for field in _MOVE))
        visit = _decide(db, registry, visit, "confirmed" if agreed else "undecided", {}, actor=actor)
    return {field: visit[field] for field in ("visit_id", "patient_id", "version")}


def skip_tx(db, visit_id, reason, *, actor):
    """Keep why a visit was completed without a confirmed contact. It never holds the completion back."""
    _require_write(db, actor)
    if not isinstance(reason, str) or reason not in SKIP_REASONS:
        raise records.InvalidFields(["contact_skip"])
    audit(db, actor, "visit_contact.skip", visit_id, None, {"visit_id": visit_id, "reason": SKIP_REASONS[reason]})


# ---- 元のお知らせ ----

def _settled_by_ledger(db, registry, rows, today, *, unavailable=None):
    """The matters among ``rows`` whose notice is gone because the ledger changed.

    A notice may also stop showing because a rule only speaks for some days, or because the office changed a setting
    the rule reads. So one that is missing today is asked for again as of the day its matter began and with the settings
    of that moment: still there means that the ledger did not answer it. A notice that cannot be read,
    whose module is off, whose rule was switched off or which another module's notice replaces, settles nothing.
    Neither does a notice that already ended its matter once: what staff recorded after that waits for a reply."""
    over = {row[0] for row in db.execute(
        "SELECT thread_id FROM contact_logs WHERE settles_id IS NOT NULL AND thread_id IN (SELECT value FROM json_each(?))",
        (json.dumps([row["thread_id"] for row in rows if row["notice_key"]]),))}
    rows = [row for row in rows if row["notice_key"] and row["thread_id"] not in over]
    if not rows:
        return set()

    def keys(day):
        failed = []
        found = homecare_notices.standing_ids(db, registry, day, {row["notice_key"] for row in rows}, unavailable=failed)
        failures = {problem["module"] for problem in failed}
        if unavailable is not None:
            unavailable.update(failures)
        return found, failures

    unreadable, switched_off = set(), set()
    for module in registry.modules:
        hook = getattr(module.api, "notice_rules_off", None)
        off = [] if hook is None else read_hook(hook, db)
        if off is None:
            unreadable.add(module.name)
        else:
            switched_off.update(off)
    live, failed = keys(today)
    readable = {module.name for module in registry.modules} - unreadable - failed
    if unavailable is not None:
        unavailable.update(unreadable)
        unavailable.update(row["notice_key"].split(":", 1)[0] for row in rows
                           if row["notice_key"].split(":", 1)[0] not in readable)
    missing = []
    for row in rows:
        module, rule, _key = row["notice_key"].split(":", 2)
        if row["notice_key"] not in live and module in readable and rule not in switched_off:
            missing.append(row)
    if not missing:
        return set()
    begun = {row["contact_id"]: (datetime.fromtimestamp(row["created_at"], visits.SITE_TIME).date().isoformat(), row["event_id"])
             for row in db.execute(
                 "SELECT c.contact_id,c.created_at,min(a.event_id) AS event_id FROM contact_logs c JOIN audit_events a "
                 "ON a.kind='contact.record' AND a.entity_id=c.contact_id WHERE c.contact_id IN "
                 "(SELECT value FROM json_each(?)) GROUP BY c.contact_id", (json.dumps([row["thread_id"] for row in missing]),))}
    changed = homecare_settings.changed_since(db, {event for _day, event in begun.values()})
    groups = {}
    for row in missing:
        day, event = begun[row["thread_id"]]
        groups.setdefault((day, tuple(sorted(changed[event].items()))), []).append(row)
    settled = set()
    for (day, values), group in groups.items():
        if day >= today and not values:
            then, failed = live, set()
        else:
            with homecare_settings.earlier_values(dict(values)):
                then, failed = keys(min(day, today))
        settled |= {row["thread_id"] for row in group
                    if row["notice_key"] not in then and row["notice_key"].split(":", 1)[0] not in failed}
    return settled


def _waiting(db, patients):
    """The last record of each matter without a recorded reply, unless a kept row says that its notice is gone."""
    clause, args = links.patients_clause(patients, "patient_id")
    return [dict(row) for row in db.execute(
        f"SELECT * FROM ({_LATEST}) WHERE NOT ended AND contact_id NOT IN ({_VISIT_OVER}) "
        f"AND result IN ({','.join('?' for _ in OPEN)}){clause}"
        "ORDER BY due_date='',due_date,due_time='',due_time,contact_id", (*OPEN, *args))]


def settle(db, registry, *, actor, patients=None):
    """Keep the end of every matter whose notice the ledger no longer raises, with the staff member whose write came
    last. A notice may come back under the same id, and by then nothing else tells that it was gone.

    ``patients`` limits the matters as in ``open_followups``."""
    def ended():
        rows = [row for row in _waiting(db, patients) if row["notice_key"]]
        if not rows:
            return []
        settled = _settled_by_ledger(db, registry, rows, visits.site_today())
        return [row for row in rows if row["thread_id"] in settled]

    if not ended():  # ほとんどの書込みはここで終わり、書込みのロックを取らない
        return
    with transaction(db):
        _require_write(db, actor)
        for row in ended():
            _end(db, row, actor=actor)


def mark_ended(db, notices):
    """Add ``ended_contact`` to each notice whose latest matter ended without a reply because the notice was gone
    before. That matter does not come back with the notice, so the notice says that it is there."""
    latest = {ident: row for row in db.execute(
        f"SELECT * FROM ({_LATEST}) WHERE notice_key<>'' ORDER BY contact_id")
        for ident in (row["notice_key"], homecare_notices.appointment(row["notice_key"]))}
    for notice in notices:
        last = max((latest[ident] for ident in homecare_notices.answered_ids(notice) if ident in latest),
                   key=lambda row: row["contact_id"], default=None)
        if last and last["ended"] and last["result"] in OPEN:
            notice["ended_contact"] = {"recipient_name": last["recipient_name"], "contacted_at": last["contacted_at"],
                                       "result_label": RESULTS[last["result"]]}


# ---- 読取り ----

def _staff_names(db):
    return {row["staff_id"]: row["name"] for row in db.execute("SELECT staff_id,name FROM staff")}


def _shown(row, registry, names):
    purpose = registry.known_contact_purposes.get(row["purpose"])
    return {**{field: row[field] for field in (
                "contact_id", "thread_id", "patient_id", "visit_id", "purpose", "recipient_kind", "recipient_id",
                "recipient_name", "channel", "direction", "result", "decision", "contacted_at", *_FOLLOW, "memo",
                "notice_key", *_INQUIRY, "created_at")},
            "purpose_label": purpose.label if purpose else "その他の連絡", "channel_label": CHANNELS.get(row["channel"], ""),
            "direction_label": DIRECTIONS[row["direction"]], "result_label": RESULTS.get(row["result"], ""),
            "decision_label": DECISIONS.get(row["decision"], ""), "actor_name": names.get(row["actor"], ""),
            "next_staff_name": names.get(row["next_staff_id"], "")}


def for_patient(db, registry, patient_id, *, today=None, visit_id=None):
    """One patient's matters, the latest first, each with every record it has, and whom staff may contact now."""
    today = today or visits.site_today()
    whom = recipients(db, patient_id, today=today)
    threads, reversals, ended = {}, {}, {}
    # Select the whole visit thread (including reversals), before the ordinary history limit.
    query = "SELECT * FROM contact_logs WHERE patient_id=?"
    args = (patient_id,)
    if visit_id is not None:
        query += (" AND thread_id IN (SELECT c.thread_id FROM contact_log_visits l "
                  "JOIN contact_logs c USING(contact_id) WHERE l.visit_id=? AND c.patient_id=?)")
        args += (visit_id, patient_id)
    for row in map(dict, db.execute(query + " ORDER BY contact_id DESC", args)):
        if row["reverses_id"]:
            reversals[row["reverses_id"]] = row
        elif row["settles_id"]:
            ended.setdefault(row["thread_id"], row["settles_id"])  # 新しい順なので、最初の行が最後の終わり
        else:
            threads.setdefault(row["thread_id"], []).append(row)
    names, last = _staff_names(db), {}
    for thread_id, rows in threads.items():
        last[thread_id] = next((row for row in rows if row["contact_id"] not in reversals), None)
    visit_filter = " AND l.visit_id=?" if visit_id is not None else ""
    of_visit = {row["contact_id"]: dict(row) for row in db.execute(
        "SELECT l.contact_id,l.visit_date,l.start_time,v.status,(SELECT count(*) FROM contact_log_visits o "
        "WHERE o.call_id=l.call_id) AS call_size FROM contact_log_visits l JOIN visits v USING(visit_id) "
        "WHERE v.patient_id=?" + visit_filter, (patient_id, visit_id) if visit_filter else (patient_id,))}
    over = {row["thread_id"] for row in last.values()
            if row and of_visit.get(row["contact_id"], {}).get("status", "planned") != "planned"}
    waiting = [row for row in last.values() if row and row["result"] in OPEN and row["thread_id"] not in over]
    settled = {row["thread_id"] for row in waiting if row["contact_id"] <= ended.get(row["thread_id"], 0)}
    settled |= _settled_by_ledger(db, registry, [row for row in waiting if row["thread_id"] not in settled], today)
    opened = {row["thread_id"] for row in waiting} - settled
    items = []
    for thread_id, rows in threads.items():
        shown = []
        for row in rows:
            undone = reversals.get(row["contact_id"])
            about = of_visit.get(row["contact_id"])
            shown.append({**_shown(row, registry, names), "reversed": undone and {
                "reason": undone["memo"], "actor_name": names.get(undone["actor"], ""), "created_at": undone["created_at"]},
                **({"about": {field: about[field] for field in (*_MOVE, "call_size")}} if about else {})})
        items.append({"thread_id": thread_id, "open": thread_id in opened, "settled": thread_id in settled,
                      "last_id": last[thread_id] and last[thread_id]["contact_id"], "rows": shown,
                      **({"of_visit": True, "visit_over": thread_id in over} if "about" in shown[0] else {})})
    # 返事の記録がない用件は、件数の上限で隠さない。
    items.sort(key=lambda item: (not item["open"], -item["rows"][0]["contact_id"]))
    kept = max(THREADS_SHOWN, len(opened))
    return {"items": items[:kept], "omitted": max(0, len(items) - kept), "recipients": whom,
            "choices": {**CHOICES, "visit_purpose": _VISIT_PURPOSE}}


def waiting_threads(db, registry, today, patients):
    """返事待ちの用件を、巡回の連絡をまとめる前に用件ごとに返す。"""
    rows = _waiting(db, patients)
    settled = _settled_by_ledger(db, registry, rows, today) if registry is not None else set()
    return [row for row in rows if row["thread_id"] not in settled]


def followup_rows(db, registry, today, patients):
    """Resolve ledger replies and round calls before any consumer applies its page limit."""
    rows = waiting_threads(db, registry, today, patients)
    # 巡回への1回の連絡は、人数分に分けて並べず1件で示す。
    about = {row["contact_id"]: row for row in db.execute(
        "SELECT l.contact_id,l.call_id,v.visit_date FROM contact_log_visits l JOIN visits v USING(visit_id) "
        "WHERE l.contact_id IN (SELECT value FROM json_each(?))", (json.dumps([row["contact_id"] for row in rows]),))}
    sizes = Counter(row["call_id"] for row in about.values())
    grouped = {}
    for row in rows:
        linked = about.get(row["contact_id"])
        grouped.setdefault(linked["call_id"] if linked else row["contact_id"], row)
    return list(grouped.values()), about, sizes


def open_followups(db, registry, *, today=None, patients=None, by_staff=False):
    """The matters without a recorded reply, the earliest deadline first and those without one last.

    ``patients`` limits the rows to those patients (None includes all, empty none) (#1206). ``by_staff`` adds how many
    each next staff member (None without one) has, counting the matters beyond the shown ones too."""
    today = today or visits.site_today()
    rows, about, sizes = followup_rows(db, registry, today, patients)
    names = _staff_names(db)
    people = {row["patient_id"]: row["name"] for row in db.execute(
        "SELECT patient_id,name FROM patients WHERE patient_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({row["patient_id"] for row in rows})),))}
    return {"items": [{**_shown(row, registry, names), "patient": people[row["patient_id"]],
                       **({"visit_date": linked["visit_date"], "others": sizes[linked["call_id"]] - 1}
                          if (linked := about.get(row["contact_id"])) else {}),
                       "overdue": bool(row["due_date"]) and row["due_date"] < today} for row in rows[:FOLLOWUPS_SHOWN]],
            "omitted": max(0, len(rows) - FOLLOWUPS_SHOWN),
            **({"by_staff": Counter(row["next_staff_id"] for row in rows)} if by_staff else {})}


# ---- 文面 ----

def text_tx(db, registry, patient_id, values, *, actor):
    """The text for one recipient, given only together with its output record. The record keeps the purpose and the
    recipient, not the text."""
    _require_write(db, actor)
    if not isinstance(values, dict) or records.unknown_fields(values, ("purpose", "recipient_kind", "recipient_id", "fields")):
        raise records.InvalidFields(["values"])
    code = values.get("purpose")
    purpose = registry.contact_purposes.get(code) if isinstance(code, str) else None
    if purpose is None:
        raise records.InvalidFields(["purpose"])
    recipient = _chosen(db, patient_id, values)
    register = {"addressee": recipient["addressee"], "patient": records.get(db, "patient", patient_id)["name"],
                "office": homecare_settings.value(db, registry, "core.office.name"),
                "phone": homecare_settings.value(db, registry, "core.office.phone")}
    text = texts.compose(purpose, recipient["group"], register, values.get("fields", {}))
    homecare_outputs.record_output(db, actor, REPORT, {
        "patient_id": patient_id, "purpose": code, "recipient_kind": recipient["kind"], "recipient_id": recipient["id"]},
        "print", "message", len(text.split("\n")))
    return {"text": text, "purpose": code, "recipient_kind": recipient["kind"], "recipient_id": recipient["id"]}
