"""訪問クリニックの往診要請（#2009）: 受付から医師の返答・往診・翌朝の引継ぎまで。

要請は clinic 所有の版つきの記録で、入力元と原文参照・発生/受電の時刻・依頼元・理由・担当・
次の対応と期限を持つ。患者が分からなければ照合待ち（matching）に残し、同姓や施設部屋から
自動では紐付けない。電話完結の判断と往診への転換は医師だけが確定し、緊急度や医学的な
要否はシステムが決めない。往診への転換は要請と診療（clinic.house_call）を同じ操作で
原子的に結び、再送は同じ結果に戻す。定期の予定とは独立で、受電しただけでは出動扱いにしない。
"""
from __future__ import annotations

import datetime
import re
import time

import homecare_records as records
import homecare_states
import homecare_visits as visits
from homecare_records import qualifications, require_actor
from homecare_store import Conflict, audit

STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T[0-2]\d:[0-5]\d")
SOURCES = ("phone", "mcs", "other")
OPEN = ("matching", "triage", "callback")  # 未処理: これらと、訪問が未完の dispatch
TERMINAL = ("phone_done", "withdrawn")
_STATE_LABELS = {"matching": "照合待ち", "triage": "医師確認待ち", "callback": "折り返し待ち",
                 "phone_done": "電話完結", "dispatch": "往診へ", "withdrawn": "取下げ"}


def _stamp(value):
    if type(value) is not str or not STAMP.fullmatch(value):
        raise ValueError
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError
    return value


def _transitions(module):
    return module.transitions["clinic.request"]


def _row(db, request_id):
    row = db.execute("SELECT * FROM clinic_requests WHERE request_id=?", (request_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _require_version(row, expected_version):
    if expected_version != row["version"]:
        raise Conflict("version_conflict")


def _require_physician(db, actor, registry):
    """電話完結の判断と往診への転換は医師だけが確定する。緊急度や医学的な要否はここで決めない。"""
    require_actor(db, actor)
    needed = registry.done_requires.get("clinic.house_call") or ("core.physician",)
    if not set(qualifications(db, actor)) & set(needed):
        raise ValueError("not_qualified")


def _clean(values):
    bad = []
    source = values.get("source")
    if source not in SOURCES:
        bad.append("source")
    source_ref = values.get("source_ref") or ""
    if type(source_ref) is not str or len(source_ref) > 200:
        bad.append("source_ref")
    for key in ("occurred_at", "received_at"):
        try:
            _stamp(values.get(key))
        except (ValueError, TypeError):
            bad.append(key)
    requester = values.get("requester")
    if type(requester) is not str or not 1 <= len(requester.strip()) <= 100:
        bad.append("requester")
    reason = values.get("reason")
    if type(reason) is not str or not 1 <= len(reason.strip()) <= 500:
        bad.append("reason")
    patient_hint = values.get("patient_hint") or ""
    if type(patient_hint) is not str or len(patient_hint) > 100:
        bad.append("patient_hint")
    next_action = values.get("next_action") or ""
    if type(next_action) is not str or len(next_action) > 200:
        bad.append("next_action")
    assignee_id = values.get("assignee_id")
    if assignee_id is not None and type(assignee_id) is not int:
        bad.append("assignee_id")
    contact_id = values.get("contact_id")
    if contact_id is not None and type(contact_id) is not int:
        bad.append("contact_id")
    deadline = values.get("deadline") or ""
    if deadline:
        try:
            _stamp(deadline)
        except (ValueError, TypeError):
            bad.append("deadline")
    patient_id = values.get("patient_id")
    if patient_id is not None and type(patient_id) is not int:
        bad.append("patient_id")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return {"source": source, "source_ref": source_ref, "occurred_at": values["occurred_at"],
            "received_at": values["received_at"], "requester": requester.strip(), "reason": reason.strip(),
            "patient_hint": patient_hint.strip(), "next_action": next_action, "deadline": deadline,
            "patient_id": patient_id, "assignee_id": assignee_id, "contact_id": contact_id}


def create_tx(db, registry, values, *, actor):
    """受付の記録。患者が明示されなければ照合待ちで、名前や部屋からの自動紐付けはしない。"""
    if not db.in_transaction:
        raise RuntimeError("request write outside transaction")
    require_actor(db, actor)
    cleaned = _clean(values or {})
    patient_id = cleaned.pop("patient_id")
    assignee_id = cleaned.pop("assignee_id")
    if assignee_id is not None and not db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee_id,)).fetchone():
        raise records.InvalidFields(["assignee_id"])
    contact_id = cleaned.pop("contact_id")
    if contact_id is not None and not db.execute(
            "SELECT 1 FROM contact_logs WHERE contact_id=?", (contact_id,)).fetchone():
        raise records.InvalidFields(["contact_id"])
    if patient_id is not None and not db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone():
        raise ValueError("not_found")
    state = "triage" if patient_id is not None else "matching"
    now = time.time()
    request_id = db.execute(
        "INSERT INTO clinic_requests(patient_id,patient_hint,state,source,source_ref,occurred_at,received_at,"
        "requester,reason,assignee_id,next_action,deadline,contact_id,created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (patient_id, cleaned["patient_hint"], state, cleaned["source"], cleaned["source_ref"],
         cleaned["occurred_at"], cleaned["received_at"], cleaned["requester"], cleaned["reason"],
         assignee_id, cleaned["next_action"], cleaned["deadline"], contact_id, actor, now, now)).lastrowid
    saved = _row(db, request_id)
    audit(db, actor, "clinic.request.create", request_id, None, saved)
    return saved


