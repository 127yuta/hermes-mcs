"""指示書の版を看護・薬局などへ伝えた宛先別の記録（#2014）。

一つの改訂について、誰に何を伝え、どの相手から返答が要るかを担当交代後も判別できるようにする。
伝えた版・受領の確認・回答は別の事実で、既読やスタンプ、投稿者の所属だけでは完了しない。
一律に指示書の全文は配らず、相手ごとの必要最小限の要点と期限を診療側が作る。再発行で版が進むと、
その版を伝えた宛先だけが再確認に戻り、無関係な相手はそのまま。返信先不明は保留とし、
中止・担当交代・翌朝の残件は同じ一覧に残る。外部事業所のモジュールを導入せず、実送信はしない。
"""
from __future__ import annotations

import datetime
import re
import time

import homecare_records as records
from homecare_records import require_actor
from homecare_store import Conflict, audit

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _date(value, key, bad, *, required=False):
    if value in (None, ""):
        if required:
            bad.append(key)
        return ""
    if type(value) is not str or not DATE.fullmatch(value):
        bad.append(key)
        return ""
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        bad.append(key)
        return ""
    return value


def _row(db, notice_id):
    row = db.execute("SELECT * FROM clinic_order_notices WHERE notice_id=?", (notice_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _require_version(row, expected_version):
    if expected_version != row["version"]:
        raise Conflict("version_conflict")


def current_version(db, series_id):
    """系列の現行版（確認済みで取消されていない最新）。無ければ 0。"""
    import clinic_orders
    rows = clinic_orders._rows(db, series_id)
    if not rows:
        return 0
    state = clinic_orders.fold(rows)
    return state["current"]["version_no"] if state["current"] else 0


def create_tx(db, registry, values, *, actor):
    """宛先の作成。対象版は作成時の現行版で、用件は相手ごとの必要最小限の要点。実送信はしない。"""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    values = dict(values or {})
    bad = []
    series_id = values.get("series_id")
    if type(series_id) is not int:
        bad.append("series_id")
    patient_id = values.get("patient_id")
    if type(patient_id) is not int or not db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone():
        bad.append("patient_id")
    organization_id = values.get("organization_id")
    if type(organization_id) is not int or not db.execute(
            "SELECT 1 FROM organizations WHERE organization_id=?", (organization_id,)).fetchone():
        bad.append("organization_id")
    contact_id = values.get("contact_id")
    if contact_id is not None and type(contact_id) is not int:
        bad.append("contact_id")
    matter = values.get("matter")
    if type(matter) is not str or not 1 <= len(matter.strip()) <= 200:
        bad.append("matter")
    deadline = _date(values.get("deadline"), "deadline", bad)
    answer_needed = 1 if values.get("answer_needed") is True else 0
    assignee_id = values.get("assignee_id")
    if assignee_id is not None and (type(assignee_id) is not int or not db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee_id,)).fetchone()):
        bad.append("assignee_id")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    version_no = current_version(db, series_id)
    if not version_no:
        raise Conflict("state_conflict")  # 確認済みの版がなければ伝えられない
    now = time.time()
    notice_id = db.execute(
        "INSERT INTO clinic_order_notices(series_id,patient_id,version_no,organization_id,contact_id,matter,deadline,"
        "answer_needed,assignee_id,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (series_id, patient_id, version_no, organization_id, contact_id, matter.strip(), deadline,
         answer_needed, assignee_id, actor, now, now)).lastrowid
    row = _row(db, notice_id)
    audit(db, actor, "clinic.notice.create", notice_id, None, row)
    return row


def record_tx(db, registry, notice_id, values, *, expected_version, actor):
    """伝達・受領の確認・回答を別の事実として記録する。同じ電話で複数用件に答えても選んだ組だけが進む。"""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    row = _row(db, notice_id)
    _require_version(row, expected_version)
    if row["withdrawn_reason"]:
        raise Conflict("state_conflict")
    bad, updates = [], {}
    for fact in ("told_on", "confirmed_on", "answered_on"):
        if fact in values:
            updates[fact] = _date(values.get(fact), fact, bad, required=True)
    if "communication_id" in values:
        communication_id = values["communication_id"]
        if communication_id is not None and (type(communication_id) is not int or not db.execute(
                "SELECT 1 FROM communications WHERE communication_id=?", (communication_id,)).fetchone()):
            bad.append("communication_id")
        else:
            updates["communication_id"] = communication_id
    if "held" in values:
        if values["held"] not in (True, False):
            bad.append("held")
        else:
            updates["held"] = 1 if values["held"] else 0
    if "assignee_id" in values:
        assignee = values["assignee_id"]
        if assignee is not None and (type(assignee) is not int or not db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone()):
            bad.append("assignee_id")
        else:
            updates["assignee_id"] = assignee
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    if not updates:
        raise records.InvalidFields(["values"])
    sets = ",".join(f"{key}=?" for key in updates)
    db.execute(f"UPDATE clinic_order_notices SET {sets},version=version+1,updated_at=? WHERE notice_id=?",
               (*updates.values(), time.time(), notice_id))
    after = _row(db, notice_id)
    audit(db, actor, "clinic.notice.record", notice_id, row, after)
    return after


