"""算定要件の確認の補助（#442・#1344・#1345）。点数の計算・算定の可否の決定はしない。事実と「要確認」だけを出す。"""
from __future__ import annotations

import calendar
import datetime
import re
import time
import unicodedata

import homecare_delivered_documents as delivered_docs
import homecare_locations as locations
import homecare_records as records
import homecare_settings as settings
from homecare_store import Conflict, audit
import pharmacy_count_exceptions as exceptions
import pharmacy_counting as counting
import pharmacy_settings
import pharmacy_visit_limits as limits
from snapshot_access import table_exists

ROAD_LIMIT_KM = 16.0
_CHECK_NEAR = 0.85  # 上限に近い、の目安

_WIDTH_DIGITS = str.maketrans("０１２３４５６７８９Ａ-Ｚａ-ｚ", "0123456789A-Za-z")
_ROOM = re.compile(r"(\d+(号室|室|階|F)|[A-Za-z]?\d+[-−–]\d+.*)$")

PHYSICIAN_VISIT_SOURCES = {
    "external_visit": "他事業所の訪問（往診予定）",
    "mcs_post": "MCS の投稿",
    "manual": "手入力",
}
_JOINT_INCOMPATIBLE_KINDS = ("pharmacy.emergency_joint", "pharmacy.transition_initial")
_MULTI_INCOMPATIBLE_KINDS = ("pharmacy.emergency_joint", "pharmacy.transition_initial", "pharmacy.physician_joint")
_CARE_PHARMACY_KINDS = (
    "pharmacy.home_visit", "pharmacy.emergency_visit", "pharmacy.physician_joint",
    "pharmacy.emergency_joint", "pharmacy.multi_staff", "pharmacy.transition_initial",
    "pharmacy.online", "pharmacy.leftover_check",
)
_JOINT_MULTI_FIELDS = (
    "confirmation_kind", "consent_on", "consent_recipient", "zaisokan_confirmed_on",
    "physician_name", "physician_visit_source", "physician_visit_ref",
    "necessity_confirmed_on", "necessity_source", "necessity_reason", "note",
)
_JOINT_MULTI_LIMITS = {
    "consent_recipient": 100,
    "physician_name": 100,
    "physician_visit_ref": 120,
    "necessity_source": 120,
    "necessity_reason": 500,
    "note": 300,
}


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
    """Straight-line kilometres patient↔office when both positions exist, else None.

    Straight line understates the road; the 16km check stays a human confirmation either way."""
    if office is None or not locations.valid_coordinates(*office):
        return None
    point = locations.patient_point(db, patient_id)
    if point is None:
        return None
    lon, lat = point
    return round(locations.distance_km((lat, lon), office), 2)


# ---- #1344: 連絡先と緊急時の注意事項の文書の交付点検・渡し直し候補 ----

def _current_contact_doc_version(db, registry) -> int:
    if registry is not None:
        ver = delivered_docs.current_template_version(db, registry, pharmacy_settings.CONTACT_DOC_KIND)
        if ver > 0:
            return ver
    val = settings.stored_value(db, pharmacy_settings.SETTINGS, pharmacy_settings.CONTACT_DOC_VERSION_KEY)
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 1 else 1


def contact_document_draft(db, registry) -> dict:
    """連絡先文書の下書きに載せる事業所の連絡先情報のみ（職員個人名・個人電話番号は載せない）。"""
    office_name = settings.stored_value(db, settings.CORE_SCHEMA, "core.office.name") or ""
    office_phone = (
        settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.contact_doc.office_phone")
        or settings.stored_value(db, settings.CORE_SCHEMA, "core.office.phone")
        or ""
    )
    emergency_notes = settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.contact_doc.emergency_notes") or ""
    backup_name = settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.cooperation.default_backup_pharmacy_name") or ""
    backup_address = settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.cooperation.default_backup_pharmacy_address") or ""
    backup_phone = settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.cooperation.default_backup_pharmacy_phone") or ""
    return {
        "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
        "template_version": _current_contact_doc_version(db, registry),
        "office_name": office_name,
        "office_phone": office_phone,
        "emergency_notes": emergency_notes,
        "backup_pharmacy_name": backup_name,
        "backup_pharmacy_address": backup_address,
        "backup_pharmacy_phone": backup_phone,
        "note": "文書には事業所の番号のみを記載し、職員個人の氏名や個人電話番号は記載しません。",
    }


