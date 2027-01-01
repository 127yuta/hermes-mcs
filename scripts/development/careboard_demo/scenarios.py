"""Generate an entirely fictional care office in the browser's disposable filesystem."""
from contextlib import closing
import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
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
from mcs_util import positive, strict_json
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


class _Ctx:
    """The state one demo office shares across the enabled occupations' scenario contributions."""

    def __init__(self, db, registry, today, snapshot):
        self.db = db
        self.registry = registry
        self.today = today
        self.snapshot = snapshot
        self.actor = None
        self.example = {}
        self.sites = None
        self.points = {}
        self.dates = set()
        self.patients = []

    def register(self, kind, values, actor=None):
        return records.create(self.db, kind, values, actor=actor, registry=self.registry)[kind + "_id"]


def _common(ctx, contributions):
    """The patients, rooms and map every enabled occupation shares, in one fixed order.

    Each occupation's ``patient`` hook runs inside the same loop iteration as the patient's creation,
    so a single-occupation office keeps the exact row order the interleaved implementation had."""
    db, registry, today, actor = ctx.db, ctx.registry, ctx.today, ctx.actor
    with Path(__file__).with_name("kitakyushu.tsv").open(encoding="utf-8") as source:
        ctx.sites = list(csv.DictReader(source, delimiter="	"))
    office = next(site for site in ctx.sites if site["role"] == "office")
    ctx.office = office
    rooms = local_chat_homecare.mcs_patients(ctx.snapshot, None)
    result = homecare_mcs_import.sync(db, rooms, registry=registry, generation="synthetic-demo")
    if result["created"] != 3 or result["deferred"]:
        raise ValueError("the three fictional rooms must identify three patients")
    linked = dict(db.execute("SELECT project_id,registered_patient_id FROM mcs_patient_channels"))
    ctx.linked = linked
    for i, (site, stay) in enumerate(_destinations(db, actor, ctx.sites)):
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
            patient = ctx.register("patient", values, actor)
        if stay:
            facilities.start_residency(db, {**stay, "patient_id": patient,
                                            "started_on": (today - timedelta(days=60)).isoformat()}, actor=actor)
        info = {"index": i, "patient": patient, "site": site, "stay": stay,
                "day": (today + timedelta(days=group)).isoformat()}
        ctx.patients.append(info)
        for contribution in contributions:
            hook = getattr(contribution, "patient", None)
            if hook is not None:
                hook(ctx, info)
        ctx.points[site["address"]] = site
        ctx.dates.add(info["day"])
    return linked


