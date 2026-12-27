"""選んだ日の生活と処方。発行日を服用開始日、食事を時刻に置き換えない。"""
import homecare_links
import homecare_records as records
import homecare_visits
import pharmacy_drug_timeline as timeline
import pharmacy_life
import pharmacy_prescriptions as prescriptions
import pharmacy_usage_master as usage

_SCENES = {"morning": "breakfast", "noon": "lunch", "evening": "dinner", "bedtime": "bedtime", "waking": "waking"}


def _slots(line, period):
    """Follow rxDoseSlots for structured times. Keep a course with an uncertain start off the daily schedule."""
    direction = line.get("direction") or {}
    if line.get("unreadable_direction"):
        return [], "用法を読み取れません"
    if line["line_kind"] == "prn":
        return ["prn"], "頓用"
    if line["line_kind"] != "regular" or direction and direction["form"] != "1":
        return [], "定時の内服以外"
    if (line["interval_days"] or 0) > 1 or any(s["kind"] == "3" for s in direction.get("supplements", [])):
        return [], "隔日・間隔指定"
    if (line.get("dosage") or {}).get("portions"):
        return [], "不均等量"
    if not line["started_on"]:
        return [], "開始日不明"
    if period["mark"] != "period":
        return [], "対象期間未確認"
    slots = line["timings"] if direction or line["usage_read"] == "manual" else None
    if not slots and direction.get("code") != usage.DUMMY_CODE:
        entry = usage.direction_masters([line]).get(direction.get("code"))
        if entry and (not entry["forms"] or direction["form"] in entry["forms"]):
            slots = entry["timings"]
            if not slots or entry["per_day"] != len(slots):
                slots = None
    if (not slots or not all(s in _SCENES for s in slots) or len(set(slots)) != len(slots)
            or line["per_day"] not in (None, len(slots))):
        return [], "服用時点未確認"
    return slots, ""


def _orders(db, patient, day):
    ids = [r[0] for r in db.execute(f"""SELECT prescription_id FROM pharmacy_prescriptions
        WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND issued_on<=?""", (patient, day))]
    for rx in prescriptions.courses_by_id(db, ids, positions=True).values():
        for line in rx["lines"]:
            period = timeline._item(line, rx)
            start = line["started_on"]
            end = line["ended_on"] or (period["end"] if start else None)
            if (start and start > day) or (end and end < day):
                continue
            slots, reason = _slots(line, period)
            for slot in slots or ["unknown"]:
                yield dict(prescription_id=rx["prescription_id"], prescription_version=rx["version"],
                           position=line["position"], issued_on=rx["issued_on"], institution=rx["institution"],
                           day=day, timing=slot, scene=_SCENES.get(slot, slot), reason=reason, start=start, end=end,
                           drug_key=period["drug_key"], **{k: line[k] for k in (
                               "drug_name", "drug_code", "code_system", "usage", "dose", "dosage", "direction")})


def compare(db, patient, day, ctx):
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    schedule = pharmacy_life.schedule(db, patient, day)
    rules = schedule["items"]
    for rule in rules:
        if rule["time_band"] in ("irregular", "unknown") or rule["conflict"] or rule["stale"]:
            rule["unconfirmed"] = True
        if rule["unconfirmed"]:
            rule.update(supporter="", supporter_id=None, at_time="")
    items = list(_orders(db, patient, day))
    for row in items:
        matches = [r for r in rules if r["scene"] == row["scene"]]
        row.update(rules=matches, unconfirmed=not matches or any(r["unconfirmed"] for r in matches))
    return dict(patient_id=patient, day=day, items=items, rules=rules, exceptions=schedule["exceptions"])


def read(db, params, ctx):
    return compare(db, records.record_id(params.get("patient")), params.get("day", homecare_visits.site_today()), ctx)