def _change(db, registry, request_id, expected_version, actor, *, target=None, updates=None, verb):
    row = _row(db, request_id)
    _require_version(row, expected_version)
    if target is not None and not homecare_states.allows(_transitions(_module(registry)), row["state"], target):
        raise Conflict("state_conflict")
    now = time.time()
    sets, params = [], []
    for key, value in (updates or {}).items():
        sets.append(f"{key}=?")
        params.append(value)
    if target is not None:
        sets.append("state=?")
        params.append(target)
    db.execute(f"UPDATE clinic_requests SET {','.join(sets)},version=version+1,updated_at=? WHERE request_id=?",
               (*params, now, request_id))
    after = _row(db, request_id)
    audit(db, actor, verb, request_id, row, after)
    return after


def _module(registry):
    return registry.module("clinic")


def match_tx(db, registry, request_id, patient_id, *, expected_version, actor):
    """照合待ちの要請に患者を人が結ぶ。自動紐付けはしない。"""
    require_actor(db, actor)
    if type(patient_id) is not int or not db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone():
        raise ValueError("not_found")
    return _change(db, registry, request_id, expected_version, actor, target="triage",
                   updates={"patient_id": patient_id}, verb="clinic.request.match")


def assign_tx(db, registry, request_id, values, *, expected_version, actor):
    """担当・次の対応・期限の引継ぎ編集。担当交代は版を上げて監査に残る。"""
    require_actor(db, actor)
    row = _row(db, request_id)
    if row["state"] in TERMINAL:
        raise Conflict("state_conflict")
    updates = {}
    if "assignee_id" in values:
        assignee = values["assignee_id"]
        if assignee is not None and (type(assignee) is not int or not db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone()):
            raise records.InvalidFields(["assignee_id"])
        updates["assignee_id"] = assignee
    for key, limit in (("next_action", 200),):
        if key in values:
            value = values[key] or ""
            if type(value) is not str or len(value) > limit:
                raise records.InvalidFields([key])
            updates[key] = value
    if "deadline" in values:
        deadline = values["deadline"] or ""
        if deadline:
            try:
                _stamp(deadline)
            except (ValueError, TypeError):
                raise records.InvalidFields(["deadline"]) from None
        updates["deadline"] = deadline
    if "contact_id" in values:
        contact_id = values["contact_id"]
        if contact_id is not None and (type(contact_id) is not int or not db.execute(
                "SELECT 1 FROM contact_logs WHERE contact_id=?", (contact_id,)).fetchone()):
            raise records.InvalidFields(["contact_id"])
        updates["contact_id"] = contact_id
    if not updates:
        raise records.InvalidFields(["values"])
    return _change(db, registry, request_id, expected_version, actor, updates=updates, verb="clinic.request.assign")