def _legacy_contact_delivery(db, patient_id) -> dict | None:
    """旧2か所（計画書の emergency_doc_on・在宅協力薬局の initial_document_delivered）を無欠損互換で読む。"""
    candidates = []
    if table_exists(db, "pharmacy_care_plans"):
        row = db.execute(
            "SELECT MAX(emergency_doc_on) AS day FROM pharmacy_care_plans "
            "WHERE patient_id=? AND emergency_doc_on IS NOT NULL AND emergency_doc_on<>''",
            (patient_id,),
        ).fetchone()
        if row and row["day"]:
            candidates.append({"delivered_on": row["day"], "source": "care_plan", "source_label": "計画書の記録"})
    if table_exists(db, "pharmacy_cooperation_enrollments"):
        row = db.execute(
            "SELECT initial_document_delivered,initial_document_delivered_on FROM pharmacy_cooperation_enrollments "
            "WHERE patient_id=?",
            (patient_id,),
        ).fetchone()
        if row and (row["initial_document_delivered"] or row["initial_document_delivered_on"]):
            candidates.append({
                "delivered_on": row["initial_document_delivered_on"] or "",
                "source": "cooperation",
                "source_label": "在宅協力薬局の登録",
            })
    if not candidates:
        return None
    candidates.sort(key=lambda item: item["delivered_on"], reverse=True)
    best = candidates[0]
    return {
        "delivered_on": best["delivered_on"],
        "template_version": 0,
        "method": "hand",
        "method_label": delivered_docs.METHODS["hand"],
        "recipient": "",
        "source": best["source"],
        "source_label": best["source_label"],
    }


def _has_completed_pharmacy_visit(db, patient_id) -> bool:
    marks = ",".join("?" for _ in _CARE_PHARMACY_KINDS)
    row = db.execute(
        f"SELECT 1 FROM visits WHERE patient_id=? AND status='done' AND kind IN ({marks}) LIMIT 1",
        (patient_id, *_CARE_PHARMACY_KINDS),
    ).fetchone()
    return row is not None


