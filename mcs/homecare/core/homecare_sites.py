"""拠点（店舗）の台帳（#657）。

拠点を1つも登録していない台帳は今までどおりに動く——絞り込みは拠点があるときだけ意味を持つ。
職員の所属は複数可で、患者の担当拠点は1つ。空（未所属）は事業所全体のまま。廃止は行を消さず
active を落とし、所属は残る（過去の記録の読み替えを変えない）。"""
from __future__ import annotations

import time

from homecare_fields import InvalidFields


def create(db, values, *, actor):
    values = values or {}
    name = str(values.get("name") or "").strip()
    if not name:
        raise InvalidFields(["name"])
    cursor = db.execute("INSERT INTO sites(name, address, note, created_at, updated_at) VALUES(?,?,?,?,?)",
                        (name, str(values.get("address") or "")[:200], str(values.get("note") or "")[:200],
                         time.time(), time.time()))
    return {"site_id": cursor.lastrowid}


def retire(db, site_id, *, actor):
    row = db.execute("SELECT site_id FROM sites WHERE site_id=?", (site_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    db.execute("UPDATE sites SET active=0, version=version+1, updated_at=? WHERE site_id=?", (time.time(), site_id))
    return {"site_id": site_id, "active": 0}


def assign_staff(db, staff_id, site_id, *, actor):
    db.execute("INSERT OR IGNORE INTO staff_sites(staff_id, site_id) VALUES(?,?)", (staff_id, site_id))
    return {"staff_id": staff_id, "site_id": site_id}


def unassign_staff(db, staff_id, site_id, *, actor):
    db.execute("DELETE FROM staff_sites WHERE staff_id=? AND site_id=?", (staff_id, site_id))
    return {"staff_id": staff_id, "site_id": site_id}


def assign_patient(db, patient_id, site_id, *, actor):
    if site_id is None:
        db.execute("DELETE FROM patient_sites WHERE patient_id=?", (patient_id,))
        return {"patient_id": patient_id, "site_id": None}
    db.execute("INSERT INTO patient_sites(patient_id, site_id) VALUES(?,?)"
               " ON CONFLICT(patient_id) DO UPDATE SET site_id=excluded.site_id", (patient_id, site_id))
    return {"patient_id": patient_id, "site_id": site_id}


def listed(db, *, include_retired=False):
    rows = db.execute(
        "SELECT * FROM sites" + ("" if include_retired else " WHERE active=1") + " ORDER BY site_id").fetchall()
    items = []
    for row in rows:
        staff = db.execute("SELECT count(*) FROM staff_sites WHERE site_id=?", (row["site_id"],)).fetchone()[0]
        patients = db.execute("SELECT count(*) FROM patient_sites WHERE site_id=?", (row["site_id"],)).fetchone()[0]
        items.append({"site_id": row["site_id"], "name": row["name"], "address": row["address"],
                      "active": row["active"], "staff": staff, "patients": patients})
    return {"items": items,
            "note": "拠点が1つもなければ、台帳はこれまでどおり事業所全体として動きます。"
                    "未所属の職員・患者は事業所全体のままです。"}


def patient_filter(db, site_id):
    """拠点で絞る患者の集合。None なら絞らない（全患者）。拠点に未所属の患者は含めない——
    拠点のある台帳で「全体」を見るときは site_id=None を使う。"""
    if site_id is None:
        return None
    return {row[0] for row in db.execute("SELECT patient_id FROM patient_sites WHERE site_id=?", (site_id,))}
