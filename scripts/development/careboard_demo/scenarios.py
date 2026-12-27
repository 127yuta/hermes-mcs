"""Generate an entirely fictional care office in the browser's disposable filesystem."""
from contextlib import closing
import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3

import drug_map
import homecare_api
import homecare_availability
import homecare_catalog
import homecare_facilities as facilities
import homecare_mcs_import
import homecare_messages
import homecare_organizations
import homecare_settings
import homecare_visit_map
import local_chat_homecare
import homecare_records as records
import homecare_store
import homecare_tasks
import homecare_team
import homecare_visits
import pharmacy_prescriptions
import pharmacy_usage_master
from site_time import JST


# The first three names match the public chat fixture. All combinations are invented.
FAMILIES = (("デモ", "デモ"), ("サンプル", "サンプル"), ("テスト", "テスト"), ("見本", "ミホン"),
            ("架空", "カクウ"), ("模擬", "モギ"), ("おためし", "オタメシ"), ("例示", "レイジ"),
            ("体験", "タイケン"), ("練習", "レンシュウ"))
GIVEN = (("花子", "ハナコ"), ("太郎", "タロウ"), ("さくら", "サクラ"), ("あおい", "アオイ"),
         ("みのる", "ミノル"), ("ひかり", "ヒカリ"), ("そら", "ソラ"), ("すみれ", "スミレ"),
         ("はる", "ハル"), ("けい", "ケイ"))
NOTES = ("お薬カレンダーは食卓の横。", "訪問の前に連絡する。", "通所日が変わるため次回の日程を相談。",
         "一包化した薬の印字をご家族と確認。", "お薬手帳は玄関で預かる。", "午前はデイサービスを利用。",
         "予定の変更は前日までに連絡。", "残薬は専用の袋にまとめている。", "訪問日はご家族が同席予定。",
         "食後の薬をカレンダーにセット。")
FACILITIES = (("見本ホーム そよ風", "paid_home"), ("デモハウス こもれび", "serviced_housing"),
              ("架空の里 ひだまり", "group_home"))
INSTITUTIONS = (("みほん在宅クリニック", "内科", "見本 医師"),
                ("デモ総合病院", "循環器内科", "デモ 医師"), ("架空診療所", "整形外科", "架空 医師"))
DRUGS = (
    ("見本錠Ａ ５ｍｇ", "錠", "1"), ("見本錠Ｂ １０ｍｇ", "錠", "1"),
    ("見本錠Ｃ ２．５ｍｇ", "錠", "1"), ("見本カプセル ５０ｍｇ", "カプセル", "1"),
    ("見本細粒 １０％", "ｇ", "1"), ("見本シロップ １％", "ｍＬ", "1"),
    ("見本テープ ２０ｍｇ", "枚", "6"), ("見本軟膏 ０．１％", "ｇ", "6"),
)


def _catalog(root):
    entries = []
    for i, (name, unit, form) in enumerate(DRUGS):
        code = str(900000801 + i)
        entries.append({"id": f"mhlw:medicine:{code}", "kind": "product", "display": name,
                        "aliases": ["ミホン" + name[2:]], "codes": {"medicine": code}, "forms": [],
                        "source_codes": [{"medicine": code, "drug_price": None, "general_name": None}],
                        "products": [{"medicine": code, "name": name, "unit": unit, "form_code": form}]})
    catalog = {"schema": drug_map.SOURCE_SCHEMA, "dict_id": "fictional-demo",
               "source": {"name": "まちそい体験用の架空医薬品", "url": "https://example.invalid/demo",
                          "terms_checked_on": "2026-12-01", "approved_by": "fictional-demo"},
               "entries": entries}
    data = json.dumps(catalog, ensure_ascii=False).encode()
    path = root / "fictional-drugs.json"
    path.write_bytes(data)
    path.chmod(0o600)
    config = root / "config.json"
    config.write_text(json.dumps({"drug_map": {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}}))
    config.chmod(0o600)


def _tablet(index, start):
    usage = pharmacy_usage_master.get("1011000400000000")
    return {"drug_name": DRUGS[index][0], "rp_no": 1, "line_kind": "regular", "usage": usage["name"],
            "code_system": "mhlw_medicine", "drug_code": str(900000801 + index), "days": 14,
            "started_on": start.isoformat(), "ended_on": (start + timedelta(days=13)).isoformat(),
            "direction": {"form": "1", "form_name": "", "code": usage["code"],
                          "edition": pharmacy_usage_master.EDITION, "supplements": []},
            "dosage": {"amount": "1", "unit": "錠", "potency": "1", "standard_unit": "",
                       "conversion": "", "portions": [], "single": "1"}}


def _office(db, registry, actor, site):
    name = "デモ薬局"
    values = {"name": name, "lat": float(site["lat"]), "lon": float(site["lon"])}
    changes = [{"key": f"core.office.{key}", "value": val, "expected_version": 0} for key, val in values.items()]
    homecare_settings.update_tx(db, registry, actor, changes, reason="体験版の初期データ",
                                admin=records.actor_is_admin(db, actor), resident=False)
    # The board stores the office coordinates in settings and street addresses in the directory.
    homecare_organizations.create(db, {"kind": "pharmacy", "name": name, "kana": "デモヤッキョク",
                                       "address": f"〒{site['postal_code']} {site['address']}",
                                       "note": "体験用の架空の薬局です。住所と位置は小倉北区役所の公開情報です。"},
                                  actor=actor)


