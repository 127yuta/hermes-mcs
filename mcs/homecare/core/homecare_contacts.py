"""患者ごとの連絡の記録（#655）。

行は足すだけで、誤りは打ち消しの行で直す。同じ用件の連絡は ``thread_id`` でつなぎ、打ち消していない最後の行がその用件の
今の状態になる。不在・留守電・折り返し待ち・返事待ちの用件は、返事を記録するか、元のお知らせの条件が台帳の変更で
消えるまで残る。日がたっただけでは閉じない。お知らせが消えて終わった用件には、消した書込みの直後に終わりの行を足す。
同じ番号のお知らせが後で再び出ても、終わった用件は戻らず、そのお知らせに前の連絡として示す。お知らせが消えた後に人が
続きを記録した用件は、返事を記録するまで残る。

連絡を記録しても、お知らせ・照会・訪問の状態は変えない。記録と文面は事業所の中に残るだけで、どこへも送らない。
"""
from __future__ import annotations

from datetime import datetime
import json

import homecare_contact_texts as texts
import homecare_facilities
import homecare_keypersons
import homecare_links as links
import homecare_notices
import homecare_organizations
import homecare_outputs
import homecare_records as records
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
            "result", "decision", "contacted_at", *_FOLLOW, "notice_key", "inquiry_id", "reverses_id",
            "settles_id")
THREADS_SHOWN = 50
FOLLOWUPS_SHOWN = 200
REPORT = "contact-text"

# 連絡そのものの行のうち、打ち消していないもの。
_LIVE = ("SELECT * FROM contact_logs c WHERE c.reverses_id IS NULL AND c.settles_id IS NULL "
         "AND NOT EXISTS (SELECT 1 FROM contact_logs r WHERE r.reverses_id=c.contact_id)")
# 用件ごとの最後の連絡。お知らせが消えて終わった後に続きの連絡がなければ ended が 1 になる。
_LATEST = (f"SELECT l.*, EXISTS (SELECT 1 FROM contact_logs s WHERE s.thread_id=l.thread_id AND s.settles_id>=l.contact_id) "
           f"AS ended FROM ({_LIVE}) l WHERE contact_id IN (SELECT max(contact_id) FROM ({_LIVE}) GROUP BY thread_id)")


# ---- 相手 ----

def _named(*parts):
    return " ".join(part for part in parts if part)


def _recipient(kind, ident, where, role, name, phone, hours="", group=texts.GENERAL):
    # 担当者名のない窓口は「御中」、人には「様」を付ける。
    addressee = f"{_named(where, role, name)}様" if name else f"{_named(where, role)} 御中"
    return {"kind": kind, "id": ident, "name": _named(where, role, name), "phone": phone, "hours": hours, "group": group,
            "addressee": addressee}