def carry_tx(db, registry, notice_id, values, *, expected_version, actor):
    """版の進んだ宛先を新しい版へ進める。要点が変わる相手だけ書き換え、無関係な相手は確認状態を保つ。"""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    row = _row(db, notice_id)
    _require_version(row, expected_version)
    if row["withdrawn_reason"]:
        raise Conflict("state_conflict")
    target = current_version(db, row["series_id"])
    if target <= row["version_no"]:
        raise Conflict("state_conflict")
    updates = {"version_no": target}
    if "matter" in values:
        matter = values["matter"]
        if type(matter) is not str or not 1 <= len(matter.strip()) <= 200:
            raise records.InvalidFields(["matter"])
        if matter.strip() != row["matter"]:
            # 要点の変わる相手は確認と回答をやり直す。変わらない相手は事実を保つ。
            updates.update({"matter": matter.strip(), "told_on": "", "confirmed_on": "", "answered_on": "",
                            "communication_id": None})
        else:
            updates["matter"] = matter.strip()
    if "deadline" in values:
        bad = []
        updates["deadline"] = _date(values.get("deadline"), "deadline", bad)
        if bad:
            raise records.InvalidFields(bad)
    db.execute("UPDATE clinic_order_notices SET version_no=?,matter=COALESCE(?,matter),deadline=COALESCE(?,deadline),"
               "told_on=?,confirmed_on=?,answered_on=?,communication_id=?,version=version+1,updated_at=? "
               "WHERE notice_id=?",
               (target, updates.get("matter"), updates.get("deadline"),
                updates.get("told_on", row["told_on"]), updates.get("confirmed_on", row["confirmed_on"]),
                updates.get("answered_on", row["answered_on"]),
                updates.get("communication_id", row["communication_id"]), time.time(), notice_id))
    after = _row(db, notice_id)
    audit(db, actor, "clinic.notice.carry", notice_id, row, after)
    return after


def withdraw_tx(db, registry, notice_id, reason, *, expected_version, actor):
    """中止。行は消さず、翌朝の残件からは外れる。"""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    row = _row(db, notice_id)
    _require_version(row, expected_version)
    if row["withdrawn_reason"]:
        raise Conflict("state_conflict")
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= 200:
        raise records.InvalidFields(["withdrawn_reason"])
    db.execute("UPDATE clinic_order_notices SET withdrawn_reason=?,version=version+1,updated_at=? WHERE notice_id=?",
               (reason, time.time(), notice_id))
    after = _row(db, notice_id)
    audit(db, actor, "clinic.notice.withdraw", notice_id, row, after)
    return after


def reassign_tx(db, registry, notice_id, values, *, expected_version, actor):
    """窓口や担当の変更。旧記録は版の履歴に残り、宛先の安定IDは変えない。"""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    row = _row(db, notice_id)
    _require_version(row, expected_version)
    if row["withdrawn_reason"]:
        raise Conflict("state_conflict")
    updates = {}
    if "contact_id" in values:
        contact_id = values["contact_id"]
        if contact_id is not None and type(contact_id) is not int:
            raise records.InvalidFields(["contact_id"])
        updates["contact_id"] = contact_id
    if "assignee_id" in values:
        assignee = values["assignee_id"]
        if assignee is not None and (type(assignee) is not int or not db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone()):
            raise records.InvalidFields(["assignee_id"])
        updates["assignee_id"] = assignee
    if not updates:
        raise records.InvalidFields(["values"])
    sets = ",".join(f"{key}=?" for key in updates)
    db.execute(f"UPDATE clinic_order_notices SET {sets},version=version+1,updated_at=? WHERE notice_id=?",
               (*updates.values(), time.time(), notice_id))
    after = _row(db, notice_id)
    audit(db, actor, "clinic.notice.reassign", notice_id, row, after)
    return after


def is_open(row):
    """未確認、または回答が要るのに回答が無ければ残件。中止は残件ではない。"""
    if row["withdrawn_reason"]:
        return False
    if not row["confirmed_on"]:
        return True
    return bool(row["answer_needed"]) and not row["answered_on"]


def present(db, row):
    row = dict(row)
    row["open"] = is_open(row)
    row["needs_reconfirm"] = bool(row["open"] and row["version_no"] < current_version(db, row["series_id"]))
    org = db.execute("SELECT name FROM organizations WHERE organization_id=?", (row["organization_id"],)).fetchone()
    row["organization_name"] = org["name"] if org else ""
    staff = db.execute("SELECT name FROM staff WHERE staff_id=?", (row["assignee_id"],)).fetchone() \
        if row["assignee_id"] is not None else None
    row["assignee_name"] = staff["name"] if staff else ""
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (row["patient_id"],)).fetchone()
    row["patient_name"] = patient["name"] if patient else ""
    return row


def list_notices(db, *, patient_id=None, series_id=None, open_only=False):
    sql, params = "SELECT * FROM clinic_order_notices", []
    where = []
    if patient_id is not None:
        where.append("patient_id=?")
        params.append(patient_id)
    if series_id is not None:
        where.append("series_id=?")
        params.append(series_id)
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = [present(db, dict(row)) for row in db.execute(sql + " ORDER BY notice_id", params)]
    if open_only:
        rows = [row for row in rows if row["open"]]
    return rows


def detail(db, notice_id):
    return present(db, _row(db, notice_id))
