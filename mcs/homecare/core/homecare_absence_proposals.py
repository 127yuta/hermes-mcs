"""入院の予告（候補）と確定の不在期間の分離（#568）。

予告は候補で、確定前は配達停止・訪問取消・退去・巡回の対象外に反映しない。延期はその候補だけを
更新し、撤回しても訪問や調剤は自動で取消されない。採用のときだけ確定の不在期間（patient_absences）
を作り、そこから先は不在期間の既存の扱い（巡回の対象外・明示の取消）に従う。
過去の履歴は比較の資料で、候補の採用は人が決める。"""
from __future__ import annotations

import time

import homecare_absences as absences
import homecare_store
from homecare_fields import InvalidFields

KINDS = ("hospital", "overnight", "short_stay", "pause")


def _proposal(db, proposal_id):
    row = db.execute("SELECT * FROM absence_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _check_version(row, expected_version):
    if expected_version is not None and row["version"] != expected_version:
        raise homecare_store.Conflict("stale_version")


def propose(db, patient_id, values, *, actor):
    """予告を1つ候補として登録する。確定の期間ではない。"""
    values = values or {}
    kind = values.get("kind")
    planned_start = values.get("planned_start")
    if kind not in KINDS or not planned_start:
        raise InvalidFields(["kind", "planned_start"])
    cursor = db.execute(
        "INSERT INTO absence_proposals(patient_id, kind, planned_start, planned_end, note, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (patient_id, kind, planned_start, values.get("planned_end") or None,
         str(values.get("note") or "")[:200], time.time(), time.time()))
    return {"proposal_id": cursor.lastrowid}


def postpone(db, proposal_id, values, *, expected_version, actor):
    """延期はその候補だけを更新する。同室者や別の入院回に影響しない。"""
    row = _proposal(db, proposal_id)
    _check_version(row, expected_version)
    if row["status"] in ("adopted", "withdrawn"):
        raise homecare_store.Conflict("proposal_closed")
    start = values.get("planned_start") or row["planned_start"]
    end = values.get("planned_end") if "planned_end" in values else row["planned_end"]
    db.execute("UPDATE absence_proposals SET planned_start=?, planned_end=?, status='postponed',"
               " version=version+1, updated_at=? WHERE proposal_id=?",
               (start, end, time.time(), proposal_id))
    return {"proposal_id": proposal_id, "planned_start": start, "planned_end": end}


def withdraw(db, proposal_id, *, expected_version, actor):
    """撤回。訪問や調剤は自動で取消されない——取消は既存の明示操作。"""
    row = _proposal(db, proposal_id)
    _check_version(row, expected_version)
    if row["status"] in ("adopted", "withdrawn"):
        raise homecare_store.Conflict("proposal_closed")
    db.execute("UPDATE absence_proposals SET status='withdrawn', version=version+1, updated_at=?"
               " WHERE proposal_id=?", (time.time(), proposal_id))
    return {"proposal_id": proposal_id, "status": "withdrawn",
            "note": "撤回しても訪問・調剤は自動で取消されません。"}


def adopt(db, proposal_id, *, expected_version, actor):
    """採用: 確定の不在期間を作る。確定してから不在の既存の扱いが始まる。"""
    row = _proposal(db, proposal_id)
    _check_version(row, expected_version)
    if row["status"] in ("adopted", "withdrawn"):
        raise homecare_store.Conflict("proposal_closed")
    created = absences.create(db, {"patient_id": row["patient_id"], "kind": row["kind"],
                                   "started_on": row["planned_start"], "ended_on": row["planned_end"],
                                   "note": row["note"]}, actor=actor)
    db.execute("UPDATE absence_proposals SET status='adopted', absence_id=?, version=version+1, updated_at=?"
               " WHERE proposal_id=?", (created["absence_id"], time.time(), proposal_id))
    return {"proposal_id": proposal_id, "status": "adopted", "absence_id": created["absence_id"]}


def of_patient(db, patient_id):
    rows = db.execute("SELECT * FROM absence_proposals WHERE patient_id=? ORDER BY proposal_id",
                      (patient_id,)).fetchall()
    return {"items": [dict(row) for row in rows],
            "note": "候補は確定の期間ではありません。配達停止・訪問取消・退去には反映しません。"}