def _stop(site):
    # A few public buildings are between roads. Keep their official addresses and
    # coordinates; those fictional appointments have a separate vehicle stop.
    if site["stop_lon"]:
        return [float(site["stop_lon"]), float(site["stop_lat"])]
    return [float(site["lon"]), float(site["lat"])]


def _address(site):
    return {"address": site["address"], "postal_code": site["postal_code"].replace("-", "")}


def _destinations(db, actor, sites):
    for site in sites:
        if site["role"] == "home":
            yield site, None
    buildings = [site for site in sites if site["role"] == "facility"]
    for (name, kind), site in zip(FACILITIES, buildings, strict=True):
        facility = facilities.create_facility(db, {"name": name, "kind_code": kind, "visit_cycle": "隔週",
                                                   **_address(site)}, actor=actor)
        fid = facility["facility_id"]
        for order, floor in enumerate(("東棟", "西棟"), 1):
            unit = facilities.create_unit(db, {"facility_id": fid, "name": floor, "sort_order": order}, actor=actor)
            for number in range(1, 6):
                room = order * 100 + number
                yield site, {"facility_id": fid, "unit_id": unit["unit_id"],
                             "room_label": str(room), "round_order": room}


def _history(db, actor, patient, today, index):
    institution, department, prescriber = INSTITUTIONS[index % len(INSTITUTIONS)]
    for cycle in (2, 1, 0):
        start = today - timedelta(days=cycle * 14 + 3 + index % 10)
        lines = [_tablet(index % 3, start)]
        if cycle == 0 and index % 4 == 0:
            lines.append(_tablet((index + 1) % 3, start))
        pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": start.isoformat(),
                                           "institution": institution, "department": department,
                                           "prescriber": prescriber, "prescription_kind": "regular",
                                           "lines": lines}, actor=actor)