def decide_tx(db, registry, request_id, decision, *, expected_version, actor):
    """医師の確定: 折返し待ちへ・電話完結・取下げ。判断しない自動遷移はない。"""
    _require_physician(db, actor, registry)
    targets = {"callback": "callback", "phone_done": "phone_done", "withdrawn": "withdrawn"}
    if decision not in targets:
        raise records.InvalidFields(["decision"])
    return _change(db, registry, request_id, expected_version, actor, target=targets[decision],
                   verb=f"clinic.request.{decision}")


def dispatch_tx(db, registry, request_id, visit_values, *, expected_version, actor):
    """人が往診を選んだ時だけ、要請と clinic.house_call を同じ操作で原子的に結ぶ。

    訪問は予定でも完了でも登録でき、完了なら実施者と実時刻は訪問の行が持つ。完了の資格と担当の
    照合は訪問の書込みそのものが行う（#2007）。再送は書込み要求の冪等で同じ結果に戻す。
    """
    _require_physician(db, actor, registry)
    row = _row(db, request_id)
    if row["patient_id"] is None:
        raise Conflict("state_conflict")  # 照合待ちのまま往診へは進めない
    values = dict(visit_values or {})
    values["patient_id"] = row["patient_id"]
    values["kind"] = "clinic.house_call"
    visit = visits.create_tx(db, registry, values, actor=actor)
    return _change(db, registry, request_id, expected_version, actor, target="dispatch",
                   updates={"visit_id": visit["visit_id"]}, verb="clinic.request.dispatch"), visit


def _effective(db, row):
    """読取り時の実効の状態: 往診へ進んだ要請は、結んだ訪問の完了で visited、中止なら引き続き未処理。"""
    if row["state"] != "dispatch" or row["visit_id"] is None:
        return row["state"], None
    visit = db.execute("SELECT status FROM visits WHERE visit_id=?", (row["visit_id"],)).fetchone()
    if visit is None:
        return row["state"], None
    if visit["status"] == "done":
        return "visited", None
    if visit["status"] == "cancelled":
        return "dispatch", "visit_cancelled"
    return "dispatch", None


def _minutes_between(first, second):
    try:
        a = datetime.datetime.strptime(first, "%Y-%m-%dT%H:%M")
        b = datetime.datetime.strptime(second, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return None
    return max(0, int((b - a).total_seconds() // 60))


def _present(db, row, *, now_stamp):
    effective, flag = _effective(db, row)
    item = {**row, "effective_state": effective, "state_label": _STATE_LABELS[effective] if effective in _STATE_LABELS else "完了",
            "elapsed_minutes": _minutes_between(row["received_at"], now_stamp)}
    if effective == "visited":
        item["state_label"] = "往診済み"
    if flag:
        item["visit_cancelled"] = True
    names = db.execute("SELECT name FROM staff WHERE staff_id=?", (row["assignee_id"],)).fetchone() \
        if row["assignee_id"] is not None else None
    item["assignee_name"] = names["name"] if names else ""
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (row["patient_id"],)).fetchone() \
        if row["patient_id"] is not None else None
    item["patient_name"] = patient["name"] if patient else ""
    return item


def is_open(db, row):
    effective, _flag = _effective(db, row)
    return effective in OPEN or effective == "dispatch"


def list_requests(db, *, patient_id=None, open_only=False, now_stamp=None):
    """要請の一覧。翌朝の引継ぎは open_only で、担当・経過時間・次の一手をそろえて返す。"""
    now_stamp = now_stamp or datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
    sql = "SELECT * FROM clinic_requests"
    params = []
    if patient_id is not None:
        sql += " WHERE patient_id=?"
        params.append(patient_id)
    rows = [_present(db, dict(row), now_stamp=now_stamp)
            for row in db.execute(sql + " ORDER BY received_at,request_id", params)]
    if open_only:
        rows = [row for row in rows if is_open(db, row)]
    return rows


def detail(db, request_id, *, now_stamp=None):
    now_stamp = now_stamp or datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
    return _present(db, _row(db, request_id), now_stamp=now_stamp)
