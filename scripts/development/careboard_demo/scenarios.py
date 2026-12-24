"""Generate an entirely fictional care office in the browser's disposable filesystem."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3

import drug_map
import homecare_catalog
import homecare_facilities as facilities
import homecare_mcs_import
import local_chat_homecare
import homecare_records as records
import homecare_store
import homecare_tasks
import homecare_team
import homecare_visits
import pharmacy_prescriptions
import pharmacy_usage_master
from site_time import JST


# The first three rooms belong to scripts/development/local_chat_demo.py.
# The rest show how to manage home visits and facilities without an MCS account.
PATIENTS = (
    ("デモ 花子", "デモ ハナコ", "お薬カレンダーは食卓の横。"),
    ("サンプル 太郎", "サンプル タロウ", "受け取りは午後を希望。訪問の前に連絡する。"),
    ("テスト さくら", "テスト サクラ", "来週から通所日が変わるため、訪問日を相談する。"),
    ("見本 あおい", "ミホン アオイ", "一包化した薬の印字を家族と確認。"),
    ("見本 みのる", "ミホン ミノル", "お薬手帳を玄関で預かる。"),
    ("架空 ひかり", "カクウ ヒカリ", "月曜日はデイサービスを利用。"),
    ("架空 そら", "カクウ ソラ", "予定の連絡は施設の担当者へ。"),
    ("模擬 すみれ", "モギ スミレ", "看護職員に残薬の確認を依頼。"),
    ("模擬 はる", "モギ ハル", "訪問日はご家族が同席予定。"),
    ("おためし けい", "オタメシ ケイ", "食後の薬をカレンダーにセット。"),
    ("おためし ゆき", "オタメシ ユキ", "次回は施設の担当者と日程を相談。"),
    ("例示 みどり", "レイジ ミドリ", "施設入居後、初めての訪問。"),
)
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
               "source": {"name": "ケアボード体験用の架空医薬品", "url": "https://example.invalid/demo",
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


def _rooms(db, actor):
    for name in ("見本ホーム そよ風", "デモハウス こもれび"):
        facility = facilities.create_facility(db, {"name": name, "visit_cycle": "隔週",
                                                    "address": "架空市みどり町 ０番地"}, actor=actor)
        fid = facility["facility_id"]
        for order, floor in enumerate(("東棟", "西棟"), 1):
            unit = facilities.create_unit(db, {"facility_id": fid, "name": floor, "sort_order": order}, actor=actor)
            for room in ([101, 102] if order == 1 else [201]):
                yield {"facility_id": fid, "unit_id": unit["unit_id"], "room_label": str(room), "round_order": room}


def _records(db, registry, today, snapshot):
    def register(kind, values, actor=None):
        return records.create(db, kind, values, actor=actor, registry=registry)[kind + "_id"]

    actor = register("staff", {"name": "デモ 薬剤師", "qualifications": ["pharmacy.pharmacist"]})
    other = register("staff", {"name": "見本 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor)
    clerk = register("staff", {"name": "デモ 事務", "qualifications": []}, actor)
    source = local_chat_homecare.mcs_patients(snapshot, None)
    result = homecare_mcs_import.sync(db, source, registry=registry, generation="synthetic-demo")
    if result["created"] != 3 or result["deferred"]:
        raise ValueError("the three fictional rooms must identify three patients")
    linked = dict(db.execute("SELECT project_id,registered_patient_id FROM mcs_patient_channels"))
    rooms = _rooms(db, actor)
    for i, (name, kana, note) in enumerate(PATIENTS):
        staff = actor if i % 3 != 1 else other
        values = {"name": name, "kana": kana, "phone": f"000-0000-{i + 1:04}",
                  "birth_date": f"{1941 + i:04}-{i + 1:02}-10",
                  "address": f"架空市みどり町 {i + 1}番地", "caution_note": note}
        if i < 3:
            patient = linked[101 + i]
            records.update(db, "patient", patient, values, expected_version=1, actor=actor, registry=registry)
        else:
            patient = register("patient", values, actor)
        if i >= 6:
            facilities.start_residency(db, {**next(rooms), "patient_id": patient,
                                            "started_on": (today - timedelta(days=40)).isoformat()}, actor=actor)
        homecare_team.assign(db, registry, patient, staff, "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=actor)
        if i < 11:
            for days in ([17, 3] if i < 3 else [i + 1]):
                start = today - timedelta(days=days)
                lines = [_tablet(i % 3, start)]
                if days == 3 and i == 0:
                    lines.append(_tablet(1, start))
                pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": start.isoformat(),
                                                   "institution": "みほん在宅クリニック", "department": "内科",
                                                   "prescriber": "見本 医師", "prescription_kind": "regular",
                                                   "lines": lines}, actor=actor)
        visit_day = today + timedelta(days=i // 4)
        start_time = ("09:30", "11:00", "14:00", "15:30")[i % 4]
        preparation = ("残薬を確認し、次の訪問日を相談する。", "受け取りの希望時間をもう一度確認する。",
                       "通所予定の変更を聞き取る。", "お薬手帳に記録する。")[i % 4]
        visit = homecare_visits.create(db, registry, {"patient_id": patient, "staff_id": staff,
                                                      "kind": "pharmacy.home_visit", "visit_date": visit_day.isoformat(),
                                                      "start_time": start_time, "planned_minutes": 30,
                                                      "time_confirmed": i != 2, "note": preparation}, actor=actor)
        if i < 3:
            homecare_tasks.create(db, {"patient_id": patient, "assignee_staff_id": actor,
                                       "visit_id": visit["visit_id"], "due_date": today.isoformat(),
                                       "due_time": start_time, "detail": note,
                                       "title": ("残薬を確認する", "受け取り時間を連絡する", "次の訪問日を相談する")[i]},
                                  actor=clerk)
    return actor, linked[101]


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
    with closing(homecare_store.connect(path, registry.modules)) as db:
        actor, example = _records(db, registry, now.date(), snapshot)
    return path, actor, example