class _Pharmacy:
    """The pharmacy occupation's demo scenario: its staff, prescriptions, visits and exercises."""

    def begin(self, ctx):
        actor = ctx.register("staff", {"name": "デモ 薬剤師", "qualifications": ["pharmacy.pharmacist"]})
        ctx.actor = actor
        ctx.other = ctx.register("staff", {"name": "見本 薬剤師", "qualifications": ["pharmacy.pharmacist"]}, actor)
        ctx.clerk = ctx.register("staff", {"name": "デモ 事務", "qualifications": []}, actor)
        # The fictional schedule starts on the visitor's day and has appointments every day.
        hours = {**homecare_availability.DEFAULTS, "weekdays": "0,1,2,3,4,5,6"}
        for pharmacist in (actor, ctx.other):
            homecare_availability.set_tx(ctx.db, pharmacist, hours, expected_version=0, actor=actor)
        with Path(__file__).with_name("kitakyushu.tsv").open(encoding="utf-8") as source:
            sites = list(csv.DictReader(source, delimiter="	"))
        office = next(site for site in sites if site["role"] == "office")
        _office(ctx.db, ctx.registry, actor, office)

    def patient(self, ctx, info):
        db, registry, today = ctx.db, ctx.registry, ctx.today
        i, patient = info["index"], info["patient"]
        staff = ctx.actor if i % 2 == 0 else ctx.other
        homecare_team.assign(db, registry, patient, staff, "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=ctx.actor)
        _history(db, ctx.actor, patient, today, i)
        task = _appointment(db, registry, ctx.actor, staff, ctx.clerk, patient, info["day"], i)
        if i == 0:
            ctx.example.update({"patient": task["patient_id"], "project": task["project_id"],
                                "message": task["mcs_message_id"], "visit": task["visit_id"], "date": info["day"],
                                "task": task["task_id"], "handover": task["source_message_id"]})

    def finish(self, ctx):
        _visit_points(ctx.db, ctx.registry, ctx.actor, ctx.points, ctx.dates)
        if not ctx.example:
            raise ValueError("missing practice appointment")
        if _admission_example(ctx.db, ctx.snapshot, ctx.today, ctx.actor, ctx.linked[103]):
            ctx.example["admission"] = ctx.linked[103]

    def exercises(self, db, registry, actor, example):
        """The pharmacy-only practice exercises: the conversation rehearsal and the QR review."""
        import conversation_practice

        found = {}
        conversation, reason = conversation_practice.prepare(db, registry, actor, example)
        found["conversation"] = (conversation, reason, dict(conversation_practice.SAMPLE) if conversation else None)
        qr, qr_reason = prepare_qr_practice(db, registry, actor, example)
        found["qr_practice"] = (qr, qr_reason, dict(QR_SAMPLE) if qr else None)
        return found


# The scenario each shipped occupation contributes to the demo office. Tests inject synthetic
# occupations through Python; there is no configuration switch for visitors.
CONTRIBUTIONS = {"pharmacy": _Pharmacy()}


def default_modules():
    """The occupations the demo enables: the ones this code both ships and this installation permits.

    Asset generation, the gateway, the operations table, the exercises and the initialization all
    reference this one set, so a permitted synthetic configuration never initializes the rest."""
    shipped = getattr(homecare_catalog, "shipped", None)
    permitted = getattr(homecare_catalog, "permitted_modules", None)
    if shipped is None or permitted is None:
        return tuple(sorted(homecare_catalog.AVAILABLE))  # older releases permitted everything they shipped
    keep = permitted()
    return tuple(name for name in shipped() if name in keep)


def populate(root: Path, snapshot: Path, modules=None, contributions=None):
    """Give the public demo a fresh Japanese calendar day, even months after the release.

    Only the enabled occupations initialize: the shared patients and map come first, then each
    occupation's declared contribution. A configuration nobody permits is never built, because
    the caller passes the same modules the gateway will register."""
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
    if modules is None:
        modules = default_modules()
    path = root / "homecare.db"
    registry = homecare_catalog.registry(list(modules))
    contributions = CONTRIBUTIONS if contributions is None else contributions
    enabled = []
    for name in modules:
        contribution = contributions.get(name)
        if contribution is not None:
            enabled.append(contribution)
    with closing(homecare_store.connect(path, registry.modules)) as db, homecare_store.transaction(db):
        ctx = _Ctx(db, registry, now.date(), snapshot)
        for contribution in enabled:
            begin = getattr(contribution, "begin", None)
            if begin is not None:
                begin(ctx)
        if ctx.actor is None:
            raise ValueError("no enabled occupation provides the demo actor")
        _common(ctx, enabled)
        for contribution in enabled:
            finish = getattr(contribution, "finish", None)
            if finish is not None:
                finish(ctx)
        actor, example, origin = ctx.actor, ctx.example, _stop(ctx.office)
    settings = root / "route-settings.json"
    settings.write_text(json.dumps({"mode": "local", "origin": origin}))
    settings.chmod(0o600)
    return path, actor, example


QR_SAMPLE = {"sample": "rx-qr-review", "version": 1}
QR_DOC_WATERMARK = "体験版（架空データ・提出不可）"
QR_NOT_EXECUTED = (
    "カメラ撮影",
    "端末ファイル読取",
    "実QRデコード・外部API",
    "実配送・実送信",
)
_QR_TEXT_LIMIT = 400
_QR_CANDIDATES = (
    {
        "id": "rx_primary",
        "kind": "prescription_qr",
        "kind_label": "処方せんQR（事前解析の見本）",
        "label": "定期処方: 見本錠Ａ ５ｍｇ",
        "source_quote": "JAHIS-DEMO-RX,1,見本錠Ａ ５ｍｇ,1錠,1日1回 朝食後,14日分,みほん在宅クリニック",
        "proposed_text": "見本錠Ａ ５ｍｇ 1回1錠 1日1回 朝食後 14日分（処方せんQR解析の見本）",
        "unverified": True,
    },
    {
        "id": "notebook_dispensing",
        "kind": "notebook_qr",
        "kind_label": "電子お薬手帳QR（事前解析の見本）",
        "label": "調剤・保管情報: 一包化とカレンダー保管",
        "source_quote": "JAHIS-DEMO-NOTEBOOK,デモ薬局,見本錠Ａ ５ｍｇ,一包化・食卓横お薬カレンダー保管",
        "proposed_text": "デモ薬局調剤：見本錠Ａ ５ｍｇ 一包化、食卓横のお薬カレンダーで保管（電子お薬手帳QR解析の見本）",
        "unverified": True,
    },
    {
        "id": "rx_caution",
        "kind": "prescription_qr",
        "kind_label": "処方せんQR（事前解析の見本）",
        "label": "変更確認候補: 見本錠Ｂ １０ｍｇ",
        "source_quote": "JAHIS-DEMO-RX,2,見本錠Ｂ １０ｍｇ,1錠,1日1回 夕食後,14日分（要確認）",
        "proposed_text": "見本錠Ｂ １０ｍｇ 1回1錠 1日1回 夕食後 14日分（処方せんQR解析の見本・要確認）",
        "unverified": True,
    },
)
_DOC_KINDS = {
    "pharmacy.report": ("報告書ドラフト", "【体験版】薬学的管理指導 報告書ドラフト"),
    "pharmacy.plan": ("計画書ドラフト", "【体験版】薬学的管理指導 計画書ドラフト"),
}
_DECISION_LABELS = {"accepted": "採用", "edited": "訂正して採用", "rejected": "見送り"}


def _qr_columns(db, table):
    return {row[1] for row in db.execute("SELECT * FROM pragma_table_info(?)", (table,))}


def _qr_scope(db, patient, actor):
    """Bind the synthetic QR review to the exact fictional patient, pharmacist, and prescriptions."""
    row = db.execute(
        "SELECT p.version, p.name, s.version, s.name FROM patients p JOIN staff s "
        "WHERE p.patient_id=? AND s.staff_id=? AND p.status='active' AND s.active=1",
        (patient, actor),
    ).fetchone()
    if not row:
        return None
    rx = db.execute(
        "SELECT prescription_id, version FROM pharmacy_prescriptions WHERE patient_id=? ORDER BY prescription_id",
        (patient,),
    ).fetchall()
    return tuple(row), tuple(map(tuple, rx))


def prepare_qr_practice(db, registry, actor, example):
    """Only offer the paired example on boards that can read both papers and notebooks."""
    if (not {"prescription_id", "patient_id", "version"} <= _qr_columns(db, "pharmacy_prescriptions")
            or not {"patient_id", "version", "name", "status"} <= _qr_columns(db, "patients")
            or not {"staff_id", "version", "name", "active"} <= _qr_columns(db, "staff")):
        return None, "qr_schema_unavailable"
    try:
        api = registry.module("pharmacy").api
    except (AttributeError, KeyError, LookupError):
        return None, "pharmacy_module_unavailable"
    reader = getattr(api, "read_session", None)
    if ("prescription.scan" not in getattr(api, "WRITES", {})
            or not callable(getattr(reader, "scan", None))
            or not callable(getattr(getattr(reader, "paper", None), "parse_rx", None))
            or not callable(getattr(getattr(reader, "techo", None), "parse", None))):
        return None, "qr_reader_unavailable"
    if (actor, example.get("patient")) != (1, 1):
        return None, "qr_sample_mismatch"
    key = dict(QR_SAMPLE, actor=actor, patient=example["patient"])
    scope = _qr_scope(db, key["patient"], actor)
    if not scope:
        return None, "qr_scope_unavailable"
    return SyntheticQrPractice(key, scope), None


class SyntheticQrPractice:
    """Pre-parsed synthetic QR review + demo-only document draft handoff (no camera, network, or real delivery)."""

    def __init__(self, key, scope):
        self.key = key
        self.scope = scope
        self.request = None
        self.saved = None
        self.draft = None

    def _validate_decisions(self, fields, values):
        if type(fields) is not dict or not fields or type(values) is not dict:
            raise ValueError("bad_request")
        by_id = {item["id"]: item for item in _QR_CANDIDATES}
        if not fields.keys() <= by_id.keys():
            raise ValueError("bad_request")
        for state in fields.values():
            if state not in _DECISION_LABELS:
                raise ValueError("bad_request")
        expected_values = {k for k, v in fields.items() if v != "rejected"}
        if values.keys() != expected_values:
            raise ValueError("bad_request")
        adopted_facts = []
        for item_id, text in values.items():
            if (type(text) is not str or not text.strip() or "\x00" in text
                    or len(text) > _QR_TEXT_LIMIT):
                raise ValueError("bad_request")
            text.encode("utf-8")
            candidate = by_id[item_id]
            expected_state = "accepted" if text == candidate["proposed_text"] else "edited"
            if fields[item_id] != expected_state:
                raise ValueError("bad_request")
            adopted_facts.append({
                "id": item_id,
                "label": candidate["label"],
                "kind": candidate["kind"],
                "decision": expected_state,
                "decision_label": _DECISION_LABELS[expected_state],
                "text": text,
                "source_quote": candidate["source_quote"],
            })
        return {"fields": dict(fields), "values": dict(values), "adopted_facts": adopted_facts}

    def _build_draft(self, doc_kind):
        if doc_kind not in _DOC_KINDS:
            raise ValueError("bad_request")
        if not self.saved or not self.saved["adopted_facts"]:
            return None
        doc_label, title = _DOC_KINDS[doc_kind]
        patient_name, staff_name = self.scope[0][1], self.scope[0][3]
        adopted = self.saved["adopted_facts"]
        excluded = len(_QR_CANDIDATES) - len(adopted)
        lines = [
            f"=== {QR_DOC_WATERMARK} ===",
            title,
            f"対象患者（架空）: {patient_name} / 作成担当（架空）: {staff_name}",
            "状態: 下書き（未確定・未承認・実配送不可）",
            "",
            "【記録に採用した事実のみ転記】",
        ]
        for fact in adopted:
            lines.append(f"- {fact['label']}（{fact['decision_label']}）: {fact['text']}")
            lines.append(f"  出典: {fact['source_quote']}")
        lines.extend([
            "",
            f"※ 見送り・未確認の候補 {excluded} 件は転記対象外です。",
            f"=== {QR_DOC_WATERMARK} / 実配送・実送信・公的提出不可 ===",
        ])
        return {
            "doc_kind": doc_kind,
            "doc_label": doc_label,
            "title": title,
            "watermark": QR_DOC_WATERMARK,
            "is_demo": True,
            "confirmed": False,
            "finalized": False,
            "delivery_allowed": False,
            "unapproved_checks_enabled": False,
            "disclaimer": "この文書は体験版の合成ドラフトです。実配送・実送信・正式確定はできません。",
            "adopted_facts": adopted,
            "excluded_count": excluded,
            "preview_text": "\n".join(lines),
        }

    def respond(self, db, body):
        data = strict_json(body)
        if type(data) is not dict:
            raise ValueError("bad_request")
        action = data.pop("action", None)
        if action not in ("open", "save", "draft", "discard", "deliver", "send", "finalize"):
            raise ValueError("bad_request")
        if action == "open":
            self.request = None
        if not positive(data.get("actor")) or data["actor"] != self.key["actor"]:
            return 403, {"error": "demo_unavailable"}
        if any(type(data.get(k)) is not type(v) or data[k] != v for k, v in self.key.items()):
            self.request = None
            return 409, {"error": "stale"}
        expected = set(self.key)
        if action != "open":
            expected.add("request")
        if action == "save":
            expected.update(("fields", "values"))
        elif action == "draft":
            expected.add("doc_kind")
        if data.keys() != expected:
            raise ValueError("bad_request")
        if self.scope != _qr_scope(db, data["patient"], data["actor"]):
            self.request = None
            return 409, {"error": "stale"}
        if action != "open" and (not positive(data["request"]) or data["request"] != self.request):
            return 409, {"error": "stale"}
        if action == "discard":
            self.request = None
            return 200, {"discarded": True}
        if action in ("deliver", "send", "finalize"):
            return 403, {
                "error": "demo_delivery_refused",
                "delivery_allowed": False,
                "watermark": QR_DOC_WATERMARK,
                "message": "体験版では実配送・実送信・正式確定はできません。",
            }
        if action == "save":
            self.saved = self._validate_decisions(data["fields"], data["values"])
            self.draft = None
        elif action == "draft":
            draft = self._build_draft(data["doc_kind"])
            if draft is None:
                return 409, {"error": "no_adopted_facts"}
            self.draft = draft
        self.request = secrets.randbits(52) + 1
        return 200, {
            "sample": self.key["sample"],
            "version": self.key["version"],
            "patient_id": self.key["patient"],
            "request": self.request,
            "synthetic_notice": "事前に用意した合成QR解析例です。実カメラ・端末ファイル・外部通信・AI推論は使いません。",
            "not_executed": list(QR_NOT_EXECUTED),
            "watermark": QR_DOC_WATERMARK,
            "delivery_allowed": False,
            "text_limit": _QR_TEXT_LIMIT,
            "candidates": [dict(item) for item in _QR_CANDIDATES],
            "saved": self.saved,
            "draft": self.draft,
        }
