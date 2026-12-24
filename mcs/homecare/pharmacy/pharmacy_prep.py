"""患者ごとの調剤方法を処方と独立した版で保つ。"""
from __future__ import annotations

from datetime import datetime
import json
import time

from homecare_records import InvalidFields, calendar_date, get, require_actor, text_field, unknown_fields
from homecare_store import Conflict, audit, transaction
import pharmacy_rp as rp
import pharmacy_rx_products as products
from site_time import JST


def _rows(values, key, fields, limit):
    rows = values.get(key, [])
    if (not isinstance(rows, list) or len(rows) > limit
            or any(not isinstance(row, dict) or unknown_fields(row, fields) for row in rows)):
        raise InvalidFields([key])
    return rows


def _clean(values):
    if not isinstance(values, dict) or unknown_fields(values, ("packs", "crush_all", "drugs", "holder", "print", "note")):
        raise InvalidFields(["values"])
    bad, packs, drugs = [], [], []
    for pack in _rows(values, "packs", ("label", "timings"), rp.MAX_GROUPS):
        timings = rp.clean_timings(pack.get("timings", []), bad)
        packs.append({"label": text_field(pack, bad, "label", 20), "timings": timings})
    fields = ("code_system", "drug_code", "drug_name", "kind", "reason", "note")
    seen = set()
    for drug in _rows(values, "drugs", fields, 180):
        system, code = drug.get("code_system"), drug.get("drug_code")
        kind = drug.get("kind")
        if (not products.valid_product_code(system, code) or kind not in ("exclude", "separate", "crush")
                or (system, code, kind) in seen):
            raise InvalidFields(["drugs"])
        seen.add((system, code, kind))
        reason = text_field(drug, bad, "reason", 100, required=True)
        if kind == "exclude" and reason not in rp.PACK_EXCLUSIONS:
            bad.append("reason")
        drugs.append({"code_system": system, "drug_code": code, "kind": kind, "reason": reason,
                      "drug_name": text_field(drug, bad, "drug_name", 180, required=True),
                      "note": text_field(drug, bad, "note", 100, required=kind == "exclude" and reason == "other")})
    holder, printing, crush = values.get("holder", ""), values.get("print", []), values.get("crush_all", False)
    if (holder not in ("", "カレンダー", "BOX") or type(crush) is not bool or not isinstance(printing, list)
            or any(item not in ("氏名", "日付", "時点", "薬名") for item in printing) or len(set(printing)) != len(printing)):
        bad.append("values")
    note = text_field(values, bad, "note", 100)
    if bad:
        raise InvalidFields(bad)
    return {"packs": packs, "drugs": drugs, "holder": holder, "crush_all": crush, "print": printing, "note": note}


def defaults(db, patient_id, limit=20):
    get(db, "patient", patient_id)
    rows = db.execute("SELECT revision,effective_on,reason,values_json FROM pharmacy_patient_prep_defaults "
                      "WHERE patient_id=? ORDER BY revision DESC LIMIT ?", (patient_id, limit))
    return [{"revision": row["revision"], "effective_on": row["effective_on"], "reason": row["reason"],
             "values": json.loads(row["values_json"])} for row in rows]


def save(db, patient_id, body, *, actor):
    with transaction(db):
        require_actor(db, actor)
        if unknown_fields(body, ("actor", "patient", "expected_revision", "effective_on", "reason", "values")):
            raise InvalidFields(["values"])
        previous = next(iter(defaults(db, patient_id, 1)), None)
        revision = previous["revision"] if previous else 0
        if type(body.get("expected_revision")) is not int or body["expected_revision"] != revision:
            raise Conflict("version_conflict")
        day = body.get("effective_on")
        if (not calendar_date(day) or day > datetime.now(JST).date().isoformat()
                or previous and day < previous["effective_on"]):
            raise InvalidFields(["effective_on"])
        bad = []
        reason = text_field(body, bad, "reason", 200, required=bool(previous))
        if bad:
            raise InvalidFields(bad)
        values = _clean(body.get("values"))
        key = db.execute("INSERT INTO pharmacy_patient_prep_defaults "
                         "(patient_id,revision,effective_on,reason,values_json,actor_staff_id,at) VALUES (?,?,?,?,?,?,?)",
                         (patient_id, revision + 1, day, reason, json.dumps(values, ensure_ascii=False),
                          actor, time.time())).lastrowid
        record = {"patient_id": patient_id, "revision": revision + 1, "effective_on": day,
                  "reason": reason, "values": values}
        audit(db, actor, "pharmacy.prep-default.save", key, None, record)
        return record