def contact_document_status(db, registry, patient_id) -> dict:
    """連絡先と緊急時の注意事項の文書の交付点検結果。確定・保存は一切止めない。"""
    current_version = _current_contact_doc_version(db, registry)
    latest = None
    if table_exists(db, "delivered_documents"):
        latest = delivered_docs.latest_for_patient(db, patient_id, pharmacy_settings.CONTACT_DOC_KIND)
    legacy = _legacy_contact_delivery(db, patient_id) if latest is None else None
    has_visit = _has_completed_pharmacy_visit(db, patient_id)

    if latest is not None:
        delivered_ver = latest["template_version"]
        if current_version > 0 and delivered_ver < current_version:
            status = "redelivery_candidate"
            label = (
                f"連絡先などの設定が変わっています。新しい版（第{current_version}版）の渡し直し候補です"
                f"（前回の記録: {latest['delivered_on']}・第{delivered_ver}版）"
            )
            level = "confirm"
        else:
            status = "delivered"
            label = f"交付記録あり（{latest['delivered_on']}・第{delivered_ver}版）"
            level = "ok"
        return {
            "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
            "status": status,
            "level": level,
            "label": label,
            "current_version": current_version,
            "delivered_on": latest["delivered_on"],
            "delivered_version": delivered_ver,
            "delivery_id": latest["delivery_id"],
            "method": latest["method"],
            "method_label": delivered_docs.METHODS.get(latest["method"], latest["method"]),
            "recipient": latest["recipient"],
            "source": "delivered_documents",
            "has_completed_visit": has_visit,
        }

    if legacy is not None:
        if current_version > 1:
            status = "redelivery_candidate"
            day_text = f"{legacy['delivered_on']}・" if legacy["delivered_on"] else ""
            label = (
                f"連絡先などの設定が変わっています。新しい版（第{current_version}版）の渡し直し候補です"
                f"（{legacy['source_label']}: {day_text}版未記録）"
            )
            level = "confirm"
        else:
            status = "delivered"
            day_text = f"（{legacy['delivered_on']}・{legacy['source_label']}）" if legacy["delivered_on"] else f"（{legacy['source_label']}）"
            label = f"交付記録あり{day_text}"
            level = "ok"
        return {
            "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
            "status": status,
            "level": level,
            "label": label,
            "current_version": current_version,
            "delivered_on": legacy["delivered_on"],
            "delivered_version": 0,
            "delivery_id": None,
            "method": legacy["method"],
            "method_label": legacy["method_label"],
            "recipient": "",
            "source": legacy["source"],
            "has_completed_visit": has_visit,
        }

    if not has_visit:
        return {
            "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
            "status": "before_first_visit",
            "level": "note",
            "label": "初回の訪問で渡します",
            "current_version": current_version,
            "delivered_on": "",
            "delivered_version": None,
            "delivery_id": None,
            "method": "",
            "method_label": "",
            "recipient": "",
            "source": "",
            "has_completed_visit": False,
        }
    return {
        "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
        "status": "missing",
        "level": "confirm",
        "label": "連絡先の文書を渡した記録が見つかりません",
        "current_version": current_version,
        "delivered_on": "",
        "delivered_version": None,
        "delivery_id": None,
        "method": "",
        "method_label": "",
        "recipient": "",
        "source": "",
        "has_completed_visit": True,
    }


# ---- #1345: 医師との同時訪問・複数名での訪問の確認項目と確認記録 ----

