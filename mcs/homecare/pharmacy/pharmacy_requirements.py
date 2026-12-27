"""算定要件の確認の補助（#442）。点数の計算・算定の可否の決定はしない。事実と「要確認」だけを出す。"""
from __future__ import annotations

import re
import unicodedata

import homecare_locations as locations
import homecare_records as records
from homecare_store import Conflict, audit
import pharmacy_count_exceptions as exceptions
import pharmacy_counting as counting
import pharmacy_visit_limits as limits

ROAD_LIMIT_KM = 16.0
_CHECK_NEAR = 0.85  # 上限に近い、の目安

_WIDTH_DIGITS = str.maketrans("０１２３４５６７８９Ａ-Ｚａ-ｚ", "0123456789A-Za-z")
_ROOM = re.compile(r"(\d+(号室|室|階|F)|[A-Za-z]?\d+[-−–]\d+.*)$")


def normalize_address(text):
    """Width-folded, whitespace-free address with the room part cut — a same-building candidate key.

    Never a proof of one building: a name or room number can differ while the building is one, and the
    ledger says so only through a human confirmation row."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", text).translate(_WIDTH_DIGITS)
    folded = re.sub(r"[\s　]", "", folded)
    match = _ROOM.search(folded)
    if match:
        folded = folded[:match.start()] or folded
    return folded


def building_candidates(db, patient_id, *, patients=None):
    """Other active patients whose normalized address matches — possibilities, never a decision.

    ``patients`` limits the candidates to those patients (None includes all, empty none) (#1206)."""
    row = db.execute("SELECT address FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    key = normalize_address(row["address"])
    if not key:
        return []
    out = []
    for other in db.execute(
            "SELECT p.patient_id,p.name,p.address,c.same_building,c.version,c.confirmed_at FROM patients p "
            "LEFT JOIN pharmacy_building_confirmations c ON c.patient_a=MIN(p.patient_id,?) AND c.patient_b=MAX(p.patient_id,?) "
            "WHERE p.patient_id!=? AND p.status='active' ORDER BY p.name,p.patient_id", (patient_id,) * 3):
        if normalize_address(other["address"]) == key and (patients is None or other["patient_id"] in patients):
            out.append({"patient_id": other["patient_id"], "name": other["name"],
                        "confirmed": None if other["same_building"] is None else bool(other["same_building"]),
                        "confirmation_version": other["version"], "confirmed_at": other["confirmed_at"]})
    return out


def building_pair(db, patient_id, other_id):
    """Read only the selected pair's identities and addresses for the review, in display order."""
    people = {row["patient_id"]: dict(row) for row in db.execute(
        "SELECT patient_id,name,address,version,status FROM patients WHERE patient_id IN (?,?)", (patient_id, other_id))}
    if len(people) != 2 or people[other_id]["status"] != "active":
        raise Conflict("version_conflict")
    key = normalize_address(people[patient_id]["address"])
    if not key or normalize_address(people[other_id]["address"]) != key:
        raise Conflict("version_conflict")
    a, b = sorted(people)
    answer = db.execute(
        "SELECT note,version FROM pharmacy_building_confirmations WHERE patient_a=? AND patient_b=?", (a, b)).fetchone()
    return {"patient": people[patient_id], "other": people[other_id], "note": answer["note"] if answer else "",
            "version": answer["version"] if answer else 0}


def confirm_building_tx(db, patient_a, patient_b, same_building, note, *, actor, expected_version=None,
                        expected_patient_versions=None):
    """A human's answer to a same-building possibility; only people decide, and the decision can change."""
    if not db.in_transaction:
        raise RuntimeError("requirement write outside transaction")
    import datetime
    if type(same_building) is not bool:
        raise records.InvalidFields(["same_building"])
    if expected_patient_versions is not None:
        if not isinstance(expected_patient_versions, list) or len(expected_patient_versions) != 2 or any(
                type(value) is not int for value in expected_patient_versions) or type(expected_version) is not int:
            raise records.InvalidFields(["expected_patient_versions"])
        pair = building_pair(db, patient_a, patient_b)
        if expected_patient_versions != [pair["patient"]["version"], pair["other"]["version"]]:
            raise Conflict("version_conflict")
    a, b = sorted((patient_a, patient_b))
    if a == b or not db.execute("SELECT 1 FROM patients WHERE patient_id=?", (a,)).fetchone() \
            or not db.execute("SELECT 1 FROM patients WHERE patient_id=?", (b,)).fetchone():
        raise ValueError("not_found")
    note = note or ""
    if not isinstance(note, str) or len(note) > 200:
        raise records.InvalidFields(["note"])
    existing = db.execute(
        "SELECT confirmation_id, version FROM pharmacy_building_confirmations WHERE patient_a=? AND patient_b=?",
        (a, b)).fetchone()
    stored = existing["version"] if existing else 0
    if expected_version is not None and expected_version != stored:
        raise Conflict("version_conflict")
    now = datetime.datetime.now().isoformat(timespec="seconds")
    if existing:
        db.execute("UPDATE pharmacy_building_confirmations SET same_building=?,note=?,confirmed_by=?,"
                   "confirmed_at=?,version=version+1 WHERE confirmation_id=?",
                   (int(same_building), note, actor, now, existing["confirmation_id"]))
    else:
        db.execute("INSERT INTO pharmacy_building_confirmations(patient_a,patient_b,same_building,note,"
                   "confirmed_by,confirmed_at) VALUES(?,?,?,?,?,?)", (a, b, int(same_building), note, actor, now))
    audit(db, actor, "building.confirm", a, None, {"patient_b": b, "same_building": same_building})


def distance_km(db, patient_id, office):
    """Straight-line kilometres patient↔office when both positions exist, else None (未取得).

    Straight line understates the road; the 16km check stays a human confirmation either way."""
    if office is None or not locations.valid_coordinates(*office):
        return None
    point = locations.patient_point(db, patient_id)
    if point is None:
        return None
    lon, lat = point
    return round(locations.distance_km((lat, lon), office), 2)


def check(db, registry, patient_id, month, *, patients=None):
    """The confirmation items of one patient for one month — facts and cautions, never a billing decision."""
    import pharmacy_module
    decl = pharmacy_module.MODULE
    if not records.calendar_month(month) or not records.calendar_date(f"{month}-01"):
        raise records.InvalidFields(["month"])
    counts = counting.month_counts(db, decl, patient_id, month)
    monthly = counts["groups"].get("pharmacy.monthly", 0)
    import datetime
    first = datetime.date.fromisoformat(f"{month}-01")
    staff_week = counting.staff_week_counts(db, decl, records.week_start(first, decl.week_first_day))
    has_exception = bool(exceptions.for_patient(db, patient_id, day=first.isoformat()))
    items = []
    # For a mid-month change, the first visit over the applicable limit remains reviewable.
    rule = limits.applicable("month", first.isoformat(), exception=has_exception)
    if monthly:
        kinds = decl.visit_counting["pharmacy.monthly"]
        for number, row in enumerate(db.execute(
                f"SELECT v.visit_date,{limits.VISIT_FACTS} FROM visits v WHERE v.patient_id=? AND v.status='done' "
                f"AND v.visit_date>=? AND v.visit_date<? AND v.kind IN ({','.join('?' for _ in kinds)}) "
                "ORDER BY v.visit_date,v.visit_id", (patient_id, first.isoformat(), f"{month}-32", *kinds)), 1):
            rule = limits.applicable("month", row["visit_date"], exception=bool(row["has_exception"]))
            if number > rule.value:
                break
    monthly_limit = rule.value
    if monthly > monthly_limit:
        items.append({"code": "monthly_over", "level": "confirm",
                      "label": f"月の回数が目安（{monthly_limit}回）を超えています。理由の記録を確かめてください"})
    elif monthly >= monthly_limit * _CHECK_NEAR:
        items.append({"code": "monthly_near", "level": "note", "label": "月の回数が目安に近づいています"})
    if not rule.exception and monthly > monthly_limit:
        items.append({"code": "over_without_reason", "level": "confirm",
                      "label": "訪問日に有効な回数の例外がなく、月の目安を超えています"})
    filing = filing_state(db, registry)
    if not filing["filed"]:
        items.append({"code": "filing_missing", "level": "confirm", "label": "届出済みの記録がありません。届出の状況を確認してください"})
    candidates = building_candidates(db, patient_id, patients=patients)
    unconfirmed = [c for c in candidates if c["confirmed"] is None]
    if unconfirmed:
        items.append({"code": "building_unconfirmed", "level": "note",
                      "label": f"同一建物の可能性がある患者が{len(unconfirmed)}人います。確かめは人が行います",
                      "candidates": unconfirmed})
    import homecare_settings as settings
    office = settings.office_coordinates(db, registry)
    distance = distance_km(db, patient_id, office)
    if distance is None:
        distance_status = "unknown"
    elif distance >= ROAD_LIMIT_KM:
        items.append({"code": "distance_over", "level": "confirm",
                      "label": "薬局からの直線距離が16km以上です。道路距離と特別な事情を人が確かめてください"})
        distance_status = "over"
    elif distance >= ROAD_LIMIT_KM * _CHECK_NEAR:
        items.append({"code": "distance_near", "level": "note", "label": "薬局からの距離が16kmに近づいています"})
        distance_status = "near"
    else:
        distance_status = "within"
    return {"patient_id": patient_id, "month": month, "monthly_count": monthly,
            "monthly_criterion": rule.evidence(), "per_kind": counts["per_kind"], "monthly_kinds": list(decl.visit_counting["pharmacy.monthly"]),
            "staff_week": staff_week, "has_count_exception": has_exception,
            "filing": filing, "building_candidates": candidates,
            "office_coordinates_configured": office is not None,
            "distance_km": distance, "distance_status": distance_status, "items": items,
            "note": "確認の補助です。算定の可否・点数の計算はしません"}


def filing_state(db, registry):
    """The office's filing record — the paper itself is never stored, only the facts about it."""
    import homecare_settings as settings
    values = settings.read(db, registry, module="pharmacy")["settings"]
    def _v(key):
        row = values.get(key)
        return row.get("value") if isinstance(row, dict) else row
    filed = bool(_v("pharmacy.filing.filed"))
    return {"filed": filed, "filed_on": _v("pharmacy.filing.filed_on") or "",
            "destination": _v("pharmacy.filing.destination") or "",
            "reviewed_on": _v("pharmacy.filing.reviewed_on") or "",
            "needs_review": filed and not (_v("pharmacy.filing.reviewed_on") or "")}