def _appointment(db, registry, actor, staff, clerk, patient, day, index):
    time = ("09:30", "11:00", "13:30", "15:00", "16:30")[index % 10 // 2]
    actions = ("残薬を確認する", "受け取り時間を確認する", "次の訪問日を相談する", "お薬手帳に記録する")
    action = actions[index % len(actions)]
    visit = homecare_visits.create(db, registry, {"patient_id": patient, "staff_id": staff,
                                                  "kind": "pharmacy.home_visit", "visit_date": day,
                                                  "start_time": time, "planned_minutes": 30,
                                                  "time_confirmed": index % 10 != 2, "note": action}, actor=actor)
    if index % 10 >= 3:
        return None
    values = {"patient_id": patient, "assignee_staff_id": staff, "visit_id": visit["visit_id"],
              "due_date": day, "due_time": time, "detail": NOTES[index % 10], "title": action}
    if index == 0:
        # The fixed post in the approved chat fixture asks about the remaining tablets.
        message = homecare_messages.create(db, {
            "channel": "patient", "patient_id": patient, "project_id": 101, "mcs_message_id": 7,
            "title": "訪問での残薬確認", "body": "朝の薬が何錠残っているか、訪問後にここへ返信してください。",
        }, actor=clerk)
        values.update(source_message_id=message["message_id"])
    return homecare_tasks.create(db, values, actor=clerk)


def _visit_points(db, registry, actor, points, dates):
    # Every position belongs to a public building. Save a facility once for all its residents.
    for day in sorted(dates):
        for key, target in homecare_visit_map.targets(db, registry, actor, day, allowed=None).items():
            site = points[target["address"]]
            parking = bool(site["stop_lon"])
            homecare_api.write(db, "route.location.save", {
                "date": day, "actor": actor, "target": key, "expected_version": target["version"],
                "confirmed": True, "purpose": "parking" if parking else "entrance", "position": _stop(site),
                "walk_minutes": int(parking),
            }, registry=registry, allowed=None)


def _admission_example(db, snapshot, today, actor, patient):
    """Supply just the handwritten observation for the reviewed edition of post 9."""
    stays = getattr(homecare_api, "absence_suggestions", None)
    if stays is None:
        return False
    reader = local_chat_homecare.care_event_reader(db, snapshot, None)
    options = {"upto_day": today.isoformat(), "patient_ids": {patient}}
    observed = stays.observe(db, reader, **options)
    posts = observed.get(patient, {}).get("posts", [])
    if len(posts) != 1:
        return False
    post = posts[0]
    if (post["project_id"] != 103 or post["id"] != 9
            or post["content_hash"] != "623916e487d087507e776ea5e7a09e1e60d2ef159ce40e31ad05819ae33bcbe8"
            or post["text"] != "テストさくらさんは入院中です。入院日は確認中です。"):
        return False
    # No model runs. The application still chooses the candidate and checks the source
    # at adoption. The date of the post must never fill in the unknown start date.
    post["events"] = [{"kind": "admission", "subject": "patient", "status": "current", "negated": False,
                       "unverified": False, "event_day": None, "quote": post["text"]}]
    return stays.generate(db, observed, actor=actor, **options)["made"] == 1


def _records(db, registry, today, snapshot):
    def register(kind, values, actor=None):
        return records.create(db, kind, values, actor=actor, registry=registry)[kind + "_id"]

    actor = register("staff", {"name": "デモ 薬剤師", "qualifications": ["pharmacy.pharmacist"]})
    other = register("staff", {"name": "見本 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor)
    clerk = register("staff", {"name": "デモ 事務", "qualifications": []}, actor)
    # The fictional schedule starts on the visitor's day and has appointments every day.
    hours = {**homecare_availability.DEFAULTS, "weekdays": "0,1,2,3,4,5,6"}
    for pharmacist in (actor, other):
        homecare_availability.set_tx(db, pharmacist, hours, expected_version=0, actor=actor)
    with Path(__file__).with_name("kitakyushu.tsv").open(encoding="utf-8") as source:
        sites = list(csv.DictReader(source, delimiter="\t"))
    office = next(site for site in sites if site["role"] == "office")
    _office(db, registry, actor, office)
    rooms = local_chat_homecare.mcs_patients(snapshot, None)
    result = homecare_mcs_import.sync(db, rooms, registry=registry, generation="synthetic-demo")
    if result["created"] != 3 or result["deferred"]:
        raise ValueError("the three fictional rooms must identify three patients")
    linked = dict(db.execute("SELECT project_id,registered_patient_id FROM mcs_patient_channels"))
    points, dates, example = {}, set(), None
    for i, (site, stay) in enumerate(_destinations(db, actor, sites)):
        staff = actor if i % 2 == 0 else other
        group, number = divmod(i, 10)
        family, family_kana = FAMILIES[number]
        given, given_kana = GIVEN[(number + group) % 10]
        values = {"name": f"{family} {given}", "kana": f"{family_kana} {given_kana}",
                  "phone": f"000-0000-{i + 1:04}", "birth_date": f"{1935 + i % 38}-{i % 12 + 1:02}-{i % 28 + 1:02}",
                  **_address(site), "caution_note": NOTES[number]}
        if i < 3:
            patient = linked[101 + i]
            records.update(db, "patient", patient, values, expected_version=1, actor=actor, registry=registry)
        else:
            patient = register("patient", values, actor)
        if stay:
            facilities.start_residency(db, {**stay, "patient_id": patient,
                                            "started_on": (today - timedelta(days=60)).isoformat()}, actor=actor)
        homecare_team.assign(db, registry, patient, staff, "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=actor)
        _history(db, actor, patient, today, i)
        day = (today + timedelta(days=group)).isoformat()
        task = _appointment(db, registry, actor, staff, clerk, patient, day, i)
        if i == 0:
            example = {"patient": task["patient_id"], "project": task["project_id"], "message": task["mcs_message_id"],
                       "visit": task["visit_id"], "date": day, "task": task["task_id"],
                       "handover": task["source_message_id"]}
        points[site["address"]] = site
        dates.add(day)
    _visit_points(db, registry, actor, points, dates)
    if not example:
        raise ValueError("missing practice appointment")
    if _admission_example(db, snapshot, today, actor, linked[103]):
        example["admission"] = linked[103]
    return actor, example, _stop(office)


def populate(root: Path, snapshot: Path):
    """Give the public demo a fresh Japanese calendar day, even months after the release."""
    now = datetime.now(JST)
    _catalog(root)
    # Only the public generator's private, in-memory copy is adjusted. Keep replies and
    # projections together, with the newest post just before the user opens the demo.
    with closing(sqlite3.connect(snapshot)) as db, db:
        rows = db.execute("SELECT message_id, posted_at FROM messages ORDER BY posted_at").fetchall()
        delta = now - timedelta(minutes=8) - datetime.fromisoformat(rows[-1][1])
        for mid, stamp in rows:
            local = (datetime.fromisoformat(stamp) + delta).replace(microsecond=0)
            db.execute("UPDATE messages SET posted_at=?,posted_at_ts=?,first_seen=?,updated_seen=? WHERE message_id=?",
                       (local.isoformat(), int(local.timestamp()), local.timestamp(), local.timestamp(), mid))
        db.execute("UPDATE snapshot_meta SET generated_at=?", (now.timestamp(),))
        # No links to live medical records or patient files belong in the demo.
        db.execute("UPDATE patients SET project_type='medical', karte_id=project_id+8000, url='',"
                   "station_name='デモ訪問ステーション', fetch_state='complete', last_complete_fetch=?, last_seen=?",
                   (now.timestamp(), now.timestamp()))
    path = root / "homecare.db"
    registry = homecare_catalog.registry(["pharmacy"])
    with closing(homecare_store.connect(path, registry.modules)) as db, homecare_store.transaction(db):
        actor, example, origin = _records(db, registry, now.date(), snapshot)
    settings = root / "route-settings.json"
    settings.write_text(json.dumps({"mode": "local", "origin": origin}))
    settings.chmod(0o600)
    return path, actor, example