def _add_months(day_iso: str, months: int) -> str:
    d = datetime.date.fromisoformat(day_iso)
    total = d.year * 12 + (d.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return datetime.date(year, month, day).isoformat()


def _clean_joint_multi(values):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, _JOINT_MULTI_FIELDS)
    row = {}
    kind = values.get("confirmation_kind")
    if kind not in ("physician_joint", "multi_staff"):
        bad.append("confirmation_kind")
    row["confirmation_kind"] = kind
    for field in ("consent_on", "zaisokan_confirmed_on", "necessity_confirmed_on"):
        val = values.get(field) or None
        if val is not None and not records.calendar_date(val):
            bad.append(field)
        row[field] = val
    src = values.get("physician_visit_source") or ""
    if not isinstance(src, str) or (src and src not in PHYSICIAN_VISIT_SOURCES):
        bad.append("physician_visit_source")
    row["physician_visit_source"] = src if isinstance(src, str) else ""
    for field, limit in _JOINT_MULTI_LIMITS.items():
        row[field] = records.text_field(values, bad, field, limit)
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def confirm_joint_multi_tx(db, visit_id, values, *, actor, expected_version=None):
    """同時訪問・複数名訪問に関する人確認の記録を登録・更新する（算定可否は決定しない）。"""
    if not db.in_transaction:
        raise RuntimeError("joint/multi confirmation write outside transaction")
    records.require_actor(db, actor)
    visit = db.execute("SELECT visit_id,patient_id,kind,status FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if visit is None:
        raise ValueError("not_found")
    row = _clean_joint_multi(values)
    existing = db.execute(
        "SELECT confirmation_id,version FROM pharmacy_joint_multi_confirmations WHERE visit_id=?",
        (visit_id,),
    ).fetchone()
    stored = existing["version"] if existing else 0
    if expected_version is not None:
        if type(expected_version) is not int:
            raise records.InvalidFields(["expected_version"])
        if expected_version != stored:
            raise Conflict("version_conflict")
    now = time.time()
    if existing:
        db.execute(
            "UPDATE pharmacy_joint_multi_confirmations SET confirmation_kind=?,consent_on=?,consent_recipient=?,"
            "zaisokan_confirmed_on=?,physician_name=?,physician_visit_source=?,physician_visit_ref=?,"
            "necessity_confirmed_on=?,necessity_source=?,necessity_reason=?,note=?,confirmed_by=?,"
            "version=version+1,updated_at=? WHERE confirmation_id=?",
            (row["confirmation_kind"], row["consent_on"], row["consent_recipient"],
             row["zaisokan_confirmed_on"], row["physician_name"], row["physician_visit_source"],
             row["physician_visit_ref"], row["necessity_confirmed_on"], row["necessity_source"],
             row["necessity_reason"], row["note"], actor, now, existing["confirmation_id"]),
        )
        cid = existing["confirmation_id"]
        version = stored + 1
    else:
        cid = db.execute(
            "INSERT INTO pharmacy_joint_multi_confirmations("
            "visit_id,patient_id,confirmation_kind,consent_on,consent_recipient,"
            "zaisokan_confirmed_on,physician_name,physician_visit_source,physician_visit_ref,"
            "necessity_confirmed_on,necessity_source,necessity_reason,note,confirmed_by,"
            "version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
            (visit_id, visit["patient_id"], row["confirmation_kind"], row["consent_on"], row["consent_recipient"],
             row["zaisokan_confirmed_on"], row["physician_name"], row["physician_visit_source"],
             row["physician_visit_ref"], row["necessity_confirmed_on"], row["necessity_source"],
             row["necessity_reason"], row["note"], actor, now, now),
        ).lastrowid
        version = 1
    audit(db, actor, "pharmacy.joint_multi.confirm", cid, None, {
        "visit_id": visit_id,
        "patient_id": visit["patient_id"],
        "confirmation_kind": row["confirmation_kind"],
        "consent_on": row["consent_on"],
        "zaisokan_confirmed_on": row["zaisokan_confirmed_on"],
        "physician_visit_source": row["physician_visit_source"],
        "necessity_confirmed_on": row["necessity_confirmed_on"],
        "filled": [k for k in ("consent_recipient", "physician_name", "physician_visit_ref",
                               "necessity_source", "necessity_reason", "note") if row[k]],
    })
    return {"confirmation_id": cid, "visit_id": visit_id, "patient_id": visit["patient_id"],
            "version": version, **row}


def joint_multi_confirmations_for_patient(db, patient_id, *, visit_id=None) -> list[dict]:
    """Read saved joint/multi confirmation rows for one patient (or one visit)."""
    if not table_exists(db, "pharmacy_joint_multi_confirmations"):
        return []
    where = "WHERE c.patient_id=?"
    params: list = [patient_id]
    if visit_id is not None:
        where += " AND c.visit_id=?"
        params.append(visit_id)
    rows = db.execute(
        f"SELECT c.*,v.visit_date,v.kind AS visit_kind,v.status AS visit_status,s.name AS confirmed_by_name "
        f"FROM pharmacy_joint_multi_confirmations c "
        f"JOIN visits v USING(visit_id) JOIN staff s ON s.staff_id=c.confirmed_by "
        f"{where} ORDER BY v.visit_date DESC,c.visit_id DESC",
        tuple(params),
    ).fetchall()
    return [dict(row) for row in rows]


def _building_summary(db, patient_id, candidates):
    confirmed_same = sum(1 for c in candidates if c["confirmed"] is True)
    unconfirmed = sum(1 for c in candidates if c["confirmed"] is None)
    return {
        "confirmed_same_building_count": confirmed_same + 1,  # 本人を含む確認済み同一建物人数
        "unconfirmed_candidate_count": unconfirmed,
    }


def joint_multi_checks(db, patient_id, month, *, building_candidates_list=None) -> list[dict]:
    """対象月の同時訪問（physician_joint）および複数名訪問（multi_staff・同行職員あり）の確認項目。"""
    first = f"{month}-01"
    end_bound = f"{month}-32"
    rows = db.execute(
        "SELECT v.visit_id,v.visit_date,v.start_time,v.kind,v.status,v.staff_id,s.name AS staff_name "
        "FROM visits v LEFT JOIN staff s ON s.staff_id=v.staff_id "
        "WHERE v.patient_id=? AND v.status!='cancelled' AND v.visit_date>=? AND v.visit_date<? "
        "ORDER BY v.visit_date,v.visit_id",
        (patient_id, first, end_bound),
    ).fetchall()
    if not rows:
        return []
    visit_ids = [row["visit_id"] for row in rows]
    companions_by_visit: dict[int, list[dict]] = {vid: [] for vid in visit_ids}
    if table_exists(db, "visit_staff"):
        marks = ",".join("?" for _ in visit_ids)
        for crow in db.execute(
            f"SELECT vs.visit_id,vs.staff_id,vs.role,s.name AS staff_name "
            f"FROM visit_staff vs JOIN staff s ON s.staff_id=vs.staff_id "
            f"WHERE vs.visit_id IN ({marks}) ORDER BY s.name,vs.staff_id",
            tuple(visit_ids),
        ):
            companions_by_visit[crow["visit_id"]].append({
                "staff_id": crow["staff_id"], "name": crow["staff_name"], "role": crow["role"],
            })

    confirmations_by_visit: dict[int, dict] = {}
    if table_exists(db, "pharmacy_joint_multi_confirmations"):
        marks = ",".join("?" for _ in visit_ids)
        for crow in db.execute(
            f"SELECT c.*,s.name AS confirmed_by_name FROM pharmacy_joint_multi_confirmations c "
            f"JOIN staff s ON s.staff_id=c.confirmed_by WHERE c.visit_id IN ({marks})",
            tuple(visit_ids),
        ):
            confirmations_by_visit[crow["visit_id"]] = dict(crow)

    by_date: dict[str, list] = {}
    for row in rows:
        by_date.setdefault(row["visit_date"], []).append(row)

    candidates = building_candidates(db, patient_id) if building_candidates_list is None else building_candidates_list
    bldg = _building_summary(db, patient_id, candidates)

    out = []
    for row in rows:
        vid = row["visit_id"]
        vdate = row["visit_date"]
        vkind = row["kind"]
        companions = companions_by_visit.get(vid, [])
        is_joint = vkind == "pharmacy.physician_joint"
        is_multi = vkind == "pharmacy.multi_staff" or (vkind in _CARE_PHARMACY_KINDS and len(companions) > 0)
        if not (is_joint or is_multi):
            continue

        conf = confirmations_by_visit.get(vid)
        same_day_others = [r for r in by_date.get(vdate, ()) if r["visit_id"] != vid]

        # 同日の他事業所訪問（往診予定等）があれば参照情報として添付
        external_matches = []
        if table_exists(db, "external_visits"):
            for erow in db.execute(
                "SELECT external_id,kind,start_date,end_date,start_time,note FROM external_visits "
                "WHERE patient_id=? AND active=1 AND start_date<=? AND (end_date='' OR end_date>=?) "
                "ORDER BY external_id",
                (patient_id, vdate, vdate),
            ):
                external_matches.append(dict(erow))

        if is_joint:
            findings = []
            # 前回の実施済み同時訪問を検索（同日の別訪問も含む）
            prev = db.execute(
                "SELECT visit_id,visit_date FROM visits "
                "WHERE patient_id=? AND kind='pharmacy.physician_joint' AND status='done' "
                "AND (visit_date<? OR (visit_date=? AND visit_id<?)) "
                "ORDER BY visit_date DESC,visit_id DESC LIMIT 1",
                (patient_id, vdate, vdate, vid),
            ).fetchone()
            prev_date = prev["visit_date"] if prev else None
            within_6m = False
            if prev_date is not None:
                six_months_after = _add_months(prev_date, 6)
                within_6m = vdate < six_months_after
                if within_6m:
                    findings.append({
                        "code": "joint_within_6_months",
                        "level": "confirm",
                        "label": f"6か月以内に同時訪問の記録があります（前回: {prev_date}）。6月に1回の条件を確認してください",
                    })

            incompat = [r["kind"] for r in same_day_others if r["kind"] in _JOINT_INCOMPATIBLE_KINDS]
            if incompat:
                findings.append({
                    "code": "joint_same_day_incompatible",
                    "level": "confirm",
                    "label": "同じ日に緊急時等の共同指導または在宅移行の初期の訪問記録があります。同日の算定条件を確認してください",
                })
            if bldg["confirmed_same_building_count"] > 1:
                findings.append({
                    "code": "joint_single_building_over",
                    "level": "confirm",
                    "label": f"同じ建物に確認済みの患者が計{bldg['confirmed_same_building_count']}人います（単一建物1人の要件を確認してください）",
                })
            elif bldg["unconfirmed_candidate_count"] > 0:
                findings.append({
                    "code": "joint_building_unconfirmed",
                    "level": "note",
                    "label": f"同一建物の確認が済んでいない候補が{bldg['unconfirmed_candidate_count']}人います",
                })
            if not (conf and conf.get("consent_on")):
                findings.append({
                    "code": "joint_consent_missing",
                    "level": "confirm",
                    "label": "患者・家族の同意の確認の記録が見つかりません",
                })
            if not (conf and conf.get("zaisokan_confirmed_on")):
                findings.append({
                    "code": "joint_zaisokan_missing",
                    "level": "confirm",
                    "label": "主治医の在宅時医学総合管理料の算定確認の記録が見つかりません",
                })
            if not (conf and conf.get("physician_visit_source")):
                findings.append({
                    "code": "joint_source_missing",
                    "level": "note",
                    "label": "医師の訪問日の出所（他事業所の訪問・MCSの投稿・手入力）の記録が見つかりません",
                })

            out.append({
                "check_kind": "physician_joint",
                "visit_id": vid,
                "visit_date": vdate,
                "visit_kind": vkind,
                "visit_status": row["status"],
                "staff_name": row["staff_name"] or "",
                "previous_joint_date": prev_date,
                "within_6_months": within_6m,
                "same_day_incompatible_kinds": incompat,
                "building": bldg,
                "external_visits_on_day": external_matches,
                "confirmation": conf,
                "findings": findings,
            })

        if is_multi:
            findings = []
            if vkind == "pharmacy.multi_staff" and not companions:
                findings.append({
                    "code": "multi_companion_missing",
                    "level": "confirm",
                    "label": "同行する職員の記録が見つかりません",
                })
            incompat = [r["kind"] for r in same_day_others if r["kind"] in _MULTI_INCOMPATIBLE_KINDS]
            if incompat:
                findings.append({
                    "code": "multi_same_day_incompatible",
                    "level": "confirm",
                    "label": "同じ日に緊急時等の共同指導・在宅移行の初期・医師同時訪問の記録があります。同日の算定条件を確認してください",
                })
            if bldg["confirmed_same_building_count"] > 1:
                findings.append({
                    "code": "multi_single_building_over",
                    "level": "confirm",
                    "label": f"同じ建物に確認済みの患者が計{bldg['confirmed_same_building_count']}人います（単一建物1人の要件を確認してください）",
                })
            elif bldg["unconfirmed_candidate_count"] > 0:
                findings.append({
                    "code": "multi_building_unconfirmed",
                    "level": "note",
                    "label": f"同一建物の確認が済んでいない候補が{bldg['unconfirmed_candidate_count']}人います",
                })
            if not (conf and conf.get("necessity_confirmed_on") and (conf.get("necessity_reason") or "").strip()):
                findings.append({
                    "code": "multi_necessity_missing",
                    "level": "confirm",
                    "label": "処方医による複数名訪問の必要性確認と理由の記録が見つかりません",
                })
            if not (conf and conf.get("consent_on")):
                findings.append({
                    "code": "multi_consent_missing",
                    "level": "confirm",
                    "label": "患者・家族の同意の確認の記録が見つかりません",
                })

            out.append({
                "check_kind": "multi_staff",
                "visit_id": vid,
                "visit_date": vdate,
                "visit_kind": vkind,
                "visit_status": row["status"],
                "staff_name": row["staff_name"] or "",
                "companions": companions,
                "same_day_incompatible_kinds": incompat,
                "building": bldg,
                "confirmation": conf,
                "findings": findings,
            })

    return out


def check(db, registry, patient_id, month, *, patients=None):
    """The confirmation items of one patient for one month — facts and cautions, never a billing decision."""
    import pharmacy_module
    decl = pharmacy_module.MODULE
    if not records.calendar_month(month) or not records.calendar_date(f"{month}-01"):
        raise records.InvalidFields(["month"])
    counts = counting.month_counts(db, decl, patient_id, month)
    monthly = counts["groups"].get("pharmacy.monthly", 0)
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

    # #1344: 連絡先と緊急時の注意事項の文書の交付点検（確定・保存は止めない）
    contact_doc = contact_document_status(db, registry, patient_id)
    if contact_doc["status"] == "missing":
        items.append({"code": "contact_doc_missing", "level": "confirm", "label": contact_doc["label"]})
    elif contact_doc["status"] == "before_first_visit":
        items.append({"code": "contact_doc_before_first_visit", "level": "note", "label": contact_doc["label"]})
    elif contact_doc["status"] == "redelivery_candidate":
        items.append({"code": "contact_doc_redelivery", "level": "confirm", "label": contact_doc["label"]})

    # #1345: 医師との同時訪問・複数名での訪問の確認項目（算定可否断定・確定ブロックなし）
    jm_checks = joint_multi_checks(db, patient_id, month, building_candidates_list=candidates)
    for entry in jm_checks:
        for finding in entry["findings"]:
            items.append({
                "code": finding["code"],
                "level": finding["level"],
                "label": f"{entry['visit_date']}（{'医師同時訪問' if entry['check_kind'] == 'physician_joint' else '複数名訪問'}）: {finding['label']}",
                "visit_id": entry["visit_id"],
            })

    return {"patient_id": patient_id, "month": month, "monthly_count": monthly,
            "monthly_criterion": rule.evidence(), "per_kind": counts["per_kind"], "monthly_kinds": list(decl.visit_counting["pharmacy.monthly"]),
            "staff_week": staff_week, "has_count_exception": has_exception,
            "filing": filing, "building_candidates": candidates,
            "office_coordinates_configured": office is not None,
            "distance_km": distance, "distance_status": distance_status,
            "contact_document": contact_doc,
            "joint_multi_checks": jm_checks,
            "physician_visit_sources": dict(PHYSICIAN_VISIT_SOURCES),
            "items": items,
            "note": "確認の補助です。算定の可否・点数の計算はしません"}


def filing_state(db, registry):
    """The office's filing record — the paper itself is never stored, only the facts about it."""
    values = settings.read(db, registry, module="pharmacy")["settings"]

    def _v(key):
        row = values.get(key)
        return row.get("value") if isinstance(row, dict) else row

    filed = bool(_v("pharmacy.filing.filed"))
    return {"filed": filed, "filed_on": _v("pharmacy.filing.filed_on") or "",
            "destination": _v("pharmacy.filing.destination") or "",
            "reviewed_on": _v("pharmacy.filing.reviewed_on") or "",
            "needs_review": filed and not (_v("pharmacy.filing.reviewed_on") or "")}
