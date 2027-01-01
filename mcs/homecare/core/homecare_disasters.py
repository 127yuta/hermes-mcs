"""災害のときに確かめる患者の一覧（#666）。

災害（訓練・本番）ごとに、確かめる患者の一覧と結果（連絡がついた・つかない・訪問した）を持つ。
入院・不在・位置不明の患者は一覧から消さず注記する。連絡がついていないことを安否の結果として
断定しない——「未確認」は結果ではなく、まだ確かめていないことの表示。確認の記録は追記のみで、
変えた経緯は理由つきで残る。地図・区域データがなくても全操作ができる。"""
from __future__ import annotations

import time

import homecare_store
from homecare_fields import InvalidFields

STATUSES = ("reached", "unreachable", "visited")
STATUS_LABELS = {"reached": "連絡がついた", "unreachable": "連絡がつかない", "visited": "訪問した"}
KIND_LABELS = {"drill": "訓練", "actual": "本番"}


def create(db, fields, *, actor):
    name = str(fields.get("name") or "").strip()
    kind = fields.get("kind")
    started_on = fields.get("started_on")
    if not name or len(name) > 60 or kind not in KIND_LABELS or not started_on:
        raise InvalidFields(["name", "kind", "started_on"])
    now = time.time()
    cursor = db.execute(
        "INSERT INTO disasters(name, kind, started_on, created_at, updated_at) VALUES(?,?,?,?,?)",
        (name, kind, started_on, now, now))
    return {"disaster_id": cursor.lastrowid, "version": 1}