def recipients(db, patient_id, *, today=None):
    """Whom staff may contact about the patient: the patient, the active key persons, the contacts of the facility
    the patient lives in today, and those of the related offices linked today. Nothing is taken from posts."""
    today = today or visits.site_today()
    patient = records.get(db, "patient", patient_id)
    out = [_recipient("patient", patient_id, "", "", patient["name"], patient["phone"])]
    out += [{**_recipient("keyperson", row["keyperson_id"], "", "", row["name"], row["phone"]), "note": row["relation"]}
            for row in homecare_keypersons.active_ordered(db, patient_id)]
    residency = homecare_facilities.residencies_on(db, [patient_id], today).get(patient_id)
    if residency:
        out += [_recipient("facility", row["contact_id"], residency["facility_name"], row["role"], row["name"],
                           row["phone"], row["time_band"])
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
    row = {"visit_id": None, "decision": "", "memo": "", "notice_key": "", "inquiry_id": None, "reverses_id": None,
           "settles_id": None, **row, "contact_id": ident, "thread_id": row.get("thread_id") or ident, "actor": actor,
           "created_at": visits.site_now().timestamp()}
    db.execute(f"INSERT INTO contact_logs({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()))
    # メモと相手の名前は、変更の履歴へ写さない。
    kind = "contact.reverse" if row["reverses_id"] else "contact.settle" if row["settles_id"] else "contact.record"
    audit(db, actor, kind, ident, None, {field: row[field] for field in _AUDITED})
    return row


def _end(db, last, *, actor):
    """The row that says a matter's notice was gone after its record ``last``."""
    _insert(db, {**{field: last[field] for field in last if field != "ended"}, "memo": "",
                 "settles_id": last["contact_id"]}, actor=actor)


def _last(db, thread_id):
    row = db.execute(f"SELECT * FROM ({_LIVE}) WHERE thread_id=? ORDER BY contact_id DESC LIMIT 1", (thread_id,)).fetchone()
    return None if row is None else dict(row)


def _require_write(db, actor):
    if not db.in_transaction:
        raise RuntimeError("contact write outside transaction")
    records.require_actor(db, actor)


def record_tx(db, registry, patient_id, values, *, actor, after=None, inquiry_id=None):
    """Add one contact. ``after`` is the last contact the screen showed for the same matter; without it a new matter
    starts. ``inquiry_id`` is set only by the module whose inquiry this contact carried."""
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
        inquiry_id = last["inquiry_id"]
    row = _clean(db, registry, patient_id, values, last)
    recipient = _chosen(db, patient_id, values)
    if last:
        if row["result"] in OPEN and _settled_by_ledger(db, registry, [last], visits.site_today()):
            _end(db, last, actor=actor)  # お知らせはもう消えている。続きの記録まで一緒に終わらせない
        row.update({field: last[field] for field in (*_SUBJECT, "thread_id")})
    return _insert(db, {**row, "patient_id": patient_id, "recipient_kind": recipient["kind"],
                        "recipient_id": recipient["id"], "recipient_name": recipient["name"],
                        "inquiry_id": inquiry_id}, actor=actor)


def record_reply_tx(db, inquiry_id, answered_at, *, actor):
    """Close the matter of an inquiry whose answer staff just recorded, so that they do not enter it twice.
    Without an open matter there is nothing to add."""
    _require_write(db, actor)
    threads = [row[0] for row in db.execute("SELECT DISTINCT thread_id FROM contact_logs WHERE inquiry_id=?", (inquiry_id,))]
    for last in filter(None, (_last(db, thread_id) for thread_id in threads)):
        if last["result"] in OPEN:
            kept = ("thread_id", "patient_id", "purpose", "recipient_kind", "recipient_id", "recipient_name", "channel",
                    "notice_key", "inquiry_id")
            _insert(db, {**{field: last[field] for field in kept}, "direction": "in", "result": "replied",
                         "contacted_at": answered_at, "next_staff_id": None, "due_date": "", "due_time": ""}, actor=actor)


def reverse_tx(db, contact_id, reason, *, actor):
    """Take the last record of a matter back with a reversal row that says why; the original stays. A record is
    reversed once, and a reversal or the end of a matter never is. The matter returns to its previous record."""
    _require_write(db, actor)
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
    bad = []
    memo = records.text_field({"reason": reason}, bad, "reason", 200, required=True)
    if bad:
        raise records.InvalidFields(bad)
    return _insert(db, {**dict(row), "memo": memo, "reverses_id": contact_id}, actor=actor)


# ---- 元のお知らせ ----

def _settled_by_ledger(db, registry, rows, today):
    """The matters among ``rows`` whose notice is gone because the ledger changed.

    A notice may also stop showing because a rule only speaks for some days. So one that is missing today is asked for
    again as of the day its matter began: still there means that only time has passed. A notice that cannot be read,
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
        return found, {problem["module"] for problem in failed}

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
    begun = {row["contact_id"]: datetime.fromtimestamp(row["created_at"], visits.SITE_TIME).date().isoformat()
             for row in db.execute("SELECT contact_id,created_at FROM contact_logs WHERE contact_id IN "
                                   "(SELECT value FROM json_each(?))", (json.dumps([row["thread_id"] for row in rows]),))}
    missing = {}
    for row in rows:
        module, rule, _key = row["notice_key"].split(":", 2)
        if row["notice_key"] not in live and module in readable and rule not in switched_off:
            missing.setdefault(begun[row["thread_id"]], []).append(row)
    settled = set()
    for day, group in missing.items():
        then, failed = (live, set()) if day >= today else keys(day)
        settled |= {row["thread_id"] for row in group
                    if row["notice_key"] not in then and row["notice_key"].split(":", 1)[0] not in failed}
    return settled


def _waiting(db, patients):
    """The last record of each matter without a recorded reply, unless a kept row says that its notice is gone."""
    clause, args = links.patients_clause(patients, "patient_id")
    return [dict(row) for row in db.execute(
        f"SELECT * FROM ({_LATEST}) WHERE NOT ended AND result IN ({','.join('?' for _ in OPEN)}){clause}"
        "ORDER BY due_date='',due_date,due_time='',due_time,contact_id", (*OPEN, *args))]


def settle(db, registry, *, actor, patients=None):
    """Keep the end of every matter whose notice the ledger no longer raises, with the staff member whose write came
    last. A notice may come back under the same id, and by then nothing else tells that it was gone.

    ``patients`` limits the matters as in ``open_followups``."""
    def ended():
        rows, today = [row for row in _waiting(db, patients) if row["notice_key"]], visits.site_today()
        settled = _settled_by_ledger(db, registry, rows, today)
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
    latest = {row["notice_key"]: row for row in db.execute(
        f"SELECT * FROM ({_LATEST}) WHERE notice_key<>'' ORDER BY contact_id")}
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
                "notice_key", "inquiry_id", "created_at")},
            "purpose_label": purpose.label if purpose else "その他の連絡", "channel_label": CHANNELS.get(row["channel"], ""),
            "direction_label": DIRECTIONS[row["direction"]], "result_label": RESULTS.get(row["result"], ""),
            "decision_label": DECISIONS.get(row["decision"], ""), "actor_name": names.get(row["actor"], ""),
            "next_staff_name": names.get(row["next_staff_id"], "")}


def for_patient(db, registry, patient_id, *, today=None):
    """One patient's matters, the latest first, each with every record it has, and whom staff may contact now."""
    today = today or visits.site_today()
    whom = recipients(db, patient_id, today=today)
    threads, reversals, ended = {}, {}, {}
    for row in map(dict, db.execute("SELECT * FROM contact_logs WHERE patient_id=? ORDER BY contact_id DESC", (patient_id,))):
        if row["reverses_id"]:
            reversals[row["reverses_id"]] = row
        elif row["settles_id"]:
            ended.setdefault(row["thread_id"], row["settles_id"])  # 新しい順なので、最初の行が最後の終わり
        else:
            threads.setdefault(row["thread_id"], []).append(row)
    names, last = _staff_names(db), {}
    for thread_id, rows in threads.items():
        last[thread_id] = next((row for row in rows if row["contact_id"] not in reversals), None)
    waiting = [row for row in last.values() if row and row["result"] in OPEN]
    settled = {row["thread_id"] for row in waiting if row["contact_id"] <= ended.get(row["thread_id"], 0)}
    settled |= _settled_by_ledger(db, registry, [row for row in waiting if row["thread_id"] not in settled], today)
    opened = {row["thread_id"] for row in waiting} - settled
    items = []
    for thread_id, rows in threads.items():
        shown = []
        for row in rows:
            undone = reversals.get(row["contact_id"])
            shown.append({**_shown(row, registry, names), "reversed": undone and {
                "reason": undone["memo"], "actor_name": names.get(undone["actor"], ""), "created_at": undone["created_at"]}})
        items.append({"thread_id": thread_id, "open": thread_id in opened, "settled": thread_id in settled,
                      "last_id": last[thread_id] and last[thread_id]["contact_id"], "rows": shown})
    # 返事の記録がない用件は、件数の上限で隠さない。
    items.sort(key=lambda item: (not item["open"], -item["rows"][0]["contact_id"]))
    kept = max(THREADS_SHOWN, len(opened))
    return {"items": items[:kept], "omitted": max(0, len(items) - kept), "recipients": whom, "choices": CHOICES}


def open_followups(db, registry, *, today=None, patients=None):
    """The matters without a recorded reply, the earliest deadline first and those without one last.

    ``patients`` limits the rows to those patients (None includes all, empty none) (#1206)."""
    today = today or visits.site_today()
    rows = _waiting(db, patients)
    settled = _settled_by_ledger(db, registry, rows, today)
    rows = [row for row in rows if row["thread_id"] not in settled]
    names = _staff_names(db)
    people = {row["patient_id"]: row["name"] for row in db.execute(
        "SELECT patient_id,name FROM patients WHERE patient_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({row["patient_id"] for row in rows})),))}
    return {"items": [{**_shown(row, registry, names), "patient": people[row["patient_id"]],
                       "overdue": bool(row["due_date"]) and row["due_date"] < today} for row in rows[:FOLLOWUPS_SHOWN]],
            "omitted": max(0, len(rows) - FOLLOWUPS_SHOWN)}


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
