"""依頼元ごとの面と挨拶の記録（#723）。

依頼元（事業所）ごとに、関係する患者・依頼の経過・挨拶や説明の記録を1つの読取りで返す。
挨拶の記録は追記だけで、誤りは打ち消しの行で直す。一覧は日数で並べるだけ——順位・点数・
色の評価を付けず、「依頼が減った」などの断定の文を出さない。職員ごとの件数は出さない。"""
from __future__ import annotations

import time

import homecare_store
from homecare_fields import InvalidFields

KINDS = {"greeting": "挨拶", "explanation": "説明", "study": "勉強会", "materials": "資料を渡した", "phone": "電話"}
MAX_NOTE = 200


def _org(db, organization_id):
    row = db.execute("SELECT * FROM organizations WHERE organization_id=?", (organization_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def record(db, organization_id, values, *, actor):
    """挨拶・説明の記録を1つ追記する。自由文は短く限る。"""
    _org(db, organization_id)
    values = values or {}
    kind = values.get("kind")
    on_date = values.get("on_date")
    if kind not in KINDS or not on_date:
        raise InvalidFields(["kind", "on_date"])
    note = str(values.get("note") or "")[:MAX_NOTE]
    contact_id = values.get("contact_id") or None
    if contact_id is not None:
        owned = db.execute("SELECT 1 FROM organization_contacts WHERE contact_id=? AND organization_id=?",
                           (contact_id, organization_id)).fetchone()
        if owned is None:
            raise InvalidFields(["contact_id"])
    cursor = db.execute(
        "INSERT INTO partner_visits(organization_id, contact_id, on_date, kind, note, staff_id, at)"
        " VALUES(?,?,?,?,?,?,?)", (organization_id, contact_id, on_date, kind, note, actor, time.time()))
    return {"partner_visit_id": cursor.lastrowid}


def reverse(db, partner_visit_id, *, actor):
    """誤りは打ち消しの行で直す。元の行は消えず、打ち消しも消せない。"""
    row = db.execute("SELECT * FROM partner_visits WHERE partner_visit_id=?", (partner_visit_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["reverses"] is not None or db.execute(
            "SELECT 1 FROM partner_visits WHERE reverses=?", (partner_visit_id,)).fetchone():
        raise homecare_store.Conflict("already_reversed")
    cursor = db.execute(
        "INSERT INTO partner_visits(organization_id, contact_id, on_date, kind, note, staff_id, at, reverses)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (row["organization_id"], row["contact_id"], row["on_date"], row["kind"],
         "（打ち消し）" + (row["note"] or ""), actor, time.time(), partner_visit_id))
    return {"partner_visit_id": cursor.lastrowid, "reverses": partner_visit_id}


def _active_rows(db, organization_id=None):
    """打ち消されていない行。打ち消し行と打ち消された行の両方を除く。"""
    rows = db.execute(
        "SELECT * FROM partner_visits" + (" WHERE organization_id=?" if organization_id else "")
        + " ORDER BY on_date DESC, partner_visit_id DESC",
        (organization_id,) if organization_id else ()).fetchall()
    reversed_ids = {row["reverses"] for row in rows if row["reverses"] is not None}
    return [row for row in rows if row["reverses"] is None and row["partner_visit_id"] not in reversed_ids]


def overview(db, organization_id, *, today):
    """依頼元ごとの面: 関係する患者・依頼の経過・挨拶の記録。断定の文は付けない。"""
    org = _org(db, organization_id)
    rows = _active_rows(db, organization_id)
    visits = [{"partner_visit_id": row["partner_visit_id"], "on_date": row["on_date"],
               "kind": row["kind"], "kind_label": KINDS[row["kind"]], "note": row["note"],
               "contact_id": row["contact_id"]} for row in rows]
    patients = db.execute(
        "SELECT po.patient_id, p.name, p.status FROM patient_organizations po JOIN patients p"
        " ON p.patient_id = po.patient_id WHERE po.organization_id=?", (organization_id,)).fetchall()
    # 依頼の経過は、依頼の記録の依頼元の名がこの事業所の名と一致するもの（名の一致は人が確かめる）。
    referrals = db.execute(
        "SELECT referral_id, name, referral_date, stage FROM referrals WHERE source_org=?"
        " ORDER BY referral_date DESC", (org["name"],)).fetchall()
    last_referral = referrals[0]["referral_date"] if referrals else None
    last_visit = rows[0]["on_date"] if rows else None
    return {"organization_id": organization_id, "name": org["name"],
            "patients": [{"patient_id": row["patient_id"], "name": row["name"], "status": row["status"]}
                         for row in patients],
            "active_patients": sum(1 for row in patients if row["status"] == "active"),
            "referrals": [{"referral_id": row["referral_id"], "name": row["name"],
                           "referral_date": row["referral_date"], "stage": row["stage"]} for row in referrals],
            "partner_visits": visits,
            "last_referral_date": last_referral, "last_visit_date": last_visit,
            "source_note": "依頼の記録との結びつきは依頼元の名前の一致です。同じ名前の別の事業所がないか人が確かめてください。"}


def listed(db, *, today):
    """依頼元の一覧。日数で並べるだけ。順位・点数・色の評価を付けない。"""
    items = []
    for org in db.execute("SELECT organization_id, name FROM organizations WHERE active=1 ORDER BY name"):
        rows = _active_rows(db, org["organization_id"])
        referrals = db.execute(
            "SELECT max(referral_date) AS last FROM referrals WHERE source_org=?", (org["name"],)).fetchone()
        active = db.execute(
            "SELECT count(*) FROM patient_organizations po JOIN patients p ON p.patient_id=po.patient_id"
            " WHERE po.organization_id=? AND p.status='active'", (org["organization_id"],)).fetchone()[0]
        last_visit = rows[0]["on_date"] if rows else None
        items.append({"organization_id": org["organization_id"], "name": org["name"],
                      "last_referral_date": referrals["last"], "last_visit_date": last_visit,
                      "active_patients": active})
    items.sort(key=lambda item: (item["last_referral_date"] or "0000", item["name"]))
    return {"items": items,
            "note": "日数の並べ替えだけで、順位・点数・評価ではありません。「依頼が減った」とは断定しません。"}