def end(db, disaster_id, *, ended_on, expected_version, actor):
    row = db.execute("SELECT * FROM disasters WHERE disaster_id=?", (disaster_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["ended_on"] is not None:
        raise homecare_store.Conflict("disaster_already_ended")
    if int(expected_version) != row["version"]:
        raise homecare_store.Conflict("stale_version")
    db.execute("UPDATE disasters SET ended_on=?, version=version+1, updated_at=? WHERE disaster_id=?",
               (ended_on, time.time(), disaster_id))
    return {"disaster_id": disaster_id, "version": row["version"] + 1}


def record(db, disaster_id, patient_id, status, *, reason, actor):
    """Append one confirmation result. 未確認は記録しない——まだ確かめていない状態が既定。"""
    disaster = db.execute("SELECT * FROM disasters WHERE disaster_id=?", (disaster_id,)).fetchone()
    if disaster is None:
        raise ValueError("not_found")
    if disaster["ended_on"] is not None:
        raise homecare_store.Conflict("disaster_already_ended")
    if status not in STATUSES:
        raise InvalidFields(["status"])
    if not reason or not str(reason).strip():
        raise InvalidFields(["reason"])
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    db.execute(
        "INSERT INTO disaster_check_events(disaster_id, patient_id, status, reason, actor_staff_id, at)"
        " VALUES(?,?,?,?,?,?)",
        (disaster_id, patient_id, status, str(reason).strip()[:200], actor, time.time()))
    return {"disaster_id": disaster_id, "patient_id": patient_id, "status": status}


def _latest_events(db, disaster_id):
    latest = {}
    for row in db.execute(
            "SELECT * FROM disaster_check_events WHERE disaster_id=? ORDER BY at, event_id", (disaster_id,)):
        latest[row["patient_id"]] = dict(row)
    return latest


def _absence_flags(db, patient_ids, on_date):
    """入院・不在の注記（いるのに消えないようにする）。absences テーブルがあれば使う。"""
    flags = {pid: [] for pid in patient_ids}
    try:
        rows = db.execute(
            "SELECT patient_id, kind FROM patient_absences WHERE ? BETWEEN started_on AND COALESCE(ended_on, '9999-12-31')",
            (on_date,)).fetchall()
        kinds = {}
        for row in rows:
            kinds.setdefault(row["patient_id"], set()).add(row["kind"])
        for pid, found in kinds.items():
            if pid in flags:
                if "hospital" in found:
                    flags[pid].append("入院中")
                elif found:
                    flags[pid].append("不在")
    except Exception:
        pass
    return flags


def roster(db, disaster_id, *, tag_ids=None, district=None):
    """確かめる患者の一覧。地図なしで使える。未確認は安否の断定ではない。

    優先の順: 安全の印（safety のタグ）が付いた患者を先に、その中では未確認を先に。
    district は住所・住居の部分一致。tag_ids はいずれかの印が付く患者に絞る。
    """
    disaster = db.execute("SELECT * FROM disasters WHERE disaster_id=?", (disaster_id,)).fetchone()
    if disaster is None:
        raise ValueError("not_found")
    latest = _latest_events(db, disaster_id)
    patients = db.execute(
        "SELECT patient_id, name, address, residence, phone, keyperson_name, keyperson_phone,"
        " preferred_contact, contact_phone, status FROM patients WHERE status != 'ended'").fetchall()
    safety_tags = {}
    for row in db.execute(
            "SELECT pt.patient_id, t.tag_id, t.name FROM patient_tags pt JOIN tags t ON t.tag_id = pt.tag_id"
            " WHERE pt.removed_at IS NULL AND t.active = 1"):
        safety_tags.setdefault(row["patient_id"], []).append({"tag_id": row["tag_id"], "name": row["name"]})
    safety_ids = {row["tag_id"] for row in db.execute(
        "SELECT tag_id FROM tags WHERE category='safety' AND active=1")}
    items = []
    for patient in patients:
        pid = patient["patient_id"]
        tags = safety_tags.get(pid, [])
        if tag_ids and not any(tag["tag_id"] in tag_ids for tag in tags):
            continue
        if district and district not in (patient["address"] or "") and district not in (patient["residence"] or ""):
            continue
        event = latest.get(pid)
        notes = []
        if not (patient["address"] or "").strip():
            notes.append("位置不明")
        contact = patient["contact_phone"] or patient["phone"]
        if patient["preferred_contact"] == "keyperson" and patient["keyperson_phone"]:
            contact = patient["keyperson_phone"]
        items.append({
            "patient_id": pid, "name": patient["name"],
            "safety": any(tag["tag_id"] in safety_ids for tag in tags),
            "tags": [tag["name"] for tag in tags],
            "status": event["status"] if event else "unconfirmed",
            "status_label": STATUS_LABELS.get(event["status"]) if event else "未確認",
            "note": event["reason"] if event else "",
            "checked_at": event["at"] if event else None,
            "contact": contact, "keyperson": patient["keyperson_name"],
            "address": patient["address"] or patient["residence"],
            "annotations": notes,
            "patient_status": patient["status"],
        })
    for pid, flags in _absence_flags(db, [item["patient_id"] for item in items],
                                     disaster["started_on"]).items():
        for item in items:
            if item["patient_id"] == pid:
                item["annotations"] = flags + item["annotations"]
    order = {"unconfirmed": 0, "unreachable": 1, "reached": 2, "visited": 3}
    items.sort(key=lambda item: (not item["safety"], order[item["status"]], item["name"]))
    counts = {"unconfirmed": 0, "reached": 0, "unreachable": 0, "visited": 0}
    for item in items:
        counts[item["status"]] += 1
    return {"disaster_id": disaster_id, "name": disaster["name"], "kind": disaster["kind"],
            "kind_label": KIND_LABELS[disaster["kind"]], "started_on": disaster["started_on"],
            "ended_on": disaster["ended_on"], "items": items, "counts": counts, "total": len(items),
            "unconfirmed_note": "未確認は安否の結果ではありません。まだ確かめていない患者です。"}


def listed(db):
    rows = db.execute("SELECT * FROM disasters ORDER BY started_on DESC, disaster_id DESC").fetchall()
    return [{"disaster_id": row["disaster_id"], "name": row["name"], "kind": row["kind"],
             "kind_label": KIND_LABELS[row["kind"]], "started_on": row["started_on"],
             "ended_on": row["ended_on"], "version": row["version"]} for row in rows]


def history(db, disaster_id, patient_id):
    rows = db.execute(
        "SELECT * FROM disaster_check_events WHERE disaster_id=? AND patient_id=? ORDER BY at, event_id",
        (disaster_id, patient_id)).fetchall()
    return [{"status": row["status"], "status_label": STATUS_LABELS[row["status"]],
             "reason": row["reason"], "actor_staff_id": row["actor_staff_id"], "at": row["at"]}
            for row in rows]
